"""Owner PWA: only /owner/app is served, and only an Owner session reads Owner data.

Run from the repository root: python -m pytest storefront/owner_pwa_tests
"""
import hashlib
import re
import secrets
import socket

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from storefront import pay, server

OWNER_KEY = 'synthetic-owner-key-' + 'x' * 40
MOBILE_KEY = 'synthetic-mobile-read-only-key-' + 'y' * 32
ASP_PASSWORD = 'synthetic-partner-password'
LOGIN = '/api/owner/login'


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, 'DATABASE_URL', '')  # never a configured production database
    monkeypatch.setattr(server, 'DB_PATH', str(tmp_path / 'owner-pwa.sqlite'))
    monkeypatch.setattr(server, 'owner_key', lambda: OWNER_KEY)
    monkeypatch.setenv('AVARA_OWNER_MOBILE_KEY', MOBILE_KEY)
    for name in ('BREVO_API_KEY', 'AVARA_STORE_SMTP_HOST', 'SUPABASE_URL', 'SUPABASE_SERVICE_ROLE_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, '_signup_cache', (0.0, None))
    connect = socket.socket.connect

    def local_only(sock, address):
        if address[0] in ('127.0.0.1', '::1'):
            return connect(sock, address)
        raise AssertionError('Network access is disabled in these tests')

    monkeypatch.setattr(socket.socket, 'connect', local_only)
    with TestClient(server.app, base_url='https://testserver') as c:
        yield c


def with_passkey(client, path, body, headers):
    """The full Owner sign-in alone is refused. Then only the passkey step is replaced: it has its own tests in security_tests/test_owner_fresh_passkey.py."""
    assert client.post(path, json=body, headers=headers).status_code == 428
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pay, 'owner_change', lambda *_: (None, 'owner:synthetic'))
        patch.setattr(pay, 'begin_change', lambda *_: None)
        return client.post(path, json=body, headers=headers)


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


def test_mobile_owner_role_is_server_enforced_read_only_and_redacted(client):
    made = client.post('/api/account', json={'name': 'Mobile Privacy Fixture', 'email': 'mobile.fixture@example.test',
                                              'password': 'synthetic-password-123'})
    assert made.status_code == 200, made.text
    login = client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    assert login.status_code == 200, login.text
    assert login.json()['access'] == 'read-only'
    assert all(flag in login.headers['set-cookie'] for flag in ('HttpOnly', 'Secure', 'SameSite=strict'))
    assert client.get('/api/owner/mobile/session').status_code == 200
    for path in ('/api/owner/session', '/api/owner/accounts', '/api/owner/entitlements', '/api/owner/audit'):
        assert client.get(path).status_code == 403, path
    for path in ('/api/owner/mobile/overview', '/api/owner/mobile/customers',
                 '/api/owner/mobile/orders', '/api/owner/mobile/installations', '/api/owner/mobile/activity'):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
        assert response.headers['cache-control'] == 'no-store'
    directory = client.get('/api/owner/mobile/customers').json()['customers']
    fixture = next(item for item in directory if item['name'] == 'Mobile Privacy Fixture')
    assert 'id' not in fixture and fixture['email'] != 'mobile.fixture@example.test'
    assert client.post('/api/owner/mobile/customers/search', json={'q': 'mobile.fixture@example.test'}).status_code == 403
    searched = client.post('/api/owner/mobile/customers/search', json={'q': 'mobile.fixture@example.test'},
                           headers={'X-CSRF-Token': login.json()['csrf']})
    assert searched.status_code == 200 and searched.json()['customers'][0]['email'] != 'mobile.fixture@example.test'
    assert client.post('/api/owner/mobile/logout').status_code == 403  # CSRF required
    assert client.post('/api/owner/mobile/logout', headers={'X-CSRF-Token': login.json()['csrf']}).status_code == 200
    assert client.get('/api/owner/mobile/session').status_code == 401


def test_owner_mobile_key_cannot_escalate_to_full_access(client):
    client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    assert client.post('/api/owner/license-orders/approve', json={'code': 'AVR-0000-0000'}).status_code == 403
    assert client.post('/api/owner/orders/app/1/delete').status_code == 403


