"""Files of screen records: be -> fileapi /internal/files/<tenant>/(put|get|delete), for every 保存先."""
import base64
import os
from contextlib import contextmanager

import pytest

from conftest import FakeSFTP, make_config
from test_backends import FakeFTP, FakeS3, SERVER
from app import create_app
from app.tenants import TenantServers

SECRET = 'x' * 20
PATH = '12/34/c00005/k1_契約書.pdf'


def internal_client(fetch):
    app = create_app(make_config(settings_uri='http://be/internal/file-servers', internal_secret=SECRET))
    app.config['TENANTS'] = TenantServers(app.config['FILE'], fetch=fetch)
    return app.test_client()


def call(client, op, body, secret=SECRET):
    return client.post(f'/internal/files/edu/{op}', json=body, headers={'X-Internal-Secret': secret})


def crud(client):
    data = base64.b64encode(b'%PDF contract').decode()
    put = call(client, 'put', {'path': PATH, 'data': data})
    assert put.status_code == 200, put.get_data(as_text=True)
    assert put.get_json() == {'path': PATH, 'size': 13}
    got = call(client, 'get', {'path': PATH})
    assert got.status_code == 200 and base64.b64decode(got.get_json()['data']) == b'%PDF contract'
    # replaced in place (update)
    call(client, 'put', {'path': PATH, 'data': base64.b64encode(b'v2').decode()})
    assert base64.b64decode(call(client, 'get', {'path': PATH}).get_json()['data']) == b'v2'
    dele = call(client, 'delete', {'paths': [PATH, '12/34/c00005/none.txt']})
    assert [d['deleted'] for d in dele.get_json()] == [True, True]
    assert call(client, 'get', {'path': PATH}).status_code == 404


def test_sftp(monkeypatch, tmp_path):
    os.makedirs(tmp_path / 'home/dev/upload')

    @contextmanager
    def connect(cfg):
        yield FakeSFTP(tmp_path)

    monkeypatch.setattr('app.sftp.connect', connect)
    crud(internal_client(lambda t: {'file': {**SERVER, 'protocol': 'sftp', 'database': 'upload'}}))
    assert os.path.isdir(tmp_path / 'home/dev/upload/12/34/c00005')     # below 保存先フォルダ / page / record / field


@pytest.mark.parametrize('proto', ['ftp', 'ftps'])
def test_ftp(monkeypatch, proto):
    FakeFTP.store, FakeFTP.dirs = {}, set()
    monkeypatch.setattr('app.ftp.client_for', lambda cfg: FakeFTP())
    crud(internal_client(lambda t: {'file': {**SERVER, 'protocol': proto}}))


def test_s3(monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr('app.s3.client_for', lambda cfg, endpoint, region: s3)
    crud(internal_client(lambda t: {'file': {**SERVER, 'protocol': 's3', 'host': 'jprep-files'}}))
    assert s3.objects == {}


def test_db(monkeypatch):
    rows = {}

    def http(self, op, body):
        p = body['path']
        if op == 'put':
            rows[p] = base64.b64decode(body['data'])
            return {}
        if p not in rows:
            raise FileNotFoundError(p)
        if op == 'delete':
            del rows[p]
            return {}
        return {'size': len(rows[p])} if body.get('head') else {'size': len(rows[p]), 'data': base64.b64encode(rows[p]).decode()}

    monkeypatch.setattr('app.dbstore.DbStore._http', http)
    crud(internal_client(lambda t: {'file': {'protocol': 'db', 'database': 'files'}}))


def test_secret_and_paths(monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr('app.s3.client_for', lambda cfg, endpoint, region: s3)
    client = internal_client(lambda t: {'file': {**SERVER, 'protocol': 's3', 'host': 'b-files'}})
    assert call(client, 'get', {'path': PATH}, secret='wrong' * 5).status_code == 403
    assert client.post('/internal/files/edu/get', json={'path': PATH}).status_code == 403     # no secret, no token needed
    assert call(client, 'put', {'path': '../../etc/passwd', 'data': 'eA=='}).status_code == 403
    assert call(client, 'nope', {}).status_code == 404
