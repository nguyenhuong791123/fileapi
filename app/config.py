"""Settings, read from environment variables only (no credentials in code or JSON files)."""
import os
from dataclasses import dataclass, field


def env_str(name: str, default: str = '') -> str:
    return os.environ.get(name, default).strip()


def env_int(name: str, default: int) -> int:
    value = env_str(name)
    try:
        return int(value) if value else default
    except ValueError as err:
        raise ValueError(f'{name} must be an integer: {value!r}') from err


def env_bool(name: str, default: bool) -> bool:
    value = env_str(name).lower()
    if not value:
        return default
    return value in ('1', 'true', 'yes', 'on')


def env_list(name: str) -> list:
    return [v.strip() for v in env_str(name).split(',') if v.strip()]


@dataclass(frozen=True)
class AuthConfig:
    """Access tokens of the token server (same settings as the API server `be`)."""
    required: bool
    jwks_uri: str
    public_key: str
    secret: str
    algorithms: list
    issuer: str
    audience: str


#: サーバー情報 > ファイルサーバー の「保存先」(server.protocol 0..4)
PROTOCOLS = ('db', 'ftp', 'ftps', 'sftp', 's3')
#: Port when the setting has none
DEFAULT_PORTS = {'ftp': 21, 'ftps': 21, 'sftp': 22, 's3': 443, 'db': 0}


@dataclass(frozen=True)
class SftpConfig:
    """The file server of a tenant (the name is historical: every protocol of PROTOCOLS uses it).

    host / port / username / password are the server's. For S3, host is the bucket (`bucket`,
    `bucket@region`, `bucket.s3.<region>.amazonaws.com` or `https://endpoint[:port]/bucket` for an
    S3-compatible store) and username / password the access key (empty: the IAM role / default
    credentials). For DB the files go to the tenant database through the API server.
    """
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    private_key_file: str
    private_key_passphrase: str = field(repr=False)
    # Uploads go below this directory and downloads are limited to it ('' = the login directory).
    base_dir: str
    known_hosts: str
    strict_host_key: bool
    timeout: int
    protocol: str = 'sftp'
    # サーバー情報の暗号化 (0 tls / 1 ssl / 2 none): FTPS with ssl is implicit TLS (port 990)
    encryption: int = 0
    # S3 when the host names no region
    s3_region: str = 'ap-northeast-1'
    # DB: be /internal/file-store, the tenant and the shared secret
    store_uri: str = ''
    tenant: str = ''
    internal_secret: str = field(default='', repr=False)
    db_max_bytes: int = 30 * 1024 * 1024
    # FTPS: verify the server certificate (FILE_TLS_VERIFY=false only for local test servers)
    tls_verify: bool = True

    @property
    def configured(self) -> bool:
        if self.protocol == 'db':
            return bool(self.store_uri and self.tenant)
        if self.protocol == 's3':
            return bool(self.host)          # the access key may come from the IAM role
        return bool(self.host and self.username)


@dataclass(frozen=True)
class Config:
    sftp: SftpConfig
    max_files: int
    max_download: int
    max_content_length: int
    cors_origins: list
    auth: AuthConfig = field(repr=False)
    # SFTP account per tenant from the API server (be /internal/file-servers/<tenant>); empty: the
    # SFTP_* account above is used for every tenant.
    settings_uri: str = ''
    internal_secret: str = field(default='', repr=False)
    settings_ttl: int = 60
    # DB storage of the files (be /internal/file-store); empty: next to SERVER_SETTINGS_URI
    file_store_uri: str = ''

    @property
    def store_uri(self) -> str:
        if self.file_store_uri:
            return self.file_store_uri
        if self.settings_uri.endswith('/file-servers'):
            return self.settings_uri[:-len('/file-servers')] + '/file-store'
        return ''

    @classmethod
    def from_env(cls) -> 'Config':
        jwks = env_str('JWT_JWKS_URI')
        public_key = env_str('JWT_PUBLIC_KEY').replace('\\n', '\n')
        secret = env_str('JWT_SECRET')
        default_alg = 'HS256' if secret and not (jwks or public_key) else 'RS256'
        return cls(
            sftp=SftpConfig(
                host=env_str('SFTP_HOST'),
                port=env_int('SFTP_PORT', 22),
                username=env_str('SFTP_USER'),
                password=env_str('SFTP_PASSWORD'),
                private_key_file=env_str('SFTP_PRIVATE_KEY_FILE'),
                private_key_passphrase=env_str('SFTP_PRIVATE_KEY_PASSPHRASE'),
                base_dir=env_str('SFTP_BASE_DIR'),
                known_hosts=env_str('SFTP_KNOWN_HOSTS'),
                strict_host_key=env_bool('SFTP_STRICT_HOST_KEY', True),
                timeout=env_int('SFTP_TIMEOUT', 15),
                protocol=(env_str('FILE_PROTOCOL', 'sftp').lower() or 'sftp'),
                encryption=env_int('FILE_ENCRYPTION', 0),
                s3_region=env_str('S3_REGION', 'ap-northeast-1'),
                db_max_bytes=env_int('FILE_DB_MAX_MB', 30) * 1024 * 1024,
                tls_verify=env_bool('FILE_TLS_VERIFY', True),
            ),
            max_files=env_int('FILE_MAX_FILES', 50),
            max_download=env_int('FILE_MAX_DOWNLOAD_MB', 100) * 1024 * 1024,
            max_content_length=env_int('MAX_CONTENT_MB', 100) * 1024 * 1024,
            cors_origins=env_list('CORS_ORIGINS'),
            auth=AuthConfig(
                required=env_bool('AUTH_REQUIRED', True),
                jwks_uri=jwks,
                public_key=public_key,
                secret=secret,
                algorithms=env_list('JWT_ALGORITHMS') or [default_alg],
                issuer=env_str('JWT_ISSUER'),
                audience=env_str('JWT_AUDIENCE'),
            ),
            settings_uri=env_str('SERVER_SETTINGS_URI').rstrip('/'),
            internal_secret=env_str('INTERNAL_API_SECRET'),
            settings_ttl=env_int('SERVER_SETTINGS_TTL', 60),
            file_store_uri=env_str('FILE_STORE_URI').rstrip('/'),
        )
