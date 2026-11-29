"""FTP / FTPS backend (保存先 FTP・FTPS), with the standard library's ftplib.

FTPS is explicit TLS (AUTH TLS on the FTP port, usually 21); with サーバー情報の暗号化 = ssl it is
implicit TLS (TLS from the first byte, usually port 990). The data connections are encrypted too
(PROT P) and passive. Paths are confined to the base directory like SFTP.
"""
import ftplib
import io
import logging
import posixpath
import ssl
from contextlib import contextmanager

from .config import SftpConfig
from .errors import ApiError

log = logging.getLogger(__name__)
SSL_IMPLICIT = 1   # server.encryption: 0 tls / 1 ssl / 2 none


class ImplicitFTP_TLS(ftplib.FTP_TLS):
    """FTPS on a TLS port: the control connection is wrapped as soon as it is opened."""

    def __init__(self, *args, **kwargs):
        self._sock = None
        super().__init__(*args, **kwargs)

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host)
        self._sock = value


def _os_error(err) -> OSError:
    """ftplib errors as the storage errors: 550 (no such file / not a file) is FileNotFoundError."""
    text = str(err)
    if isinstance(err, ftplib.error_perm) and text.startswith('550'):
        return FileNotFoundError(text)
    return err if isinstance(err, OSError) else OSError(text)


class FtpStore:
    """The storage operations (see storage.py) on a logged-in FTP session."""

    def __init__(self, ftp: ftplib.FTP, cfg: SftpConfig):
        self.ftp, self.cfg = ftp, cfg

    def base(self) -> str:
        try:
            home = self.ftp.pwd() or '/'
        except (ftplib.Error, EOFError, OSError) as err:
            raise _os_error(err) from None
        return posixpath.normpath(posixpath.join(home, self.cfg.base_dir or '.'))

    def makedirs(self, path: str) -> None:
        parts, current = [p for p in path.split('/') if p], '/' if path.startswith('/') else ''
        for part in parts:
            current = posixpath.join(current, part) if current else part
            try:
                self.ftp.mkd(current)
            except ftplib.error_perm:
                pass                                    # exists already (a file in the way fails on STOR)
            except (ftplib.Error, EOFError, OSError) as err:
                raise _os_error(err) from None

    def put(self, remote: str, data: bytes) -> None:
        try:
            self.ftp.storbinary(f'STOR {remote}', io.BytesIO(data))
        except (ftplib.Error, EOFError, OSError) as err:
            raise _os_error(err) from None

    def size(self, remote: str) -> int:
        try:
            self.ftp.voidcmd('TYPE I')                  # SIZE is defined for binary transfers
            value = self.ftp.size(remote)
        except (ftplib.Error, EOFError, OSError) as err:
            raise _os_error(err) from None
        if value is None:
            raise FileNotFoundError(f'Not a file: {remote}')
        return int(value)

    def delete(self, remote: str) -> None:
        try:
            self.ftp.delete(remote)
        except (ftplib.Error, EOFError, OSError) as err:
            raise _os_error(err) from None

    def get(self, remote: str) -> bytes:
        buf = io.BytesIO()
        try:
            self.ftp.retrbinary(f'RETR {remote}', buf.write)
        except (ftplib.Error, EOFError, OSError) as err:
            raise _os_error(err) from None
        return buf.getvalue()


def client_for(cfg: SftpConfig) -> ftplib.FTP:
    """The ftplib client of the protocol (a hook for the tests)."""
    if cfg.protocol == 'ftps':
        context = ssl.create_default_context()
        if not cfg.tls_verify:                          # local test servers with a self-signed certificate
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        cls = ImplicitFTP_TLS if cfg.encryption == SSL_IMPLICIT else ftplib.FTP_TLS
        return cls(context=context, timeout=cfg.timeout, encoding='utf-8')
    return ftplib.FTP(timeout=cfg.timeout, encoding='utf-8')


@contextmanager
def open_ftp(cfg: SftpConfig):
    if not cfg.configured:
        raise ApiError('FTP server is not configured', 503)
    name = 'FTPS' if cfg.protocol == 'ftps' else 'FTP'
    ftp = client_for(cfg)
    try:
        ftp.connect(cfg.host, cfg.port or 21, timeout=cfg.timeout)
        ftp.login(cfg.username, cfg.password)
        if isinstance(ftp, ftplib.FTP_TLS):
            ftp.prot_p()                                # encrypted data connections
        ftp.set_pasv(True)
    except ftplib.error_perm as err:
        ftp.close()
        log.error('%s login failed for %s@%s: %s', name, cfg.username, cfg.host, err)
        raise ApiError(f'{name} authentication failed', 502) from None
    except (ftplib.Error, EOFError, OSError) as err:
        ftp.close()
        log.error('%s connection failed: %s', name, err)
        raise ApiError(f'Could not connect to the {name} server', 502) from None
    try:
        yield FtpStore(ftp, cfg)
    finally:
        try:
            ftp.quit()
        except (ftplib.Error, EOFError, OSError):
            ftp.close()
