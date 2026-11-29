"""Amazon S3 backend (保存先 S3), with boto3.

サーバー情報 > ファイルサーバー for S3:
- ホスト: the bucket — `bucket`, `bucket@ap-northeast-1`, `bucket.s3.ap-northeast-1.amazonaws.com`, or
  `https://endpoint[:port]/bucket` for an S3-compatible store (MinIO etc., path-style addressing)
- ユーザー名 / パスワード: access key id / secret access key. Empty: boto3's default credentials
  (the ECS task role / EC2 instance profile on AWS), so no key has to be stored
- データベース (保存先フォルダ): the key prefix every file goes below (else SFTP_BASE_DIR)
Keys are the POSIX paths of storage.py without the leading `/`; folders need not be created.
"""
import logging
import re
from contextlib import contextmanager
from urllib.parse import urlparse

from .config import SftpConfig
from .errors import ApiError

log = logging.getLogger(__name__)
AWS_HOST = re.compile(r'^(?P<bucket>[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9])\.s3[.-](?P<region>[a-z0-9-]+)\.amazonaws\.com$')
BUCKET = re.compile(r'^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$')


def target(host: str, default_region: str):
    """(bucket, endpoint_url | None, region) of the サーバー情報's host."""
    h = (host or '').strip()
    if h.startswith(('http://', 'https://')):
        u = urlparse(h)
        bucket = u.path.strip('/').split('/')[0]
        return bucket, f'{u.scheme}://{u.netloc}', default_region
    m = AWS_HOST.match(h)
    if m:
        return m.group('bucket'), None, m.group('region')
    bucket, _, region = h.partition('@')
    return bucket, None, region or default_region


def _os_error(err) -> OSError:
    """botocore errors as the storage errors: a missing key is FileNotFoundError."""
    code = ''
    response = getattr(err, 'response', None)
    if isinstance(response, dict):
        code = str((response.get('Error') or {}).get('Code') or '')
    if code in ('404', 'NoSuchKey', 'NotFound'):
        return FileNotFoundError(str(err))
    return OSError(str(err))


class S3Store:
    """The storage operations (see storage.py) on one bucket."""

    def __init__(self, client, bucket: str, cfg: SftpConfig):
        self.client, self.bucket, self.cfg = client, bucket, cfg

    def base(self) -> str:
        prefix = (self.cfg.base_dir or '').strip('/')
        return '/' + prefix if prefix else '/'

    @staticmethod
    def key(remote: str) -> str:
        return remote.lstrip('/')

    def makedirs(self, path: str) -> None:
        return None                                     # S3 has no folders

    def put(self, remote: str, data: bytes) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=self.key(remote), Body=data)
        except Exception as err:                        # botocore ClientError / BotoCoreError
            raise _os_error(err) from None

    def size(self, remote: str) -> int:
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=self.key(remote))
        except Exception as err:
            raise _os_error(err) from None
        return int(head.get('ContentLength') or 0)

    def delete(self, remote: str) -> None:
        self.size(remote)                               # FileNotFoundError when there is none (S3 deletes silently)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self.key(remote))
        except Exception as err:
            raise _os_error(err) from None

    def get(self, remote: str) -> bytes:
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=self.key(remote))
            return obj['Body'].read()
        except Exception as err:
            raise _os_error(err) from None


def client_for(cfg: SftpConfig, endpoint, region):
    """boto3 S3 client (a hook for the tests)."""
    import boto3
    from botocore.config import Config as BotoConfig
    kwargs = dict(region_name=region, config=BotoConfig(
        connect_timeout=cfg.timeout, read_timeout=max(cfg.timeout, 60), retries={'max_attempts': 3, 'mode': 'standard'},
        s3={'addressing_style': 'path' if endpoint else 'auto'}))
    if endpoint:
        kwargs['endpoint_url'] = endpoint
    if cfg.username and cfg.password:
        kwargs['aws_access_key_id'] = cfg.username
        kwargs['aws_secret_access_key'] = cfg.password
    return boto3.client('s3', **kwargs)


@contextmanager
def open_s3(cfg: SftpConfig):
    if not cfg.configured:
        raise ApiError('S3 bucket is not configured', 503)
    bucket, endpoint, region = target(cfg.host, cfg.s3_region)
    if not BUCKET.match(bucket or ''):
        raise ApiError(f'Invalid S3 bucket: {bucket!r}', 400)
    try:
        client = client_for(cfg, endpoint, region)
    except Exception as err:
        log.error('S3 client failed: %s', err)
        raise ApiError('Could not connect to S3', 502) from None
    yield S3Store(client, bucket, cfg)
