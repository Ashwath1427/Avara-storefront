"""A stolen Owner sign-in or Owner key alone changes no plan, order, account, commission or email: each needs a fresh passkey for exactly that."""
import inspect
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from storefront import licensing, pay, server
from storefront.security_tests.test_owner_boundaries import COMPETING, confirmed_first, open_recovery, while_it_commits
from storefront.security_tests.test_owner_recovery import trusted  # noqa: F401
from storefront.security_tests.test_pay import OWNER_KEY, PG_URL, REVIEWER, SIGNED, shop, token_of  # noqa: F401

INST = licensing.installation_id(token_of(1))
ACTIONS = [
    ('POST', '/api/owner/entitlements/1', {'action': 'extend', 'days': 30}),
    ('POST', '/api/admin/order/1/subscription', {'action': 'renew'}),
    ('POST', '/api/admin/order/1/delete', None),
    ('POST', '/api/admin/order/1/restore', None),
    ('POST', '/api/owner/archives', {'source_type': 'app_order', 'record_id': '1', 'reason': 'Synthetic'}),
    ('POST', '/api/owner/archives/abc/restore', {}),
    ('POST', '/api/owner/ai/computer', {'installation_id': INST, 'add': True}),
    ('POST', '/api/owner/ai/list', {'email': 'customer1@example.test', 'list': 'unlimited', 'add': True}),
    ('PATCH', '/api/owner/asp/referrals/1', {'status': 'joined'}),
    ('PUT', '/api/owner/asp/settings', {'join_target': 1, 'income_target_paise': 1, 'basic_commission_paise': 1, 'pro_commission_paise': 1}),
    ('POST', '/api/owner/reward-lock/reset', None),
    ('POST', '/api/owner/free-computers/release', {'user_id': 1, 'reason': 'Synthetic'}),
    ('POST', '/api/owner/accounts/link-plan', {'entitlement_id': 1}),
    ('POST', '/api/owner/accounts/delete', {'ids': [1], 'typed': 'DELETE', 'paid_confirmed': True}),
    ('POST', '/api/owner/license-orders/1/reject', {'reason': 'Synthetic'}),
    ('POST', '/api/owner/license-orders/1/hold', {'reason': 'Synthetic'}),
    ('POST', '/api/owner/email', {'email': 'customer1@example.test', 'subject': 'Synthetic', 'message': 'Synthetic'}),
    ('POST', '/api/owner/email-switches', {'kind': 'update_released', 'on': True}),
    ('POST', '/api/owner/emails/bin/empty', None),
    ('POST', '/api/owner/early-access/1/retry', {'targets': ['customer_email']}),
]
# Every other changing Owner route, and why the sign-in is enough. A new route belongs here or needs a passkey.
SIGN_IN_ENOUGH = {
    '/api/owner/login', '/api/owner/logout', '/api/owner/mobile/login', '/api/owner/mobile/logout', '/api/owner/passkey/start', '/api/owner/passkey/finish',
    # only look something up
    '/api/owner/mobile/customers/search', '/api/owner/early-access/search', '/api/owner/payments/search', '/api/owner/customers/search',
    '/api/owner/accounts/delete-preview', '/api/owner/pay/customers', '/api/owner/pay/settings/check',
    # permanently switched off (410)
    '/api/owner/orders/{source}/{order_id}/delete', '/api/owner/entitlements/{entitlement_id}/delete',
    # can be undone with one click and reach no customer
    '/api/admin/review/{review_id}', '/api/owner/emails/bin', '/api/owner/emails/restore',
    # have rules of their own: the first device, a written recovery code
    '/api/owner/pay/setup/start', '/api/owner/pay/setup/finish', '/api/owner/pay/recovery/start',
}


def everything(shop):  # noqa: F811
    tables = ('entitlements', 'license_orders', 'activation_codes', 'users', 'app_installations', 'orders', 'audit_log', 'email_log')
    return {t: sorted(map(repr, shop.rows(f'SELECT * FROM {t}'))) for t in tables}


def ask(shop, action, web=None, headers=None, **extra):  # noqa: F811
    method, path, body = action
    body = {**(body or {}), **extra} if extra else body
    return (web or shop.owner).request(method, path, headers=headers or shop.owner_headers, json=body)


@pytest.fixture
def customer(trusted):  # noqa: F811
    trusted.customer()
    trusted.order()
    return trusted


