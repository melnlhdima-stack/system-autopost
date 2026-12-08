"""Build combined feed archives independently of download requests."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import time

_directory = TemporaryDirectory(prefix='prom-archives-')
_executor = ThreadPoolExecutor(max_workers=1)
_lock = Lock()
_pending = set()


def get(key, build, on_error, *, max_age=900):
    path = Path(_directory.name) / f'{key}.xml.gz'
    with _lock:
        if not path.exists() or time() - path.stat().st_mtime >= max_age:
            if key not in _pending:
                _pending.add(key)
                _executor.submit(_write, path, key, build, on_error)
        return path if path.exists() else None


def _write(path, key, build, on_error):
    temporary = path.with_suffix('.tmp')
    try:
        with temporary.open('wb') as output:
            for chunk in build():
                output.write(chunk)
        temporary.replace(path)
    except Exception as exc:
        on_error(exc)
    finally:
        temporary.unlink(missing_ok=True)
        with _lock:
            _pending.discard(key)
