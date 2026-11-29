"""Every 保存先 of サーバー情報 > ファイルサーバー: DB, FTP, FTPS, SFTP (test_api) and S3, through the same API."""
import base64
import ftplib
import io

import pytest

from conftest import make_config, make_token
from app import create_app
from app.config import SftpConfig
from app.tenants import TenantServers

SERVER = {'host': 'files.edu', 'port': 0, 'username': 'edu', 'password': 'pw', 'database': 'tenant/edu'}


def client_for(fetch):
    app = create_app(make_config(settings_uri='http://be/internal/file-servers', internal_secret='x' * 20))
    app.config['TENANTS'] = TenantServers(app.config['FILE'], fetch=fetch)
    return app.test_client()


def auth(tenant='edu'):
    return {'Authorization': f'Bearer {make_token(client_id=tenant)}'}


def roundtrip(client):
    """Uploads two files, downloads one as a file and both as JSON; returns the upload result."""
    files = [{'filename': 'a.txt', 'data': base64.b64encode(b'alpha').decode()},
             {'filename': '請求書.pdf', 'data': base64.b64encode(b'%PDF').decode()}]
    res = client.post('/putsftp', json={'files': files}, headers=auth())
    assert res.status_code == 200, res.get_data(as_text=True)
    up = res.get_json()
    assert all('転送完了' in r['msg'] for r in up), up
    path = up[0]['path']
    got = client.post('/getsftp', json={'flag': 'file', 'files': [{'filename': 'a.txt', 'path': path}]}, headers=auth())
    assert got.status_code == 200 and got.data == b'alpha'
    js = client.post('/getsftp', json={'flag': 'json', 'files': [{'filename': 'a.txt', 'path': path},
                                                                  {'filename': '請求書.pdf', 'path': path}]}, headers=auth())
    data = {r['filename']: base64.b64decode(r['data']) for r in js.get_json()['data']}
    assert data == {'a.txt': b'alpha', '請求書.pdf': b'%PDF'}
    missing = client.post('/getsftp', json={'flag': 'json', 'files': [{'filename': 'none.txt', 'path': path}]}, headers=auth())
    assert missing.get_json()['data'] is None and 'not found' in missing.get_json()['msg']
    outside = client.post('/getsftp', json={'flag': 'json', 'files': [{'filename': 'x', 'path': '../../etc'}]}, headers=auth())
    assert outside.status_code == 403
    return up


# ---------------------------------------------------------------- tenant settings

def test_settings_per_protocol():
    seen = {}
    for proto, port in (('ftp', 21), ('ftps', 21), ('sftp', 22), ('s3', 443)):
        cfg = TenantServers(make_config(settings_uri='http://be/internal/file-servers', internal_secret='x' * 20),
                            fetch=lambda t, p=proto: {'file': {**SERVER, 'protocol': p}}).config_for('edu').sftp
        seen[proto] = (cfg.protocol, cfg.port, cfg.base_dir)
        assert cfg.configured
    assert seen['ftp'] == ('ftp', 21, 'tenant/edu') and seen['sftp'][1] == 22 and seen['s3'][1] == 443
    db = TenantServers(make_config(settings_uri='http://be/internal/file-servers', internal_secret='x' * 20),
                       fetch=lambda t: {'file': {'protocol': 'db', 'host': ''}}).config_for('edu').sftp
    assert db.protocol == 'db' and db.configured and db.store_uri == 'http://be/internal/file-store' and db.tenant == 'edu'


# ---------------------------------------------------------------- FTP / FTPS

class FakeFTP:
    """ftplib.FTP on a dict: {path: bytes}; directories are a set."""
    store, dirs = {}, set()

    def __init__(self, tls=False):
        self.tls, self.logged = tls, False
        self.prot = False

    def connect(self, host, port, timeout=None):
        self.addr = (host, port)

    def login(self, user, passwd):
        if passwd != 'pw':
            raise ftplib.error_perm('530 Login incorrect.')
        self.logged = True

    def prot_p(self):
        self.prot = True

    def set_pasv(self, v):
        pass

    def pwd(self):
        return '/home/edu'

    def mkd(self, p):
        if p in self.dirs:
            raise ftplib.error_perm('550 exists')
        self.dirs.add(p)

    def storbinary(self, cmd, fp):
        self.store[cmd[5:]] = fp.read()

    def voidcmd(self, cmd):
        return '200'

    def size(self, p):
        if p not in self.store:
            raise ftplib.error_perm('550 No such file')
        return len(self.store[p])

    def retrbinary(self, cmd, cb):
        p = cmd[5:]
        if p not in self.store:
            raise ftplib.error_perm('550 No such file')
        cb(self.store[p])

    def delete(self, p):
        if p not in self.store:
            raise ftplib.error_perm('550 No such file')
        del self.store[p]

    def quit(self):
        pass

    def close(self):
        pass


@pytest.mark.parametrize('proto', ['ftp', 'ftps'])
def test_ftp_roundtrip(monkeypatch, proto):
    FakeFTP.store, FakeFTP.dirs = {}, set()
    made = []
    monkeypatch.setattr('app.ftp.client_for', lambda cfg: made.append(cfg) or FakeFTP(tls=cfg.protocol == 'ftps'))
    client = client_for(lambda t: {'file': {**SERVER, 'protocol': proto}})
    up = roundtrip(client)
    assert up[0]['remote'].startswith('/home/edu/tenant/edu/')           # below the 保存先フォルダ
    assert made[0].port == 21


