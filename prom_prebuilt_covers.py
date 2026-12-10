"""Build a photo-ready archive on the same instance that serves its covers."""
from concurrent.futures import ThreadPoolExecutor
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

        with ThreadPoolExecutor(max_workers=4) as workers:
            failed = sum(not ok for ok in workers.map(prepare, keys))
        if failed:
            raise OSError(f'{failed} of {len(keys)} Prom framed photos could not be prepared')
        archive.seek(0)
        while chunk := archive.read(256 * 1024):
            yield chunk