def test_a_sign_in_or_the_owner_key_alone_changes_nothing(customer):
    before = everything(customer)
    for action in ACTIONS:
        customer.run('DELETE FROM rate_limits')
        for web, headers in ((None, None), (customer.client(), {'Authorization': 'Bearer ' + OWNER_KEY})):
            answer = ask(customer, action, web, headers)
            assert answer.status_code == 428 and answer.json()['confirm']['people'], (action, answer.status_code, answer.text)
        assert ask(customer, action, customer.client()).status_code == 401, action
        assert ask(customer, action, customer.phone()).status_code in (401, 403), action   # the phone app may only look
    after = everything(customer)
    after['audit_log'] = [r for r in after['audit_log'] if 'owner_mobile_login' not in r]
    assert after == before


def test_a_passkey_confirms_one_action_with_exactly_these_values(customer):
    extend, order = ACTIONS[0], customer.rows('SELECT id FROM license_orders')[0][0]
    hold = ('POST', f'/api/owner/license-orders/{order}/hold', {'reason': 'Synthetic'})
    proof = customer.proof(ask(customer, hold))
    assert ask(customer, extend, confirm=proof).status_code == 403                              # another action
    assert ask(customer, (*hold[:2], {'reason': 'Changed'}), confirm=proof).status_code == 403   # another value
    assert customer.rows('SELECT note FROM license_orders') == [(None,)]
    assert ask(customer, hold, confirm=proof).status_code == 200
    assert ask(customer, hold, confirm=proof).status_code == 403                                # used up
    assert customer.rows('SELECT note FROM license_orders') == [('On hold: Synthetic',)]
    assert customer.rows("SELECT actor FROM audit_log WHERE action='license_order_on_hold'") == [('reviewer:reviewer.one@example.test',)]


def test_an_action_without_values_and_one_that_is_not_a_post(customer):
    now = int(time.time())
    customer.run("INSERT INTO orders(user_id,plan,addon,terms_version,created,status) VALUES (?,'Pro','','1',?,'rejected')", (customer.rows('SELECT id FROM users')[0][0], now))
    order = customer.rows('SELECT MAX(id) FROM orders')[0][0]
    hide = ('POST', f'/api/admin/order/{order}/delete', None)
    assert ask(customer, hide, confirm=customer.proof(ask(customer, hide))).status_code == 200
    assert customer.rows('SELECT deleted_at FROM orders WHERE id=?', (order,))[0][0] >= now
    for table in ('asp_referrals(id INTEGER PRIMARY KEY,status TEXT,plan TEXT)', 'asp_referral_owners(referral_id INTEGER)'):
        customer.run(f'CREATE TABLE IF NOT EXISTS {table}')                                      # the PostgreSQL test database has no partner tables
    patch = ('PATCH', '/api/owner/asp/referrals/999', {'status': 'joined'})
    assert ask(customer, patch, confirm=customer.proof(ask(customer, patch))).status_code == 404   # confirmed, then looked at


def test_deleting_an_account_needs_the_passkey_and_the_typed_word(customer):
    user = customer.rows('SELECT id FROM users')[0][0]
    delete = ('POST', '/api/owner/accounts/delete', {'ids': [user], 'typed': 'delete', 'paid_confirmed': True})
    assert ask(customer, delete).status_code == 400                                              # not even a question for the passkey
    assert customer.rows('SELECT COUNT(*) FROM users WHERE id=?', (user,)) == [(1,)]
    delete[2]['typed'] = 'DELETE'
    done = ask(customer, delete, confirm=customer.proof(ask(customer, delete)))
    assert done.status_code == 200, done.text


def test_update_emails_go_out_only_after_a_passkey(customer):
    sent = []
    customer.monkeypatch.setattr(server, '_send_update_now', lambda version, _approver: (sent.append(version), server._update_send_lock.release()))
    customer.monkeypatch.setattr(server, '_update_email_now', lambda: ('9.9.9', 'Subject', 'Body'))
    send = ('POST', '/api/owner/update-emails/send', {'version': '9.9.9', 'preview': server._update_email_confirm('9.9.9', 'Subject', 'Body')})
    for _ in range(2):  # the second question shows that a refused try does not leave the send locked
        asked = ask(customer, send)
        assert asked.status_code == 428 and not sent
    assert ask(customer, send, confirm=customer.proof(asked)).status_code == 200
    time.sleep(0.2)
    assert sent == ['9.9.9']