def test_ftp_wrong_password(monkeypatch):
    monkeypatch.setattr('app.ftp.client_for', lambda cfg: FakeFTP())
    client = client_for(lambda t: {'file': {**SERVER, 'protocol': 'ftp', 'password': 'bad'}})
    res = client.post('/putsftp', json={'files': [{'filename': 'a.txt', 'data': 'eA=='}]}, headers=auth())
    assert res.status_code == 502


def test_ftps_client_classes():
    from app import ftp
    base = SftpConfig('h', 21, 'u', 'p', '', '', '', '', False, 5)
    import dataclasses
    assert type(ftp.client_for(dataclasses.replace(base, protocol='ftp'))) is ftplib.FTP
    assert type(ftp.client_for(dataclasses.replace(base, protocol='ftps', encryption=0))) is ftplib.FTP_TLS
    assert type(ftp.client_for(dataclasses.replace(base, protocol='ftps', encryption=1))) is ftp.ImplicitFTP_TLS


# ---------------------------------------------------------------- S3

class NoKey(Exception):
    response = {'Error': {'Code': 'NoSuchKey'}}


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body):
        self.objects[(Bucket, Key)] = Body

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise NoKey('Not Found')
        return {'ContentLength': len(self.objects[(Bucket, Key)])}

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise NoKey('Not Found')
        return {'Body': io.BytesIO(self.objects[(Bucket, Key)])}


def test_s3_roundtrip(monkeypatch):
    s3, made = FakeS3(), []
    monkeypatch.setattr('app.s3.client_for', lambda cfg, endpoint, region: made.append((endpoint, region)) or s3)
    client = client_for(lambda t: {'file': {**SERVER, 'protocol': 's3', 'host': 'jprep-files@ap-northeast-3'}})
    up = roundtrip(client)
    keys = sorted(k for _, k in s3.objects)
    assert all(k.startswith('tenant/edu/') for k in keys) and len(keys) == 2
    assert up[0]['remote'] == '/' + keys[0] or up[0]['remote'] == '/' + keys[1]
    assert made[0] == (None, 'ap-northeast-3')


def test_s3_targets():
    from app.s3 import target
    assert target('my-bucket', 'ap-northeast-1') == ('my-bucket', None, 'ap-northeast-1')
    assert target('my-bucket@us-east-1', 'ap-northeast-1') == ('my-bucket', None, 'us-east-1')
    assert target('my-bucket.s3.ap-northeast-1.amazonaws.com', 'x') == ('my-bucket', None, 'ap-northeast-1')
    assert target('http://minio:9000/files', 'ap-northeast-1') == ('files', 'http://minio:9000', 'ap-northeast-1')


def test_s3_without_key_uses_default_credentials(monkeypatch):
    s3 = FakeS3()
    seen = []
    monkeypatch.setattr('app.s3.client_for', lambda cfg, endpoint, region: seen.append((cfg.username, cfg.password)) or s3)
    client = client_for(lambda t: {'file': {'protocol': 's3', 'host': 'jprep-files', 'username': '', 'password': ''}})
    res = client.post('/putsftp', json={'files': [{'filename': 'a.txt', 'data': 'eA=='}]}, headers=auth())
    assert res.status_code == 200 and seen == [('', '')]


def test_s3_invalid_bucket(monkeypatch):
    client = client_for(lambda t: {'file': {'protocol': 's3', 'host': 'Bad_Bucket!'}})
    res = client.post('/putsftp', json={'files': [{'filename': 'a.txt', 'data': 'eA=='}]}, headers=auth())
    assert res.status_code == 400


# ---------------------------------------------------------------- DB (the tenant database through be)

def test_db_roundtrip(monkeypatch):
    rows, calls = {}, []

    def http(self, op, body):
        calls.append((self.cfg.store_uri, self.cfg.tenant, op))
        if op == 'put':
            rows[body['path']] = base64.b64decode(body['data'])
            return {'size': len(rows[body['path']])}
        if body['path'] not in rows:
            raise FileNotFoundError(body['path'])
        data = rows[body['path']]
        return {'size': len(data)} if body.get('head') else {'size': len(data), 'data': base64.b64encode(data).decode()}

    monkeypatch.setattr('app.dbstore.DbStore._http', http)
    client = client_for(lambda t: {'file': {'protocol': 'db', 'host': '', 'database': 'files'}})
    roundtrip(client)
    assert all(p.startswith('/files/') for p in rows)
    assert calls[0] == ('http://be/internal/file-store', 'edu', 'put')


def test_db_size_limit(monkeypatch):
    monkeypatch.setattr('app.dbstore.DbStore._http', lambda self, op, body: {})
    app = create_app(make_config(settings_uri='http://be/internal/file-servers', internal_secret='x' * 20))
    servers = TenantServers(app.config['FILE'], fetch=lambda t: {'file': {'protocol': 'db'}})
    import dataclasses
    small = dataclasses.replace(servers.config_for('edu'), sftp=dataclasses.replace(servers.config_for('edu').sftp, db_max_bytes=3))
    from app.storage import upload
    res = upload(small, [('big.bin', b'1234')])
    assert 'Too large' in res[0]['msg']


def test_db_needs_the_settings_uri():
    from app.storage import upload
    cfg = make_config()
    import dataclasses
    cfg = dataclasses.replace(cfg, sftp=dataclasses.replace(cfg.sftp, protocol='db'))
    from app.errors import ApiError
    with pytest.raises(ApiError) as e:
        upload(cfg, [('a.txt', b'x')])
    assert e.value.status == 503
