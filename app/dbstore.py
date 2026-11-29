"""Database backend (保存先 DB): the files are stored in the tenant's own database.

fileapi has no database account: the API server keeps the files in table `file_store` of the tenant DB
(MySQL or PostgreSQL) through its internal API, protected like the settings by INTERNAL_API_SECRET:
- POST <FILE_STORE_URI>/<tenant>/put  {path, data (base64)}
- POST <FILE_STORE_URI>/<tenant>/get  {path, head?} -> {size, data?}   (404: no such file)
- POST <FILE_STORE_URI>/<tenant>/delete  {path}                        (404: no such file)
FILE_STORE_URI defaults to SERVER_SETTINGS_URI with /file-servers replaced by /file-store.
A file is at most FILE_DB_MAX_MB (default 30; the API server accepts 50 MB JSON bodies).
"""
import base64
import json
import logging
import urllib.error
import urllib.request
from contextlib import contextmanager

from .config import SftpConfig
from .errors import ApiError

log = logging.getLogger(__name__)


class DbStore:
    """The storage operations (see storage.py) on the tenant database, through the API server."""

    def __init__(self, cfg: SftpConfig, post=None):
        self.cfg = cfg
        self._post = post or self._http

    def _http(self, op: str, body: dict) -> dict:
        req = urllib.request.Request(
            f'{self.cfg.store_uri}/{self.cfg.tenant}/{op}', data=json.dumps(body).encode('utf-8'), method='POST',
            headers={'Content-Type': 'application/json', 'X-Internal-Secret': self.cfg.internal_secret})
        try:
            with urllib.request.urlopen(req, timeout=max(self.cfg.timeout, 30)) as res:
                return json.loads(res.read().decode('utf-8'))
        except urllib.error.HTTPError as err:
            if err.code == 404:
                raise FileNotFoundError(body.get('path')) from None
            raise OSError(f'File store: HTTP {err.code}') from None
        except (urllib.error.URLError, TimeoutError, ValueError) as err:
            raise OSError(f'File store: {err}') from None

    def base(self) -> str:
        prefix = (self.cfg.base_dir or '').strip('/')
        return '/' + prefix if prefix else '/'

    def makedirs(self, path: str) -> None:
        return None                                     # paths are plain keys

    def put(self, remote: str, data: bytes) -> None:
        if len(data) > self.cfg.db_max_bytes:
            raise OSError(f'Too large for the database storage (max {self.cfg.db_max_bytes // 1024 // 1024} MB)')
        self._post('put', {'path': remote, 'data': base64.b64encode(data).decode()})

    def size(self, remote: str) -> int:
        return int(self._post('get', {'path': remote, 'head': True}).get('size') or 0)

    def delete(self, remote: str) -> None:
        self._post('delete', {'path': remote})

    def get(self, remote: str) -> bytes:
        res = self._post('get', {'path': remote})
        try:
            return base64.b64decode(res.get('data') or '')
        except (ValueError, TypeError) as err:
            raise OSError(f'File store: {err}') from None


@contextmanager
def open_db(cfg: SftpConfig):
    if not cfg.configured:
        raise ApiError('Database file storage is not available (SERVER_SETTINGS_URI / FILE_STORE_URI)', 503)
    yield DbStore(cfg)
