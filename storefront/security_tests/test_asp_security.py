"""Isolated ASP authorization tests. Never uses the production database."""
import hashlib
import base64
import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from storefront import asp_security, pay, server


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(server, 'DATABASE_URL', '')
    monkeypatch.setattr(server, 'DB_PATH', str(tmp_path / 'isolated.db'))
    monkeypatch.setenv('AVARA_STORE_ADMIN_KEY', 'synthetic-owner-key-for-tests-only')
    monkeypatch.setenv('AVARA_STORE_SECURE_COOKIE', '1')
    with server.db() as con:
        for partner in ('alpha', 'bravo'):
            con.execute('INSERT INTO asp_partners(id,display_name,password_hash,active) VALUES (?,?,?,?)',
                        (partner, partner.title(), asp_security.hash_password(partner + '-test-password'), True))
    return [TestClient(server.app, base_url='https://testserver') for _ in range(3)]


def login(client, partner):
    response = client.post('/api/asp/login', json={'partner_id': partner, 'password': partner + '-test-password'})
    assert response.status_code == 200, response.text
    assert 'HttpOnly' in response.headers['set-cookie'] and 'Secure' in response.headers['set-cookie']
    assert 'SameSite=strict' in response.headers['set-cookie']
    return {'X-CSRF-Token': response.json()['csrf']}


def add(client, csrf, name):
    response = client.post('/api/asp/referrals', headers=csrf, json={
        'name': name, 'email': name + '@example.test', 'plan': 'pro', 'contact_ok': True})
    assert response.status_code == 200, response.text
    return response.json()['id']


def test_partner_isolation_and_owner_boundaries(isolated, monkeypatch):
    a, b, owner = isolated
    ca, cb = login(a, 'alpha'), login(b, 'bravo')
    aid, bid = add(a, ca, 'alice'), add(b, cb, 'bob')
    assert [r['id'] for r in a.get('/api/asp/dashboard').json()['referrals']] == [aid]
    assert [r['id'] for r in b.get('/api/asp/dashboard').json()['referrals']] == [bid]
    sent = []
    monkeypatch.setattr(server, 'queue_customer_email', lambda *args, **kwargs: sent.append(args) or True)
    payload = {'subject': 'Hello', 'message': 'Synthetic message'}
    assert a.post(f'/api/asp/referrals/{bid}/email', headers=ca, json=payload).status_code == 404
    assert b.post(f'/api/asp/referrals/{aid}/email', headers=cb, json=payload).status_code == 404
    assert not sent
    assert a.post(f'/api/asp/referrals/{aid}/email', headers=ca, json=payload).status_code == 200
    assert len(sent) == 1
    assert a.patch(f'/api/owner/asp/referrals/{bid}', headers=ca, json={'status': 'joined'}).status_code == 401
    assert a.put('/api/owner/asp/settings', headers=ca, json={}).status_code in (401, 422)
    assert a.post(f'/api/asp/referrals/{aid}/email', json=payload).status_code == 403
    assert owner.post('/api/owner/login', json={'key': 'synthetic-owner-key-for-tests-only'}).status_code == 200
    assert owner.get('/api/owner/asp/dashboard?partner_id=bravo').json()['referrals'][0]['id'] == bid
    assert a.get('/api/owner/asp/dashboard?partner_id=bravo').status_code == 401
    csrf = owner.get('/api/owner/session').json()['csrf']
    mark = lambda: owner.patch(f'/api/owner/asp/referrals/{bid}', headers={'X-CSRF-Token': csrf}, json={'status': 'joined'}).status_code  # noqa: E731
    assert mark() in (428, 503) and b.get('/api/asp/dashboard').json()['joined'] == 0   # the sign-in alone is not enough
    # only for what the change does; the passkey itself is tested in test_owner_fresh_passkey.py
    monkeypatch.setattr(pay, 'owner_change', lambda *_: (None, 'owner:synthetic'))
    monkeypatch.setattr(pay, 'begin_change', lambda *_: None)
    assert mark() == 200
    assert a.get('/api/asp/dashboard').json()['joined'] == 0
    assert b.get('/api/asp/dashboard').json()['joined'] == 1


def test_session_expiry_logout_disable_and_injection(isolated):
    a, b, _ = isolated
    ca = login(a, 'alpha')
    assert a.post('/api/asp/logout', headers=ca).status_code == 200
    assert a.get('/api/asp/dashboard').status_code == 401
    assert a.post('/api/asp/login', json={'partner_id': "x' OR 1=1 --", 'password': 'anything'}).status_code == 401
    cb = login(b, 'bravo')
    with server.db() as con:
        con.execute("UPDATE asp_partners SET active=0 WHERE id='bravo'")
    assert b.get('/api/asp/dashboard').status_code == 401
    login(a, 'alpha')
    with server.db() as con:
        con.execute("UPDATE asp_partner_sessions SET expires=? WHERE partner_id='alpha'", (int(time.time()) - 1,))
    assert a.get('/api/asp/dashboard').status_code == 401


