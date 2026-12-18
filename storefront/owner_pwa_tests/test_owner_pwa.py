"""Owner PWA: only /owner/app is served, and only an Owner session reads Owner data.

Run from the repository root: python -m pytest storefront/owner_pwa_tests
"""
import re
import secrets
import socket

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from storefront import server

OWNER_KEY = 'synthetic-owner-key-' + 'x' * 40
ASP_PASSWORD = 'synthetic-partner-password'
LOGIN = '/api/owner/login'


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, 'DATABASE_URL', '')  # never a configured production database
    monkeypatch.setattr(server, 'DB_PATH', str(tmp_path / 'owner-pwa.sqlite'))
    monkeypatch.setattr(server, 'owner_key', lambda: OWNER_KEY)
    for name in ('BREVO_API_KEY', 'AVARA_STORE_SMTP_HOST'):
        monkeypatch.delenv(name, raising=False)
    connect = socket.socket.connect

    def local_only(sock, address):
        if address[0] in ('127.0.0.1', '::1'):
            return connect(sock, address)
        raise AssertionError('Network access is disabled in these tests')

    monkeypatch.setattr(socket.socket, 'connect', local_only)
    with TestClient(server.app, base_url='https://testserver') as c:
        yield c


def private_routes():
    for route in server.app.routes:
        if isinstance(route, APIRoute) and route.path.startswith(('/api/owner', '/api/admin')) and route.path != LOGIN:
            for method in route.methods:
                yield method, re.sub(r'\{[^}]+\}', '1', route.path)


def assert_no_owner_access(client, who):
    routes = sorted(private_routes())
    assert len(routes) > 20
    for method, path in routes:
        response = client.request(method, path, json=None if method == 'GET' else {})
        # 422 is the body check refusing {} before the handler runs; a GET must be refused for who is asking.
        allowed = (401, 403) if method == 'GET' else (401, 403, 422)
        assert response.status_code in allowed, (who, method, path, response.status_code, response.text[:200])


def test_visitor_has_no_owner_access(client):
    assert_no_owner_access(client, 'visitor')


def test_signed_in_customer_has_no_owner_access(client):
    made = client.post('/api/account', json={'name': 'Dummy Customer', 'email': 'dummy.customer@example.test',
                                              'password': 'test-password-123'})
    assert made.status_code == 200, made.text
    signed = client.post('/api/login', json={'email': 'dummy.customer@example.test', 'password': 'test-password-123'})
    assert signed.status_code == 200, signed.text
    assert client.get('/api/session').status_code == 200
    assert_no_owner_access(client, 'customer')


def test_signed_in_asp_partner_has_no_owner_access(client):
    with server.db() as con:
        con.execute('INSERT INTO asp_partners(id,display_name,password_hash,active) VALUES (?,?,?,1)',
                    ('dummy-partner', 'Dummy Partner', server.asp_security.hash_password(ASP_PASSWORD)))
    made = client.post('/api/asp/login', json={'partner_id': 'dummy-partner', 'password': ASP_PASSWORD})
    assert made.status_code == 200, made.text
    assert client.get('/api/asp/session').status_code == 200
    assert_no_owner_access(client, 'asp')


def test_owner_session_is_protected_revocable_and_never_cached(client):
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    assert login.status_code == 200, login.text
    assert all(flag in login.headers['set-cookie'] for flag in ('HttpOnly', 'Secure', 'SameSite=strict'))
    for path in ('/api/owner/session', '/api/owner/entitlements', '/api/owner/license-orders', '/api/owner/audit',
                 '/api/owner/ai', '/api/owner/calls', '/api/owner/emails', '/api/owner/asp/dashboard', '/api/admin/reviews'):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
        assert response.headers['cache-control'] == 'no-store', path
    assert client.post('/api/owner/logout').status_code == 403  # no CSRF token
    assert client.post('/api/owner/logout', headers={'X-CSRF-Token': login.json()['csrf']}).status_code == 200
    refused = client.get('/api/owner/session')
    assert refused.status_code == 401 and refused.headers['cache-control'] == 'no-store'


def test_only_the_owner_app_is_served_and_it_is_unlisted(client):
    page = client.get('/owner/app/')
    assert page.status_code == 200 and '<title>AVARA Owner</title>' in page.text
    assert 'noindex' in page.headers['x-robots-tag'] and 'name="robots" content="noindex' in page.text
    manifest = client.get('/owner/app/manifest.webmanifest').json()
    assert manifest['start_url'] == manifest['scope'] == manifest['id'] == '/owner/app/'
    for icon in manifest['icons']:
        assert client.get(icon['src']).headers['content-type'] == 'image/png'
    assert client.get('/owner/app/sw.js').status_code == 200
    for path in ('/app/', '/app/manifest.webmanifest', '/app/sw.js'):
        assert client.get(path).status_code == 404, path
    for path in ('/', '/sitemap.xml'):
        assert '/owner/app' not in client.get(path).text, path
    assert 'Disallow: /owner' in client.get('/robots.txt').text
