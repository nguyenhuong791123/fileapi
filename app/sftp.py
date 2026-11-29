"""SFTP backend (保存先 SFTP). One connection per request; paths are confined to the base directory."""
import io
import logging
import posixpath
import stat
from contextlib import contextmanager

import paramiko

from .config import SftpConfig
from .errors import ApiError
from .storage import resolve  # noqa: F401  (kept importable from here)

log = logging.getLogger(__name__)


@contextmanager
def connect(cfg: SftpConfig):
    if not cfg.configured:
        raise ApiError('SFTP server is not configured', 503)
    client = paramiko.SSHClient()
    if cfg.known_hosts:
        client.load_host_keys(cfg.known_hosts)
    else:
        client.load_system_host_keys()
    # Unknown host keys are refused unless SFTP_STRICT_HOST_KEY=false (local test servers).
    client.set_missing_host_key_policy(
        paramiko.RejectPolicy() if cfg.strict_host_key else paramiko.AutoAddPolicy())
    pkey = None
    if cfg.private_key_file:
        pkey = paramiko.PKey.from_path(cfg.private_key_file, passphrase=cfg.private_key_passphrase or None)
    try:
        client.connect(cfg.host, cfg.port, username=cfg.username, password=cfg.password or None, pkey=pkey,
                       timeout=cfg.timeout, banner_timeout=cfg.timeout, auth_timeout=cfg.timeout,
                       allow_agent=False, look_for_keys=False)
        sftp = client.open_sftp()
    except paramiko.AuthenticationException:
        client.close()
        log.error('SFTP authentication failed for %s@%s', cfg.username, cfg.host)
        raise ApiError('SFTP authentication failed', 502) from None
    except (paramiko.SSHException, OSError) as err:
        client.close()
        log.error('SFTP connection failed: %s', err)
        raise ApiError('Could not connect to the SFTP server', 502) from None
    try:
        yield sftp
    finally:
        sftp.close()
        client.close()


def base_dir(sftp, cfg: SftpConfig) -> str:
    return posixpath.normpath(sftp.normalize(cfg.base_dir or '.'))


def makedirs(sftp, path: str) -> None:
    parts, current = [p for p in path.split('/') if p], '/' if path.startswith('/') else ''
    for part in parts:
        current = posixpath.join(current, part) if current else part
        try:
            if not stat.S_ISDIR(sftp.stat(current).st_mode):
                raise ApiError(f'Not a directory: {current}', 409)
        except FileNotFoundError:
            sftp.mkdir(current)


class SftpStore:
    """The storage operations (see storage.py) on an open SFTP session."""

    def __init__(self, sftp, cfg: SftpConfig):
        self.sftp, self.cfg = sftp, cfg

    def base(self) -> str:
        return base_dir(self.sftp, self.cfg)

    def makedirs(self, path: str) -> None:
        makedirs(self.sftp, path)

    def put(self, remote: str, data: bytes) -> None:
        try:
            self.sftp.putfo(io.BytesIO(data), remote, file_size=len(data), confirm=True)
        except paramiko.SSHException as err:
            raise OSError(str(err)) from None

    def size(self, remote: str) -> int:
        st = self.sftp.stat(remote)
        if not stat.S_ISREG(st.st_mode):
            raise IsADirectoryError(f'Not a file: {remote}')
        return st.st_size

    def delete(self, remote: str) -> None:
        self.sftp.remove(remote)

    def get(self, remote: str) -> bytes:
        buf = io.BytesIO()
        try:
            self.sftp.getfo(remote, buf)
        except paramiko.SSHException as err:
            raise OSError(str(err)) from None
        return buf.getvalue()


@contextmanager
def open_sftp(cfg: SftpConfig):
    # `connect` is looked up when called, so tests can replace it
    with connect(cfg) as sftp:
        yield SftpStore(sftp, cfg)