def test_report_only_and_rate_limit(isolated):
    a, _, _ = isolated
    page = a.get('/ASP')
    policy = page.headers['content-security-policy-report-only']
    assert "'unsafe-eval'" not in policy and 'sha256-' in policy
    assert page.headers['content-security-policy'] == "frame-ancestors 'none'"
    assert a.post('/api/csp-report', json={'csp-report': {'effective-directive': 'script-src'}}).status_code == 204
    for _ in range(10):
        assert a.post('/api/asp/login', json={'partner_id': 'unknown', 'password': 'wrong'}).status_code == 401
    assert a.post('/api/asp/login', json={'partner_id': 'unknown', 'password': 'wrong'}).status_code == 429


def test_legacy_sqlite_records_preserved(monkeypatch, tmp_path):
    path = tmp_path / 'legacy.db'
    with sqlite3.connect(path) as con:
        con.executescript(server.ASP_SQLITE_SCHEMA)
        con.execute("INSERT INTO asp_referrals(name,email,email_key,plan,created_at,updated_at) "
                    "VALUES ('Legacy','legacy@example.test','legacy@example.test','basic',1,1)")
    monkeypatch.setattr(server, 'DATABASE_URL', '')
    monkeypatch.setattr(server, 'DB_PATH', str(path))
    with server.db() as con:
        assert con.execute('SELECT partner_id FROM asp_referral_owners').fetchone()[0] == 'lavith'
        assert con.execute('SELECT active FROM asp_partners WHERE id=?', ('lavith',)).fetchone()[0] == 0
        assert con.execute('SELECT COUNT(*) FROM asp_referrals').fetchone()[0] == 1


def test_password_hashes_are_salted():
    one = asp_security.hash_password('synthetic-password-123')
    two = asp_security.hash_password('synthetic-password-123')
    assert one != two and asp_security.verify_password('synthetic-password-123', one)
    assert not asp_security.verify_password('wrong', one)
    assert not asp_security.verify_password('wrong', 'malformed')


def test_duplicate_email_is_scoped_to_partner(isolated):
    a, b, _ = isolated
    ca, cb = login(a, 'alpha'), login(b, 'bravo')
    add(a, ca, 'shared')
    add(b, cb, 'shared')
    assert a.post('/api/asp/referrals', headers=ca, json={
        'name': 'shared', 'email': 'shared@example.test'}).status_code == 409
    assert len(a.get('/api/asp/dashboard').json()['referrals']) == 1
    assert len(b.get('/api/asp/dashboard').json()['referrals']) == 1


def test_cross_origin_mutations_are_refused(isolated):
    a, _, _ = isolated
    csrf = login(a, 'alpha')
    payload = {'name': 'test', 'email': 'test@example.test'}
    assert a.post('/api/asp/referrals', headers={**csrf, 'Origin': 'https://evil.example'},
                  json=payload).status_code == 403
    assert a.post('/api/asp/referrals', headers={**csrf, 'Origin': 'https://testserver'},
                  json=payload).status_code == 200


def test_inline_script_hashes_match_served_pages(isolated):
    a, _, _ = isolated
    for route in ('/', '/account.html', '/ASP', '/owner', '/phone'):
        page = a.get(route)
        assert page.status_code == 200
        policy = page.headers['content-security-policy-report-only']
        for attrs, body in re.findall(r'<script\b([^>]*)>(.*?)</script\s*>', page.text, re.I | re.S):
            if 'src=' in attrs or not body:
                continue
            digest = base64.b64encode(hashlib.sha256(body.replace('\r\n', '\n').encode()).digest()).decode()
            assert "'sha256-" + digest + "'" in policy


def test_sent_emails_are_private_to_each_partner(isolated):
    a, b, _ = isolated
    for client, partner in ((a, 'alpha'), (b, 'bravo')):
        headers = login(client, partner)
        made = client.post('/api/asp/referrals', headers=headers,
                           json={'name': partner, 'email': f'{partner}@example.test', 'contact_ok': True})
        assert made.status_code == 200, made.text
        sent = client.post(f"/api/asp/referrals/{made.json()['id']}/email", headers=headers,
                           json={'subject': partner, 'message': 'private'})
        assert sent.status_code == 200, sent.text
    assert [m['subject'] for m in a.get('/api/asp/emails').json()['emails']] == ['alpha']
    assert [m['subject'] for m in b.get('/api/asp/emails').json()['emails']] == ['bravo']