CATALOG = ('POST', '/api/admin/releases/publish-catalog', None)


@pytest.fixture
def catalog(customer):
    """Release delivery switched on, with a made-up file storage. Every upload is noted; `during` runs in the middle of one."""
    uploads, during = [], []

    class Done:
        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda self, *_: None  # noqa: E731
        read = lambda self, *_: b''  # noqa: E731

    def urlopen(request, timeout):
        assert request.full_url == 'https://storage.invalid/storage/v1/object/avara-releases/release-catalog.json'
        uploads.append(request.data)
        for step in during:
            step()
        return Done()
    for name, value in {'installer_downloads': lambda: True, 'PART_RELEASE': {'enabled': True, 'platforms': {}}, 'platform_release_enabled': lambda *_: False}.items():
        customer.monkeypatch.setattr(server, name, value)
    customer.monkeypatch.setenv('SUPABASE_URL', 'https://storage.invalid')
    customer.monkeypatch.setenv('SUPABASE_SERVICE_ROLE_KEY', 'synthetic')
    customer.monkeypatch.setattr(server.urllib.request, 'urlopen', urlopen)
    return customer, uploads, during


@pytest.mark.parametrize('what', COMPETING)
def test_the_release_list_is_not_uploaded_when_something_came_first(catalog, what):
    shop, uploads, _during = catalog  # noqa: F811
    change, status = COMPETING[what]
    shop.monkeypatch.setattr(pay, 'confirmed', confirmed_first(None, None, None, shop))
    answer = while_it_commits(change, lambda: ask(shop, CATALOG, confirm=SIGNED))
    assert answer.status_code == status and not uploads, answer.text
    assert shop.rows("SELECT COUNT(*) FROM audit_log WHERE action='release_catalog_published'") == [(0,)]


def test_nothing_comes_between_the_last_check_and_the_upload(catalog):
    shop, uploads, during = catalog  # noqa: F811
    seen, threads = [], []

    def recovery():
        with server.db() as con:
            con.execute('BEGIN IMMEDIATE')
            open_recovery(con)
        seen.append('recovery')

    def try_it():
        threads.append(threading.Thread(target=recovery))
        threads[0].start()
        threads[0].join(1)
        seen.append('still waiting' if threads[0].is_alive() else 'came between')
    during.append(try_it)
    assert ask(shop, CATALOG, shop.client(), {'Authorization': 'Bearer ' + OWNER_KEY}).status_code == 428 and not uploads   # the key alone
    assert ask(shop, CATALOG, confirm=shop.proof(ask(shop, CATALOG))).status_code == 200
    threads[0].join(20)
    assert seen == ['still waiting', 'recovery'] and len(uploads) == 1
    assert shop.rows("SELECT actor FROM audit_log WHERE action='release_catalog_published'") == [('reviewer:reviewer.one@example.test',)]


def test_a_failed_upload_is_not_on_record_as_published(catalog):
    shop, _uploads, during = catalog  # noqa: F811

    def broken():
        raise OSError('synthetic')
    during.append(broken)
    assert ask(shop, CATALOG, confirm=shop.proof(ask(shop, CATALOG))).status_code == 503
    assert shop.rows("SELECT COUNT(*) FROM audit_log WHERE action='release_catalog_published'") == [(0,)]


RETRY = '/api/owner/early-access/1/retry'
REAL_SEND = server._send_text_email
STATES = 'SELECT sheets_status,owner_email_status,customer_email_status FROM early_access_registrations'


@pytest.fixture
def early(customer):
    """One person on the Early Access list, nothing delivered yet. `sent` notes every email; `during` runs while one goes out."""
    if customer.backend == 'postgres':
        with server.db() as con:
            con.execute((Path(server.__file__).parent / 'supabase-early-access.sql').read_text(encoding='utf-8'))
            con.execute("ALTER TABLE early_access_registrations ADD COLUMN IF NOT EXISTS program_version TEXT NOT NULL DEFAULT '1.3.3'")
    key, value = ('', '') if customer.backend == 'postgres' else (',email_key', ",'early@example.test'")
    customer.run(f"INSERT INTO early_access_registrations(name,email,preferred_plan,operating_system,email_consent{key}) VALUES "
                 f"('Synthetic','early@example.test','free','windows',?{value})", (True,))
    customer.monkeypatch.setattr(server, 'early_access_integrations_configured', lambda: True)
    customer.monkeypatch.setattr(server, 'early_access_owner_email', lambda: 'owner@example.test')
    customer.monkeypatch.setattr(server, '_post_early_access_sheet', lambda *_: sent.append('sheet'))
    sent, during = [], []

    def send(to, *_):
        sent.append(to)
        for step in list(during):
            step(to)
    customer.monkeypatch.setattr(server, '_send_text_email', send)
    return customer, sent, during