def test_expired_mobile_session_is_rejected(client):
    client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    token = client.cookies.get(server.OWNER_COOKIE)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with server.db() as con:
        con.execute('UPDATE owner_sessions SET expires=? WHERE token_hash=?', (int(server.time.time()) - 1, digest))
    assert client.get('/api/owner/mobile/session').status_code == 401


def test_order_and_entitlement_physical_deletion_are_disabled(client):
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    headers = {'X-CSRF-Token': login.json()['csrf']}
    assert client.post('/api/owner/orders/app/1/delete', headers=headers).status_code == 410
    assert client.post('/api/owner/entitlements/1/delete', headers=headers).status_code == 410


def test_archives_preserve_orders_and_restore_without_side_effects(client):
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    headers = {'X-CSRF-Token': login.json()['csrf']}
    with server.db() as con:
        con.execute("INSERT INTO app_installations(id,token_hash,legacy_code,platform,created,last_seen) VALUES (?,?,?,?,?,?)",
                    ('ins_' + 'a' * 24, 'token-hash-a', 'AVR-TEST-A', 'windows', 1, 1))
        con.execute("INSERT INTO activation_codes(code_hash,installation_id,nonce,hint,status,created,expires_at) VALUES (?,?,?,?,?,?,?)",
                    ('hash-a', 'ins_' + 'a' * 24, 'nonce-a', 'AVR-TEST-A', 'rejected', 1, 2))
        con.execute("INSERT INTO license_orders(id,installation_id,plan_id,price_inr,status,code_hash,created) VALUES (?,?,?,?,?,?,?)",
                    (901, 'ins_' + 'a' * 24, 'basic', 15000, 'rejected', 'hash-a', 1))
    archived = with_passkey(client, '/api/owner/archives', {'source_type': 'app_order', 'record_id': '901', 'reason': 'Synthetic test archive'}, headers)
    assert archived.status_code == 200, archived.text
    with server.db() as con:
        assert con.execute('SELECT status,price_inr FROM license_orders WHERE id=901').fetchone() == ('rejected', 15000)
        assert con.execute("SELECT COUNT(*) FROM owner_archives WHERE source_type='app_order' AND record_id='901' AND restored_at IS NULL").fetchone()[0] == 1
    listed = client.get('/api/owner/archives?q=901')
    assert listed.status_code == 200 and listed.json()['archives'][0]['record_id'] == '901'
    restored = with_passkey(client, '/api/owner/archives/' + archived.json()['id'] + '/restore', {}, headers)
    assert restored.status_code == 200
    with server.db() as con:
        assert con.execute("SELECT restored_at FROM owner_archives WHERE id=?", (archived.json()['id'],)).fetchone()[0] is not None
        assert con.execute('SELECT status,price_inr FROM license_orders WHERE id=901').fetchone() == ('rejected', 15000)


