"""File server of each tenant, from the API server (サーバー情報 > ファイルサーバー of the tenant DB).

be `GET /internal/file-servers/<tenant>` (header X-Internal-Secret) returns the tenant's file server:
`{"file": {protocol, host, port, username, password, database, encryption}}` (null when not set),
cached for `SERVER_SETTINGS_TTL` seconds. protocol is the 保存先: db / ftp / ftps / sftp / s3; database
is the folder the files go below (else SFTP_BASE_DIR). Host key checking, the private key and the timeout
stay global settings (SFTP_*). Without `SERVER_SETTINGS_URI` the SFTP_* account (FILE_PROTOCOL) is used
for every tenant.
"""
import dataclasses
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from .config import DEFAULT_PORTS, PROTOCOLS, Config
from .errors import ApiError

log = logging.getLogger(__name__)
TENANT = re.compile(r'^[a-z0-9-]{1,30}$', re.I)


class TenantServers:
    def __init__(self, cfg: Config, fetch=None):
        self.cfg = cfg
        self._fetch = fetch or self._http
        self._cache = {}
        self._lock = threading.Lock()

    def _http(self, tenant: str) -> dict:
        req = urllib.request.Request(f'{self.cfg.settings_uri}/{tenant}',
                                     headers={'X-Internal-Secret': self.cfg.internal_secret})
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return json.loads(res.read().decode('utf-8'))
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return {}
            log.warning('File server of %s: HTTP %s', tenant, err.code)
            raise ApiError('File server settings are not available', 503) from None
        except (urllib.error.URLError, TimeoutError, ValueError) as err:
            log.warning('File server of %s: %s', tenant, err)
            raise ApiError('File server settings are not available', 503) from None

    def config_for(self, tenant) -> Config:
        """The configuration with the tenant's file server."""
        if not self.cfg.settings_uri:
            return self.cfg
        if not tenant or not TENANT.match(str(tenant)):
            raise ApiError('The tenant of the access token is unknown', 401)
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(tenant)
            if hit and hit[0] > now:
                return hit[1]
        f = (self._fetch(str(tenant)) or {}).get('file')
        protocol = str((f or {}).get('protocol') or 'sftp').lower() if isinstance(f, dict) else 'sftp'
        if isinstance(f, dict) and protocol not in PROTOCOLS:
            raise ApiError(f"File server protocol {f.get('protocol')} is not supported", 501)
        if not isinstance(f, dict) or (protocol != 'db' and not f.get('host')):
            sftp = dataclasses.replace(self.cfg.sftp, protocol='sftp', host='', username='', password='')  # not set: 503
        else:
            try:
                port = int(f.get('port') or 0) or DEFAULT_PORTS[protocol]
            except (TypeError, ValueError):
                port = DEFAULT_PORTS[protocol]
            try:
                encryption = int(f.get('encryption') or 0)
            except (TypeError, ValueError):
                encryption = 0
            sftp = dataclasses.replace(
                self.cfg.sftp, protocol=protocol, host=str(f.get('host') or ''), port=port,
                username=str(f.get('username') or ''), password=str(f.get('password') or ''),
                private_key_file='', private_key_passphrase='', encryption=encryption,
                base_dir=str(f.get('database') or '').strip() or self.cfg.sftp.base_dir,
                store_uri=self.cfg.store_uri, tenant=str(tenant), internal_secret=self.cfg.internal_secret)
        cfg = dataclasses.replace(self.cfg, sftp=sftp)
        with self._lock:
            self._cache[tenant] = (now + max(0, self.cfg.settings_ttl), cfg)
        return cfg