def retry(shop, *targets, **more):  # noqa: F811
    """(status, text) of one retry that really is confirmed with the passkey."""
    body = {'targets': list(targets), **more}
    answer = ask(shop, ('POST', RETRY, body), confirm=shop.proof(ask(shop, ('POST', RETRY, body))))
    return answer.status_code, answer.text


def test_an_early_access_retry_is_checked_before_every_single_email(early):
    shop, sent, during = early  # noqa: F811

    def recovery(_to):
        with server.db() as con:
            open_recovery(con)
    assert ask(shop, ('POST', RETRY, {'targets': ['owner_email', 'customer_email']})).status_code == 428 and not sent
    during.append(recovery)                                                                      # starts while the first email goes out
    assert retry(shop, 'owner_email', 'customer_email')[0] == 409 and sent == ['owner@example.test']
    shop.run('DELETE FROM pay_challenges')
    during.clear()
    assert retry(shop, 'customer_email', 'customer_email')[0] == 200
    assert sent == ['owner@example.test', 'early@example.test']                                  # once, although named twice
    assert retry(shop, 'customer_email')[0] == 409 and len(sent) == 2                            # never a second time
    assert shop.rows(STATES) == [('pending', 'sent', 'sent')]


@pytest.mark.parametrize('rivals', ['six retries', 'retries and the automatic delivery'])
def test_many_at_the_same_moment_send_one_email(early, rivals):
    """Every rival is allowed to and starts together; the winner's email is still under way when the others arrive."""
    shop, sent, during = early  # noqa: F811
    shop.monkeypatch.setattr(pay, 'confirmed', confirmed_first(None, None, None, shop))
    during.append(lambda _to: time.sleep(1.5))
    start, registration = threading.Barrier(6), {'id': 1, 'email': 'early@example.test', 'program_version': '1.3.3', 'preferred_plan': 'free'}

    def rival(n):
        web = shop.client()
        web.cookies.update(shop.owner.cookies)
        start.wait(20)
        if n % 2 and rivals != 'six retries':
            server._deliver_early_access_part(registration, 'customer_email', lambda: server._send_text_email('early@example.test', '', '', ''))
            return 'automatic'
        return ask(shop, ('POST', RETRY, {'targets': ['customer_email']}), web, confirm=SIGNED).status_code
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(rival, range(6)))
    assert sent == ['early@example.test'], answers
    assert answers.count(200) <= 1 and set(answers) <= {200, 409, 503, 'automatic'}, answers
    assert shop.rows(STATES)[0][2] == 'sent'


def http_error(code):
    return server.HTTPError('https://mail.invalid', code, 'synthetic', {}, None)


@pytest.mark.parametrize('error,state', [
    (http_error(400), 'failed'), (http_error(429), 'failed'), (server.urllib.error.URLError(server.socket.gaierror()), 'failed'),
    (server.urllib.error.URLError(ConnectionRefusedError()), 'failed'), (server.smtplib.SMTPAuthenticationError(535, b''), 'failed'), (server.smtplib.SMTPResponseException(421, b''), 'unclear'),
    (http_error(500), 'unclear'), (http_error(408), 'unclear'), (TimeoutError(), 'unclear'), (ConnectionResetError(), 'unclear'),
    (server.urllib.error.URLError(TimeoutError()), 'unclear'), (server.smtplib.SMTPServerDisconnected(), 'unclear'), (ValueError('no message id'), 'unclear')])
def test_an_unclear_answer_is_not_sent_again_by_itself(early, error, state):
    shop, sent, during = early  # noqa: F811

    def broken(_to):
        raise error
    during.append(broken)
    assert retry(shop, 'customer_email')[0] == 200 and shop.rows(STATES)[0][2] == state
    during.clear()
    status, text = retry(shop, 'customer_email')
    if state == 'failed':                                                                        # it surely did not arrive: simply again
        assert status == 200 and len(sent) == 2
        return
    assert status == 409 and 'not known' in text and len(sent) == 1
    ordinary = shop.proof(ask(shop, ('POST', RETRY, {'targets': ['customer_email']})))           # the passkey must confirm the repeat itself
    assert ask(shop, ('POST', RETRY, {'targets': ['customer_email'], 'repeat_unclear': True}), confirm=ordinary).status_code == 403
    assert retry(shop, 'customer_email', repeat_unclear=True)[0] == 200 and len(sent) == 2
    assert retry(shop, 'customer_email', repeat_unclear=True)[0] == 409 and len(sent) == 2       # arrived now: never again