def test_archive_refuses_active_entitlement_and_mobile_cannot_archive(client):
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    headers = {'X-CSRF-Token': login.json()['csrf']}
    with server.db() as con:
        con.execute("INSERT INTO app_installations(id,token_hash,legacy_code,platform,created,last_seen) VALUES (?,?,?,?,?,?)",
                    ('ins_' + 'b' * 24, 'token-hash-b', 'AVR-TEST-B', 'windows', 1, 1))
        con.execute("INSERT INTO entitlements(id,installation_id,plan_id,tier,six_month,state,starts_at,expires_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (902, 'ins_' + 'b' * 24, 'basic', 'basic', 0, 'active', 1, int(server.time.time()) + 86400, 1))
    refused = with_passkey(client, '/api/owner/archives', {'source_type': 'entitlement', 'record_id': '902', 'reason': 'Synthetic active plan'}, headers)
    assert refused.status_code == 409
    client.post('/api/owner/logout', headers={'X-CSRF-Token': client.get('/api/owner/session').json()['csrf']})
    client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    assert client.post('/api/owner/archives', json={'source_type': 'entitlement', 'record_id': '902', 'reason': 'Attempt from mobile'}).status_code == 403


def test_customer_directory_read_does_not_link_an_installation(client):
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    made = client.post('/api/account', json={'name': 'Synthetic Buyer', 'email': 'buyer@example.test',
                                              'password': 'synthetic-password-123'})
    assert made.status_code == 200, made.text
    with server.db() as con:
        user_id = con.execute('SELECT id FROM users WHERE email=?', ('buyer@example.test',)).fetchone()[0]
        inst = 'ins_' + 'c' * 24
        con.execute('INSERT INTO app_installations(id,token_hash,legacy_code,platform,created,last_seen) VALUES (?,?,?,?,?,?)',
                    (inst, 'token-hash-c', 'AVR-TEST-C', 'windows', 100, 100))
        order_id = con.execute('INSERT INTO orders(user_id,plan,addon,terms_version,created,status,approved_at,platform) '
                               "VALUES (?,?,?,?,?,'approved',?,'windows') RETURNING id",
                               (user_id, 'Pro — ₹200/month', '', 'test', 100, 100)).fetchone()[0]
        con.execute('INSERT INTO entitlements(installation_id,legacy_code,plan_id,tier,six_month,state,starts_at,expires_at,legacy_order_id,updated_at) '
                    "VALUES (?,NULL,'pro','pro',0,'cancelled',100,200,?,100)", (inst, order_id))
    response = client.get('/api/owner/accounts')
    assert response.status_code == 200, response.text
    with server.db() as con:
        assert con.execute('SELECT user_id FROM app_installations WHERE id=?', (inst,)).fetchone()[0] is None


def test_order_filtered_rows_keep_global_status_counts(client):
    client.post(LOGIN, json={'key': OWNER_KEY})
    with server.db() as con:
        cur = con.execute('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?)',
                          ('Synthetic Orders', 'orders@example.test', b'salt', b'password'))
        user_id = cur.lastrowid
        approved = con.execute('INSERT INTO orders(user_id,plan,addon,terms_version,created,status,platform) '
                               "VALUES (?,?,?,?,?,'approved','windows') RETURNING id",
                               (user_id, 'Pro — ₹120', '', 'test', 100)).fetchone()[0]
        con.execute('INSERT INTO orders(user_id,plan,addon,terms_version,created,status,platform) '
                    "VALUES (?,?,?,?,?,'rejected','windows')", (user_id, 'Basic — ₹80', '', 'test', 101))
    result = client.get(f'/api/owner/license-orders?status=approved&q=%23{approved}')
    assert result.status_code == 200
    assert len(result.json()['orders']) == 1 and result.json()['orders'][0]['id'] == approved
    assert result.json()['counts']['approved'] == 1
    assert result.json()['counts']['rejected'] == 1


def test_command_centre_uses_verified_external_receipts_only(client, monkeypatch):
    monkeypatch.setenv('AVARA_OWNER_DATA_MODE', 'synthetic')
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    now = int(server.time.time())
    with server.db() as con:
        ids = []
        for name, email, segment in (
            ('External Fixture', 'external.fixture@example.test', 'external'),
            ('Internal Fixture', 'internal.fixture@example.test', 'internal_test'),
        ):
            cur = con.execute('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?)',
                              (name, email, b'salt', b'opaque-test-password'))
            ids.append(cur.lastrowid)
            con.execute('INSERT INTO owner_account_segments(user_id,segment,reason,updated_at,updated_by) VALUES (?,?,?,?,?)',
                        (cur.lastrowid, segment, 'test-only classification', now, 'test'))
        for event_id, account_id, event, amount, status in (
            ('verified-receipt', ids[0], 'receipt', 25000, 'verified'),
            ('verified-refund', ids[0], 'refund', 5000, 'verified'),
            ('internal-receipt', ids[1], 'receipt', 99000, 'verified'),
            ('pending-receipt', ids[0], 'receipt', 44000, 'pending'),
        ):
            con.execute('INSERT INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reason,recorded_at,recorded_by,verified_at,verified_by) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (event_id, 'manual', event_id, account_id, event, amount, 'INR', now, status,
                         'synthetic test evidence', event_id + '-fingerprint', event_id, 'test fixture', now, 'test',
                         now if status == 'verified' else None, 'test' if status == 'verified' else None))
        con.execute('INSERT INTO audit_log(at,actor,action,target,detail,ip) VALUES (?,?,?,?,?,?)',
                    (now, 'test', 'account_created', f'user:{ids[0]}', None, '127.0.0.1'))
    response = client.get('/api/owner/command-centre?days=7')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['environment'] == 'synthetic'
    assert data['payments']['verified_receipts'] == 1
    assert data['payments']['verified_refunds'] == 1
    assert data['payments']['net_paise'] == 20000
    assert data['growth'][-1]['date'] and len(data['growth']) == 8
    assert all('evidence' not in row for row in data['payment_rows'])
    ledger = client.post('/api/owner/payments/search', json={'status': 'verified', 'page': 1, 'per_page': 10},
                         headers={'X-CSRF-Token': login.json()['csrf']})
    assert ledger.status_code == 200 and ledger.json()['evidence_returned'] is False
    assert ledger.json()['total'] == 2 and len(ledger.json()['events']) == 2
    assert all('evidence_ciphertext' not in row for row in ledger.json()['events'])
    client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    assert client.post('/api/owner/payments/search', json={'page': 1}).status_code == 403


