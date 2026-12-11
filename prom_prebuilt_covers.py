"""Prepare framed photos before making a combined archive available."""
from io import BytesIO
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image

import ai_import

from gzip import open as gzip_open
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlsplit
from xml.etree.ElementTree import iterparse

_directory = TemporaryDirectory(prefix='prom-covers-')
_directory_path = Path(_directory.name)
PREFIX = '/prom/combined/photos/'
READY_REVISION = 3


def cache_path(key):
    return _directory_path / (sha256(key.encode()).hexdigest() + '.jpg')


def prepare_archive(chunks, build_cover):
    with NamedTemporaryFile(suffix='.xml.gz') as archive:
        for chunk in chunks:
            archive.write(chunk)
        archive.flush()
        keys = set()
        with gzip_open(archive.name, 'rb') as xml:
            for _, offer in iterparse(xml, events=('end',)):
                if offer.tag != 'offer':
                    continue
                for picture in offer.findall('picture'):
                    path = urlsplit(picture.text or '').path
                    if path.startswith(PREFIX) and path.endswith('.jpg'):
                        keys.add(path[len(PREFIX):-4])
                offer.clear()

        def prepare(key):
            path = cache_path(key)
            if path.is_file():
                return True
            try:
                image = build_cover(key)
                with NamedTemporaryFile(dir=_directory_path, delete=False) as output:
                    temporary = Path(output.name)
                    try:
                        output.write(image)
                        output.flush()
                        temporary.replace(path)
                    finally:
                        temporary.unlink(missing_ok=True)
                return True
            except (ValueError, OSError):
                return False

        # Source images can be considerably larger than their final JPEGs.
        # Process one at a time to bound peak decoding memory.
        failed_keys = [key for key in keys if not prepare(key)]
        failed = sum(not prepare(key) for key in failed_keys)
        if failed:
            raise OSError(f'{failed} of {len(keys)} Prom framed photos could not be prepared')
        archive.seek(0)
        while chunk := archive.read(256 * 1024):
            yield chunk


STORAGE_REVISION = 4
_STORAGE_PICTURE = re.compile(
    rb'(<picture>)https://[^/<]+/prom/combined/photos/([.A-Za-z0-9_-]+)\.jpg(</picture>)'
)


def bounded_jpeg(image):
    limit = 140 * 1024
    if len(image) <= limit:
        return image
    with Image.open(BytesIO(image)) as photo:
        for size, quality in ((1200, 78), (1024, 74), (900, 70), (720, 65), (512, 60)):
            photo.thumbnail((size, size), Image.Resampling.LANCZOS)
            output = BytesIO()
            photo.save(output, 'JPEG', quality=quality, optimize=True)
            if output.tell() <= limit:
                return output.getvalue()
    raise ValueError('Framed JPEG exceeds the storage budget')


def prepare_storage_xml(chunks, build_cover, storage):
    base, credential = storage
    urls = {}
    failed = set()

    def replace(match):
        key = match[2].decode('ascii')
        if key not in urls and key not in failed:
            digest = sha256(key.encode()).hexdigest()
            path = f'prom-frames/v{STORAGE_REVISION}/{digest}.jpg'
            url = f'{base}/storage/v1/object/public/{ai_import.BUCKET}/{path}'
            try:
                try:
                    with urlopen(Request(url, method='HEAD'), timeout=7) as response:
                        if response.headers.get_content_type() != 'image/jpeg':
                            raise ValueError('Stored frame is not a JPEG')
                except HTTPError as error:
                    if error.code not in (400, 404):
                        raise
                    ai_import.store_image(base, credential, path, bounded_jpeg(build_cover(key)))
                urls[key] = url.encode('ascii')
            except (OSError, ValueError, ai_import.ImportErrorMessage):
                failed.add(key)
        return match[1] + urls[key] + match[3] if key in urls else match[0]

    # The feed generator emits complete offers in each XML chunk.
    for chunk in chunks:
        yield _STORAGE_PICTURE.sub(replace, chunk)
    if failed:
        raise OSError(f'{len(failed)} of {len(urls) + len(failed)} Prom framed photos could not be prepared')