def smtp_server(answers):
    """A real SMTP conversation on this computer. `answers` replaces the reply to a command; None drops the connection. Returns (port, accepted messages)."""
    listener, accepted = server.socket.create_server(('127.0.0.1', 0)), []

    def talk():
        con, _ = listener.accept()
        with con, con.makefile('rb') as lines:
            say = lambda text: con.sendall(text.encode() + b'\r\n')  # noqa: E731
            say('220 synthetic')
            for line in lines:
                word = line.split()[0].upper().decode() if line.split() else ''
                reply = answers.get(word, {'EHLO': '250 synthetic', 'DATA': '354 go on', 'QUIT': '221 bye'}.get(word, '250 ok'))
                if reply is None:
                    return
                say(reply)
                if reply.startswith('354'):
                    for text in lines:
                        if text == b'.\r\n':
                            break
                    final = answers.get('MESSAGE', '250 accepted')
                    if final is None:
                        return
                    accepted.extend([1] if final[0] == '2' else [])
                    say(final)
                if word == 'QUIT':
                    return
    threading.Thread(target=talk, daemon=True).start()
    return listener.getsockname()[1], accepted


@pytest.mark.parametrize('answers,arrived,state', [
    ({}, 1, 'sent'),
    ({'QUIT': '421 synthetic trouble'}, 1, 'unclear'),                                            # Dot: accepted, then the goodbye fails
    ({'QUIT': None}, 1, 'sent'),                                                                 # smtplib itself ignores a line that is cut here
    ({'MESSAGE': None}, 0, 'unclear'), ({'MESSAGE': '451 try later'}, 0, 'unclear'), ({'MESSAGE': '554 refused'}, 0, 'failed'),
    ({'DATA': '554 refused'}, 0, 'failed'), ({'RCPT': '550 nobody here'}, 0, 'failed'), ({'MAIL': '550 not you'}, 0, 'failed')])
def test_what_a_mail_server_answers(early, answers, arrived, state):
    shop, _sent, _during = early  # noqa: F811
    port, accepted = smtp_server(answers)

    class Local(server.smtplib.SMTP):
        def __init__(self, *_, **__):
            super().__init__('127.0.0.1', port, timeout=5)
        starttls = login = lambda *_, **__: None
    shop.monkeypatch.setenv('AVARA_STORE_SMTP_USER', 'store@example.test')
    shop.monkeypatch.setenv('AVARA_STORE_SMTP_PASSWORD', 'synthetic')
    shop.monkeypatch.setattr(server.smtplib, 'SMTP', Local)
    registration = {'id': 1, 'email': 'early@example.test', 'program_version': '1.3.3', 'preferred_plan': 'free'}
    deliver = lambda: server._deliver_early_access_part(registration, 'customer_email', lambda: REAL_SEND('early@example.test', 'Synthetic', 'Synthetic', 'smtp'))  # noqa: E731
    deliver()
    assert (len(accepted), shop.rows(STATES)[0][2]) == (arrived, state)
    if state != 'failed':                                                                        # never again by itself: the server would no longer answer
        deliver()
        assert shop.rows(STATES)[0][2] == state
        assert retry(shop, 'customer_email')[0] == 409


def test_a_restart_in_the_middle_of_a_delivery(early):
    shop, sent, _during = early  # noqa: F811
    with server.db() as con:
        lost = server.claim_delivery(con, 1, 'customer_email')                                   # saved, then the server stopped
    assert retry(shop, 'customer_email', repeat_unclear=True)[0] == 409 and not sent             # it may still be running
    old = f'sending:{int(time.time()) - server.DELIVERY_SECONDS - 1}:0'
    shop.run('UPDATE early_access_registrations SET customer_email_status=?', (old,))
    assert retry(shop, 'customer_email')[0] == 409 and not sent                                  # interrupted: a person has to look first
    server._early_access_delivery({'id': 1, 'email': 'early@example.test', 'program_version': '1.3.3', 'preferred_plan': 'free'})
    assert sent == ['sheet', 'owner@example.test']                                               # the automatic delivery leaves it alone too
    assert retry(shop, 'customer_email', repeat_unclear=True)[0] == 200 and sent[-1] == 'early@example.test'
    with server.db() as con:                                                                     # the lost one wakes up: its result no longer counts
        assert not server._set_delivery(con, 1, 'customer_email', lost, 'failed')
    assert shop.rows(STATES) == [('sent', 'sent', 'sent')]