def test_owner_directory_search_is_paginated_and_classification_is_explicit(client):
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    with server.db() as con:
        for i in range(31):
            email = f'directory-{i:02d}@example.test'
            cur = con.execute('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?)',
                              (f'Directory Fixture {i:02d}', email, b'salt', b'opaque-test-password'))
            con.execute('INSERT INTO owner_account_segments(user_id,segment,reason,updated_at,updated_by) VALUES (?,?,?,?,?)',
                        (cur.lastrowid, 'external' if i % 2 else 'internal_test', 'test fixture only', int(server.time.time()), 'test'))
    response = client.post('/api/owner/customers/search', json={'q': 'directory-', 'page': 2,
                                                                 'per_page': 10, 'segment': 'external', 'sort': 'name'},
                           headers={'X-CSRF-Token': login.json()['csrf']})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['classification_available'] is True
    assert data['total'] == 15 and data['page'] == 2 and len(data['customers']) == 5
    assert all(row['segment'] == 'external' for row in data['customers'])
    assert response.headers['cache-control'] == 'no-store'


def test_mobile_payment_summaries_are_verified_masked_and_read_only(client):
    now = int(server.time.time())
    with server.db() as con:
        cur = con.execute('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?)',
                          ('Private Payment Fixture', 'payment.fixture@example.test', b'salt', b'opaque-test-password'))
        con.execute('INSERT INTO owner_account_segments(user_id,segment,reason,updated_at,updated_by) VALUES (?,?,?,?,?)',
                    (cur.lastrowid, 'external', 'test fixture', now, 'test'))
        con.execute('INSERT INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reason,recorded_at,recorded_by,verified_at,verified_by) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    ('mobile-visible-receipt', 'manual', 'private-source-id', cur.lastrowid, 'receipt', 32100, 'INR', now,
                     'verified', 'private-ciphertext', 'mobile-visible-fingerprint', 'mobile-visible-idempotency',
                     'test', now, 'test', now, 'test'))
    login = client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    assert login.status_code == 200
    response = client.get('/api/owner/mobile/payments?event_type=receipt')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['read_only'] is True and data['identity_returned'] is False and data['evidence_returned'] is False
    assert data['total'] == 1 and data['events'][0]['amount_paise'] == 32100
    assert 'account_email' not in data['events'][0] and 'source_id' not in data['events'][0]
    assert 'private-ciphertext' not in response.text and response.headers['cache-control'] == 'no-store'
    assert client.post('/api/owner/payments/search', json={'page': 1}).status_code == 403


def test_only_the_owner_app_is_served_and_it_is_unlisted(client):
    page = client.get('/owner/app/')
    for path in ('', 'app.js', 'sw.js'):  # an old saved copy must never outlive an update
        assert client.get('/owner/app/' + path).headers['cache-control'] == 'no-cache'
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


