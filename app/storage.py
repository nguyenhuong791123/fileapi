"""Upload / download on the tenant's file server, whatever its 保存先 (サーバー情報 > ファイルサーバー > protocol).

Every backend is opened per request and offers the same operations on POSIX-style paths:
`base()` (the directory every path must stay below), `makedirs(path)`, `put(path, bytes)`,
`size(path)`, `get(path)` and `delete(path)`. A missing file raises FileNotFoundError and every other failure an
OSError, so the request logic below is the same for DB, FTP, FTPS, SFTP and S3.
"""
import datetime as dt
import logging
import posixpath
from contextlib import contextmanager

from .config import Config, SftpConfig
from .errors import ApiError
from .files import safe_filename

log = logging.getLogger(__name__)


@contextmanager
def open_store(cfg: SftpConfig):
    """The backend of `cfg.protocol` (imported here: each backend loads only its own client library)."""
    protocol = (cfg.protocol or 'sftp').lower()
    if protocol == 'sftp':
        from . import sftp as backend
        opener = backend.open_sftp
    elif protocol in ('ftp', 'ftps'):
        from . import ftp as backend
        opener = backend.open_ftp
    elif protocol == 's3':
        from . import s3 as backend
        opener = backend.open_s3
    elif protocol == 'db':
        from . import dbstore as backend
        opener = backend.open_db
    else:
        raise ApiError(f'File server protocol {protocol} is not supported', 501)
    with opener(cfg) as store:
        yield store


def resolve(base: str, path, filename) -> str:
    """Path of `path/filename` (relative to the base directory); refuses anything outside it."""
    name = safe_filename(filename)
    folder = str(path or '')
    full = posixpath.normpath(posixpath.join(base, folder, name))
    if full != base and not full.startswith(base.rstrip('/') + '/'):
        raise ApiError(f'Path is outside the allowed directory: {posixpath.join(folder, name)}', 403)
    return full


def _now() -> str:
    return dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def upload(cfg: Config, files: list) -> list:
    """Uploads `[(name, bytes)]` into a new folder `<base>/<YYYYmmddHHMMSS.fff>`."""
    if not files:
        raise ApiError('ファイルデータは必須です。')
    if len(files) > cfg.max_files:
        raise ApiError(f'Too many files (max {cfg.max_files})')
    folder = dt.datetime.now().strftime('%Y%m%d%H%M%S.%f')[:-3]
    results = []
    with open_store(cfg.sftp) as store:
        base = store.base()
        remote_dir = posixpath.join(base, folder)
        try:
            store.makedirs(remote_dir)
        except OSError as err:
            log.error('Could not create %s: %s', remote_dir, err)
            raise ApiError(f'Could not create the remote directory: {getattr(err, "strerror", None) or err}', 502) from None
        for name, data in files:
            remote = posixpath.join(remote_dir, name)
            try:
                store.put(remote, data)
                results.append({'filename': name, 'remote': remote, 'path': folder,
                                'msg': f'「{_now()}」転送完了。'})
            except OSError as err:
                log.warning('Upload failed %s: %s', remote, err)
                results.append({'filename': name, 'path': folder, 'msg': str(err)})
    return results


def download(cfg: Config, items: list) -> list:
    """`[{filename, remote, data: bytes | None, msg}]` for `[{filename, path}]`."""
    if not isinstance(items, list) or not items:
        raise ApiError('ファイルデータは必須です。')
    if len(items) > cfg.max_files:
        raise ApiError(f'Too many files (max {cfg.max_files})')
    results, total = [], 0
    with open_store(cfg.sftp) as store:
        base = store.base()
        targets = []
        for item in items:
            if not isinstance(item, dict):
                raise ApiError('files must be a list of {filename, path}')
            targets.append(resolve(base, item.get('path'), item.get('filename')))  # all checked before reading
        for remote in targets:
            name = posixpath.basename(remote)
            out = {'filename': name, 'remote': posixpath.relpath(remote, base), 'data': None}
            try:
                total += store.size(remote)
                if total > cfg.max_download:
                    raise ApiError(f'Download is too large (max {cfg.max_download // 1024 // 1024} MB)', 413)
                out['data'] = store.get(remote)
                out['msg'] = f'「{_now()}」ダウンロード完了。'
            except FileNotFoundError:
                out['msg'] = f'File not found: {out["remote"]}'
            except OSError as err:
                out['msg'] = str(err)
            results.append(out)
    return results


def _relative(base: str, relpath) -> str:
    """Full path of `relpath` (relative to the base directory, like `12/34/c00005/x.pdf`); refuses the outside."""
    rel = str(relpath or '').strip().lstrip('/')
    folder, _, name = rel.rpartition('/')
    return resolve(base, folder, name)


def put_at(cfg: Config, relpath: str, data: bytes) -> dict:
    """Saves `data` as `relpath` (replacing a file there): the files of a record (be /internal API)."""
    with open_store(cfg.sftp) as store:
        full = _relative(store.base(), relpath)
        try:
            store.makedirs(posixpath.dirname(full))
            store.put(full, data)
        except OSError as err:
            log.warning('Save failed %s: %s', full, err)
            raise ApiError(f'Could not save the file: {err}', 502) from None
    return {'path': relpath, 'size': len(data)}


def get_at(cfg: Config, relpath: str) -> bytes:
    with open_store(cfg.sftp) as store:
        full = _relative(store.base(), relpath)
        try:
            if store.size(full) > cfg.max_download:
                raise ApiError(f'Download is too large (max {cfg.max_download // 1024 // 1024} MB)', 413)
            return store.get(full)
        except FileNotFoundError:
            raise ApiError(f'File not found: {relpath}', 404) from None
        except OSError as err:
            raise ApiError(f'Could not read the file: {err}', 502) from None


def delete_at(cfg: Config, relpaths: list) -> list:
    """Deletes each of `relpaths`: `[{path, deleted, msg?}]` (a missing file counts as deleted)."""
    if not isinstance(relpaths, list):
        raise ApiError('paths must be a list')
    out = []
    with open_store(cfg.sftp) as store:
        base = store.base()
        fulls = [(p, _relative(base, p)) for p in relpaths]           # all checked before deleting
        for rel, full in fulls:
            try:
                store.delete(full)
                out.append({'path': rel, 'deleted': True})
            except FileNotFoundError:
                out.append({'path': rel, 'deleted': True, 'msg': 'not found'})
            except OSError as err:
                log.warning('Delete failed %s: %s', full, err)
                out.append({'path': rel, 'deleted': False, 'msg': str(err)})
    return out