@pytest.fixture
def updates(customer):
    """Four customers and a new version. `sent` notes every email, `during` runs while one goes out."""
    customer.monkeypatch.setattr(server, 'UNIVERSAL_RELEASE', {'version': '9.9.9'})
    customer.monkeypatch.setattr(server, 'public_downloads_enabled', lambda: True)
    customer.monkeypatch.setattr(server, 'email_transport', lambda: 'synthetic')
    customer.monkeypatch.setattr(server, 'email_unconfirmed', lambda *_: False)
    customer.run("INSERT INTO email_log(at,to_email,kind,subject,status,ref) SELECT ?,email,'update_released','x','sent','version:9.9.9' FROM users", (1,))
    for n in range(4):
        customer.run('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?)', ('Synthetic', f'update{n}@example.test', b'x', b'x'))
    sent, during = [], []

    def send(to, *_):
        sent.append(to)
        for step in during:
            step(to)
    customer.monkeypatch.setattr(server, '_send_text_email', send)
    return customer, sent, during


def announce(**more):
    return server.send_update_announcements(**{'sleep': lambda _: None, 'approver': pay.Reviewer(REVIEWER), **more})


@pytest.mark.parametrize('what', COMPETING)
def test_a_batch_ends_when_its_approver_loses_the_right(updates, what):
    shop, sent, during = updates  # noqa: F811

    def lost(_to):
        with server.db() as con:
            COMPETING[what][0](con)
    during.append(lost)
    done = announce(approver=confirmed_first(None, None, None, shop)())
    assert (done['sent'], done['waiting'], len(sent)) == (1, 3, 1)


def test_the_confirmed_send_carries_its_approver_into_the_batch(updates):
    shop, sent, during = updates  # noqa: F811
    during.append(lambda _to: shop.run('DELETE FROM pay_passkeys'))
    send = ('POST', '/api/owner/update-emails/send', {'version': '9.9.9', 'preview': server._update_email_confirm(*server._update_email_now())})
    assert ask(shop, send, confirm=shop.proof(ask(shop, send))).status_code == 200
    assert server._update_send_lock.acquire(timeout=20)                                          # the batch has ended
    server._update_send_lock.release()
    assert len(sent) == 1


def test_an_account_gets_one_update_email_even_after_its_address_changed(updates):
    shop, sent, _during = updates  # noqa: F811
    assert announce()['sent'] == 4
    shop.run("UPDATE users SET email='moved@example.test' WHERE email='update0@example.test'")
    shop.run("DELETE FROM users WHERE email='update1@example.test'")
    shop.run('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?)', ('Synthetic', 'UPDATE1@example.test', b'x', b'x'))   # a new account, the same mailbox
    done = announce()
    assert (done['sent'], done['waiting'], len(sent)) == (0, 0, 4)


def test_update_emails_stop_for_a_recovery_and_for_another_version(updates):
    _shop, sent, during = updates

    def recovery(_to):
        with server.db() as con:
            open_recovery(con)
    during.append(recovery)
    assert announce(only_version='9.9.8')['sent'] == 0 and not sent
    done = announce(only_version='9.9.9')
    assert (done['sent'], done['waiting'], len(sent)) == (1, 3, 1)


@pytest.mark.parametrize('change', ["DELETE FROM users WHERE email='update3@example.test'", "UPDATE users SET email='other@example.test' WHERE email='update3@example.test'", 'unconfirmed'])
def test_an_update_email_goes_only_to_who_is_a_customer_right_now(updates, change):
    shop, sent, during = updates  # noqa: F811

    def meanwhile(to):
        if to == 'update0@example.test':
            if change == 'unconfirmed':
                shop.monkeypatch.setattr(server, 'email_unconfirmed', lambda con, user: con.execute('SELECT email FROM users WHERE id=?', (user,)).fetchone()[0] == 'update3@example.test')
            else:
                shop.run(change)
    during.append(meanwhile)
    done = announce()
    assert sent == [f'update{n}@example.test' for n in range(3)] and (done['sent'], done['unclear'], done['failed']) == (3, 0, 0)