def test_command_centre_is_private_and_legacy_operations_remain_available(client):
    command = client.get('/owner')
    assert command.status_code == 200 and 'Business' not in command.text  # dashboard is served without exposing account data
    assert command.headers['cache-control'] == 'no-store'
    assert command.headers['x-robots-tag'] == 'noindex, nofollow, noarchive'
    assert all(label in command.text for label in ('Customers', 'Payments', 'Orders', 'Plans', 'Devices',
                                                     'Usage', 'Early Access', 'Support', 'Internal',
                                                     'Archive', 'Recycle bin', 'Audit history', 'Settings'))
    assert '[hidden]{display:none!important}' in command.text
    assert '<section id="login" class="login" hidden>' in command.text and '<div id="app" class="layout" hidden>' in command.text
    assert "if(r.ok){const d=await r.json();$('#checking').hidden=true;started(d)}" in command.text  # shown only after a yes
    legacy = client.get('/owner/admin')
    assert legacy.status_code == 200 and 'AVARA Owner' in legacy.text


def test_mobile_archive_is_server_read_only_and_redacted(client):
    full = client.post(LOGIN, json={'key': OWNER_KEY})
    full_csrf = {'X-CSRF-Token': full.json()['csrf']}
    archived = with_passkey(client, '/api/owner/archives', {'source_type': 'app_order', 'record_id': '819',
                                                            'reason': 'Synthetic archive reason containing private text'}, full_csrf)
    # Missing source record is refused; seed metadata directly to cover the mobile projection only.
    assert archived.status_code == 404
    with server.db() as con:
        con.execute("INSERT INTO owner_archives(id,source_type,record_id,reason,archived_at,archived_by) VALUES (?,?,?,?,?,?)",
                    ('synthetic-archive', 'app_order', '819', 'private synthetic reason', 1700000000, 'synthetic-owner'))
    client.post('/api/owner/logout', headers=full_csrf)
    mobile = client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    result = client.get('/api/owner/mobile/archive')
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    row = result.json()['archives'][0]
    assert row == {'type': 'app_order', 'archived_at': 1700000000}
    assert '819' not in result.text and 'private synthetic reason' not in result.text
    assert client.post('/api/owner/archives/synthetic-archive/restore', json={},
                       headers={'X-CSRF-Token': mobile.json()['csrf']}).status_code == 403


def test_early_access_directory_is_read_only_and_mobile_masks_contact(client):
    with server.db() as con:
        con.execute('INSERT INTO early_access_registrations(name,email,email_key,preferred_plan,operating_system,email_consent,ip_hash,feedback) '
                    "VALUES (?,?,?,?,?,?,?,?)", ('Synthetic Signup', 'signup@example.test', 'signup@example.test',
                                                  'pro', 'windows', 1, 'synthetic-hash', 'synthetic feedback'))
        before = con.execute('SELECT COUNT(*) FROM early_access_registrations').fetchone()[0]
    login = client.post(LOGIN, json={'key': OWNER_KEY})
    found = client.post('/api/owner/early-access/search', json={'q': 'signup@example.test', 'page': 1},
                        headers={'X-CSRF-Token': login.json()['csrf']})
    assert found.status_code == 200 and found.json()['total'] == 1
    assert found.json()['registrations'][0]['email'] == 'signup@example.test'
    assert client.post('/api/owner/logout', headers={'X-CSRF-Token': login.json()['csrf']}).status_code == 200
    mobile = client.post('/api/owner/mobile/login', json={'key': MOBILE_KEY})
    result = client.get('/api/owner/mobile/early-access')
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    assert result.json()['registrations'][0]['email'] != 'signup@example.test'
    assert client.post('/api/owner/early-access/search', json={'q': 'signup@example.test'},
                       headers={'X-CSRF-Token': mobile.json()['csrf']}).status_code == 403
    with server.db() as con:
        assert con.execute('SELECT COUNT(*) FROM early_access_registrations').fetchone()[0] == before