@pytest.mark.parametrize('how', ['switch', 'master', 'release'])
def test_an_automatic_run_stops_when_it_is_switched_off(updates, how):
    shop, sent, during = updates  # noqa: F811
    state = {'on': True, 'since': 0, 'baseline': '0'}
    shop.monkeypatch.setattr(server, 'email_switches', lambda _con: {'update_released': state})

    def off(_to):
        if how == 'switch':
            state['on'] = False
        elif how == 'master':
            shop.monkeypatch.setenv('AVARA_UPDATE_EMAILS', 'off')
        else:
            shop.monkeypatch.setattr(server, 'UNIVERSAL_RELEASE', {'version': '9.9.10'})
    during.append(off)
    server.send_update_announcements(sleep=lambda _: None)
    assert len(sent) == 1


def test_an_email_by_computer_goes_to_the_address_the_owner_saw(customer):
    customer.monkeypatch.setattr(pay, 'confirmed', confirmed_first(None, None, None, customer))
    sent = []
    customer.monkeypatch.setattr(server, 'queue_customer_email', lambda _tasks, contact, *_, **__: sent.append(contact[2]))
    email = customer.rows('SELECT u.email FROM users u JOIN app_installations i ON i.user_id=u.id WHERE i.id=?', (INST,))[0][0]
    for seen, status in ((None, 409), ('somebody.else@example.test', 409), (email.upper(), 200)):
        body = {'installation_id': INST, 'email': seen, 'subject': 'Synthetic', 'message': 'Synthetic'}
        assert ask(customer, ('POST', '/api/owner/email', body), confirm=SIGNED).status_code == status
    assert sent == [email]


def test_two_update_runs_at_once_mail_everybody_once(updates):
    _shop, sent, during = updates
    during.append(lambda _to: time.sleep(.3))
    start = threading.Barrier(3)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: (start.wait(20), announce()), range(3)))
    assert sorted(sent) == [f'update{n}@example.test' for n in range(4)]
    assert announce()['sent'] == 0


@pytest.mark.parametrize('error,again', [(http_error(400), True), (TimeoutError(), False), (http_error(502), False), (SystemExit(), False)])
def test_an_update_email_that_may_have_arrived_is_not_repeated(updates, error, again):
    shop, sent, during = updates  # noqa: F811

    def broken(to):
        if to == 'update1@example.test':
            raise error
    during.append(broken)
    try:
        announce()
    except SystemExit:                                                                           # the server stopped in the middle
        pass
    during.clear()
    announce()
    assert sent.count('update1@example.test') == 1 + again
    assert {to: sent.count(to) for to in set(sent) - {'update1@example.test'}} == {f'update{n}@example.test': 1 for n in (0, 2, 3)}
    if not again:                                                                                # emptying the bin does not make it forget
        row = shop.rows("SELECT id FROM email_log WHERE to_email='update1@example.test'")[0][0]
        shop.owner.post('/api/owner/emails/bin', json={'ids': [row]})
        shop.monkeypatch.setattr(pay, 'confirmed', confirmed_first(None, None, None, shop))
        ask(shop, ('POST', '/api/owner/emails/bin/empty', {}), confirm=SIGNED)
        announce()
        assert sent.count('update1@example.test') == 1


def test_old_codes_are_hidden_when_the_email_list_is_read(customer):
    customer.run("INSERT INTO email_log(at,to_email,kind,subject,status,error,body) VALUES (?,'a@example.test','code','Your AVARA code is 123456','failed','AVR-ABCD-92QD','')", (int(time.time()),))
    row = customer.owner.get('/api/owner/emails').json()['emails'][0]
    assert (row['subject'], row['error']) == ('Your AVARA code is (hidden)', 'AVR-\u2022\u2022\u2022\u2022-92QD')


def test_no_owner_route_is_forgotten():
    missing = []
    for route in server.app.routes:
        path, methods = getattr(route, 'path', ''), getattr(route, 'methods', None) or set()
        if methods & {'POST', 'PUT', 'PATCH', 'DELETE'} and re.match(r'/api/(owner|admin)/', path) and path not in SIGN_IN_ENOUGH:
            if not re.search(r'(owner_change|start_decision|action_start|decide)\(', inspect.getsource(route.endpoint)):
                missing.append(path)
    assert missing == []
