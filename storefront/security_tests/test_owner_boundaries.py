"""Dot's second audit of 26 December 2026: no Owner page shows a one-time code, no approval or plan change slips past a recovery that starts
at the same moment, and a recovery is finished only after its warnings went out or with the hosting account holder's own code."""
import json
import logging
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from storefront import licensing, pay, server
from storefront.owner_recovery_codes import make
from storefront.security_tests.test_cash_state import everything, seen, with_plan
from storefront.security_tests.test_owner_recovery import CODES, KEYS, finish, later, post, sign_in_again, signs_in, trusted  # noqa: F401
from storefront.security_tests.test_pay import (APPROVAL, OWNER_KEY, REVIEWER, SECOND, SIGNED, Passkey, shop, token_of,  # noqa: F401
                                                waiting_orders)

DAY = 86400
OUTBOX = "SELECT status,error,body FROM pay_outbox WHERE kind='pay_setup_code' ORDER BY created,id"


def owner_answers(shop):  # noqa: F811
    """Everything a signed-in Owner can read: every Owner and admin GET route there is, and the searches."""
    paths = sorted({r.path for r in server.app.routes if re.match('/api/(owner|admin)', getattr(r, 'path', '')) and 'GET' in r.methods and '{' not in r.path})
    assert len(paths) > 30 and {'/api/owner/email-log', '/api/owner/emails', '/api/owner/email-switches', '/api/owner/audit'} <= set(paths)
    found, answered, pages = {}, set(), [*paths, '/api/owner/emails?bin=true', '/api/owner/email-log?days=90', '/api/owner/audit?limit=500']
    phone = shop.phone()
    for name, web in (('computer', shop.owner), ('phone', phone)):
        web._transport.raise_server_exceptions = False                                              # this test database lacks the partner tables
        for p in pages:
            answer = web.get(p)
            found[f'{name} {p}'] = answer.text
            answered |= {p} if answer.status_code == 200 else set()
    assert len(answered) >= len(pages) - 8, set(pages) - answered
    for path, body in (('customers/search', {'q': 'example'}), ('payments/search', {'q': 'example'}), ('early-access/search', {'q': 'example'}),
                       ('pay/customers', {'q': 'example'}), ('accounts/delete-preview', {'ids': [1]})):
        found[path] = shop.owner.post('/api/owner/' + path, headers=shop.owner_headers, json=body).text
    return found


# ------------------------------------------------------------------ one-time codes

def test_no_owner_page_shows_a_one_time_code(trusted, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    trusted.customer(1)
    order = trusted.choose_plan(1)                                                                  # the app; its emails go to the customer
    activation = re.search(r'AVR-\w{4}-\w{4}', order.text)[0]
    with server.db() as con:
        user = con.execute('SELECT id,name,email FROM users ORDER BY id LIMIT 1').fetchone()
    queued = server.BackgroundTasks()
    for kind in ('order_received', 'approved', 'rejected'):
        server.queue_customer_email(queued, tuple(user), kind, {'plan': 'Pro', 'code': activation, 'reason': 'Synthetic'})
    for task in queued.tasks:
        task.func(*task.args)
    code = trusted.setup_code()
    old = 'ab12cd34ef'
    for table, more, value in (('email_log', 'at', 'sent'), ('email_log', 'at', 'failed')):         # as version 3e6c614 stored them
        trusted.run(f'INSERT INTO {table}({more},user_id,to_email,kind,subject,status,error,ref,body) VALUES (?,NULL,?,?,?,?,NULL,?,?)',
                    (int(time.time()), REVIEWER, 'pay_admin', 'Your AVARA payment approval code', value, 'enroll:old', f'Setup code: {old}\nIt lasts 30 minutes.'))
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    assert any(activation in body for _to, _subject, body in trusted.sent) and any(code in body for _to, _s, body in trusted.sent)  # really delivered
    answers = owner_answers(trusted)
    for path, text in answers.items():
        for secret in (code, activation, old, *CODES, pay.recovery_hash(CODES[1])):
            assert secret not in text, path
    log = json.loads(answers['computer /api/owner/email-log'])['log']
    assert {'Your AVARA payment approval code'} <= {g['subject'] for g in log} and 'Setup code: (hidden)' in str(log)  # the record itself stays
    assert activation[-4:] in answers['computer /api/owner/email-log'] and '••••' in str(log)
    stored = str({k: v for k, v in everything(trusted).items() if k != 'email_log'})
    assert code not in stored and activation not in stored
    assert not any(s in caplog.text for s in (code, activation, *CODES))


def test_a_code_waits_encrypted_and_is_wiped_when_it_is_of_no_use(trusted):  # noqa: F811
    down = lambda *_: (_ for _ in ()).throw(OSError('synthetic'))  # noqa: E731
    works = server._send_text_email

    def ask():
        proof = trusted.proof(post(trusted, 'setup/code', email=REVIEWER))
        assert post(trusted, 'setup/code', email=REVIEWER, confirm=proof).status_code == 200
        trusted.run('DELETE FROM rate_limits')

    def last():
        return trusted.rows(OUTBOX)[-1]
    trusted.run("DELETE FROM pay_outbox WHERE kind='pay_setup_code'")
    ask()
    assert last() == ('sent', None, pay.CODE_WIPED)                                                 # delivered
    trusted.run("DELETE FROM pay_outbox WHERE kind='pay_setup_code'")
    trusted.monkeypatch.setattr(server, '_send_text_email', down)
    ask()
    status, error, body = last()
    code = re.search(r'Setup code: (\w+)', pay.unseal(body))[1]
    assert (status, error) == ('pending', 'OSError') and code not in body                           # waiting: unreadable without the server's secret
    ask()
    states = sorted((r[0], r[1]) for r in trusted.rows(OUTBOX))
    assert states == [('failed', 'Replaced by a newer code'), ('pending', 'OSError')]
    trusted.run("UPDATE pay_outbox SET attempts=7, next_attempt=0 WHERE kind='pay_setup_code' AND status='pending'")
    pay.send_outbox()
    assert {r[2] for r in trusted.rows(OUTBOX)} == {pay.CODE_WIPED}                                 # given up
    trusted.run("DELETE FROM pay_outbox WHERE kind='pay_setup_code'")
    ask()
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    assert last() == ('failed', 'Withdrawn', pay.CODE_WIPED)
    proof = trusted.proof(post(trusted, 'recovery/cancel'))
    assert post(trusted, 'recovery/cancel', confirm=proof).status_code == 200
    trusted.run("DELETE FROM pay_outbox WHERE kind='pay_setup_code'")
    ask()
    trusted.monkeypatch.setattr(server, '_send_text_email', works)
    before, _ = len(trusted.sent), later(trusted, pay.SETUP_SECONDS + 5)
    pay.send_outbox(100)
    assert last() == ('failed', 'Expired', pay.CODE_WIPED)
    assert not any('Setup code' in body for _to, _s, body in trusted.sent[before:])                 # an expired code is never sent


def test_old_email_records_lose_only_their_codes(trusted):  # noqa: F811
    texts = ['Setup code: ab12cd34ef\nIt lasts 30 minutes.', 'Your one-time code is AVR-7F3K-92QD.', 'Hi, nothing secret. AVR is short for AVARA.']
    for n, text in enumerate(texts):
        trusted.run("INSERT INTO email_log(at,user_id,to_email,kind,subject,status,error,ref,body) VALUES (?,NULL,'old@example.test','old',?,'sent',NULL,?,?)",
                    (1000 + n, 'New order AVR-7F3K-92QD', f'old:{n}', text))
        trusted.run("INSERT INTO pay_outbox(id,to_email,kind,subject,body,status,next_attempt,created) VALUES (?,'old@example.test','old','Old',?,'sent',0,1)", (f'old:{n}', text))
    count, read = trusted.rows('SELECT COUNT(*) FROM email_log'), "SELECT at,to_email,kind,subject,status,ref,body FROM email_log WHERE kind='old' ORDER BY at"
    assert server.hide_stored_codes() >= 5
    kept = trusted.rows(read)
    assert [r[6] for r in kept] == ['Setup code: (hidden)\nIt lasts 30 minutes.', 'Your one-time code is AVR-••••-92QD.', texts[2]]
    assert {r[3] for r in kept} == {'New order AVR-••••-92QD'} and [r[0] for r in kept] == [1000, 1001, 1002]
    assert [r[0] for r in trusted.rows("SELECT body FROM pay_outbox WHERE kind='old' ORDER BY id")] == [r[6] for r in kept]
    assert trusted.rows('SELECT COUNT(*) FROM email_log') == count and server.hide_stored_codes() == 0 and trusted.rows(read) == kept


def test_only_the_sender_reads_the_queue():
    from pathlib import Path
    code = '\n'.join(p.read_text(encoding='utf-8') for p in Path(server.__file__).parent.glob('*.py'))
    reads = re.findall(r'SELECT [^"\']*\bbody\b[^"\']*FROM pay_outbox', code)
    assert reads == ['SELECT id,user_id,to_email,kind,subject,body,attempts FROM pay_outbox'] and code.count('unseal(body)') == 1


# ------------------------------------------------------------------ approvals and changes against a recovery, a removal and a sign-out

def open_recovery(con):
    now, code = int(time.time()), pay.recovery_hash(CODES[3])
    con.execute("INSERT INTO pay_challenges(id,session_hash,action_hash,challenge,expires) VALUES ('recovery',?,'recovery',?,?)",
                (code, json.dumps({'email': REVIEWER, 'started': now}), now + 3 * DAY))


COMPETING = {'recovery': (open_recovery, 409), 'passkey removed': (lambda con: con.execute('DELETE FROM pay_passkeys'), 403),
             'person removed': (lambda con: con.execute("UPDATE pay_reviewers SET state='revoked'"), 403),
             'signed out': (lambda con: con.execute('DELETE FROM owner_sessions'), 401)}


def while_it_commits(change, request):
    """The competing step holds the lock and has not finished; the request arrives, must wait for it, and then sees its result."""
    with ThreadPoolExecutor(1) as pool:
        with server.db() as con:
            con.execute('BEGIN IMMEDIATE')
            change(con)
            answer = pool.submit(request)
            time.sleep(0.5)
            early = answer.result() if answer.done() else None
            assert not early or early.status_code == 503, f'it did not wait for the lock: {early.status_code} {early.text}'
        return answer.result(20)


@pytest.mark.parametrize('what', COMPETING)
@pytest.mark.parametrize('n', range(3), ids=['app order', 'website order', 'older app'])
def test_an_older_approval_waits_and_then_checks_again(trusted, n, what):  # noqa: F811
    orders, state = waiting_orders(trusted)
    (path, body), before, (change, status) = orders[n], state(), COMPETING[what]
    ask = lambda **more: trusted.owner.post(path, headers=trusted.owner_headers, json={**body, **more})  # noqa: E731
    proof = trusted.proof(ask())
    trusted.monkeypatch.setattr(pay, 'confirmed', confirmed_first(proof, body, path, trusted))
    answer = while_it_commits(change, lambda: ask(confirm=proof))
    assert answer.status_code == status and state() == before, answer.text


def confirmed_first(proof, body, path, shop):  # noqa: F811
    """The passkey is checked before the lock is taken; here it was, so only the step under the lock is left."""
    person = pay.Reviewer(REVIEWER)
    person.credential, person.session = Passkey.b64(shop.computer.id), shop.rows('SELECT token_hash FROM owner_sessions ORDER BY expires DESC,created DESC LIMIT 1')[0][0]
    return lambda *_: person


@pytest.mark.parametrize('what', COMPETING)
@pytest.mark.parametrize('n', range(6), ids=['approve', 'reject', 'cash', 'refund', 'dispute', 'cleanup'])
def test_a_payment_decision_waits_and_then_checks_again(trusted, n, what):  # noqa: F811
    _web, order_id = trusted.submitted()
    cash, _shown = seen(trusted, with_plan(trusted, n=2))
    if n in (3, 4):
        path = f'orders/{order_id}/approve'
        assert post(trusted, path, **APPROVAL, confirm=trusted.proof(post(trusted, path, **APPROVAL))).status_code == 200
    path, body = [(f'orders/{order_id}/approve', APPROVAL), (f'orders/{order_id}/reject', {'reason': 'Synthetic'}), ('cash', cash),
                  (f'orders/{order_id}/refund', {'amount_paise': 100, 'bank_reference': 'SYNTHETIC1', 'reason': 'Synthetic'}),
                  (f'orders/{order_id}/dispute', {'reason': 'Synthetic'}), ('cleanup?apply=true', {})][n]
    asked = post(trusted, path, **body)
    assert asked.status_code == 428, asked.text
    money = lambda: {k: v for k, v in everything(trusted).items() if k not in ('owner_sessions', 'pay_reviewers')}  # noqa: E731
    before, (change, status) = money(), COMPETING[what]
    trusted.monkeypatch.setattr(pay, 'confirmed', confirmed_first(None, body, path, trusted))
    answer = while_it_commits(change, lambda: post(trusted, path, **body, confirm=SIGNED))
    assert answer.status_code == status and money() == before, answer.text


def owner_changes(shop):  # noqa: F811
    """Every route that can give, move, change or take away paid access, an account or a commission."""
    orders, _state = waiting_orders(shop)
    with_plan(shop, n=2)
    ent = shop.rows('SELECT id FROM entitlements ORDER BY id DESC LIMIT 1')[0][0]
    app, web, active = orders[0][1]['order_id'], orders[1][0].split('/')[4], orders[2][0].split('/')[4]
    user = shop.rows('SELECT id FROM users ORDER BY id LIMIT 1')[0][0]
    return [('POST', f'/api/owner/entitlements/{ent}', {'action': 'extend', 'days': 400, 'reason': 'Synthetic'}),
            ('POST', f'/api/owner/entitlements/{ent}', {'action': 'resume', 'reason': 'Synthetic'}),
            ('POST', f'/api/admin/order/{active}/subscription', {'action': 'renew'}),
            ('POST', f'/api/admin/order/{web}/delete', {}), ('POST', f'/api/admin/order/{active}/restore', {}),
            ('POST', '/api/owner/accounts/link-plan', {'entitlement_id': ent}),
            ('POST', f'/api/owner/license-orders/{app}/reject', {'reason': 'Synthetic'}), ('POST', f'/api/owner/license-orders/{app}/hold', {'reason': 'Synthetic'}),
            ('POST', '/api/owner/accounts/delete', {'ids': [user], 'typed': 'DELETE'}), ('POST', '/api/owner/free-computers/release', {'user_id': user, 'reason': 'Synthetic'}),
            ('POST', '/api/owner/reward-lock/reset', {}), ('POST', '/api/owner/archives', {'source_type': 'app_order', 'record_id': str(app), 'reason': 'Synthetic'}),
            ('POST', '/api/owner/archives/none/restore', {}), ('POST', '/api/owner/ai/list', {'list': 'unlimited', 'email': 'customer1@example.test', 'add': True}),
            ('POST', '/api/owner/ai/computer', {'installation_id': 'ins_' + 'a' * 24, 'add': True}),
            ('PATCH', '/api/owner/asp/referrals/1', {'status': 'joined'}),
            ('PUT', '/api/owner/asp/settings', {'partner_id': 'lavith', 'join_target': 1, 'income_target_paise': 1, 'basic_commission_paise': 1, 'pro_commission_paise': 1})]


def test_no_owner_change_slips_in_beside_a_starting_recovery(trusted):  # noqa: F811
    changes, checked = owner_changes(trusted), 0
    trusted.run('DELETE FROM pay_challenges')
    before = everything(trusted)
    trusted.monkeypatch.setattr(pay, 'confirmed', confirmed_first(None, None, None, trusted))        # the passkey came first; the step under the lock is left
    for method, path, body in changes:
        answer = while_it_commits(open_recovery, lambda: trusted.owner.request(method, path, headers=trusted.owner_headers, json={**body, 'confirm': SIGNED}))
        assert everything(trusted) == before, path
        if answer.status_code == 503 and 'recovery' not in answer.text:                              # a table this small test database does not have
            continue
        assert answer.status_code == 409 and answer.json()['detail'] == pay.PAUSED, (path, answer.status_code, answer.text)
        checked += 1
        trusted.run('DELETE FROM pay_challenges')
    assert checked >= 13, checked


def test_every_other_owner_change_is_paused_during_a_recovery(trusted):  # noqa: F811
    """Read from the list of routes itself, so one that is added later is paused as well unless somebody decides otherwise."""
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    routes = {(m, r.path) for r in server.app.routes if re.match('/api/(owner|admin)', getattr(r, 'path', '')) for m in r.methods if m not in ('GET', 'HEAD')}
    allowed = {p for _m, p in routes if pay.DURING_RECOVERY.fullmatch(p)}
    assert allowed == {f'/api/owner/{p}' for p in (
        'login', 'logout', 'passkey/start', 'passkey/finish', 'pay/setup/code', 'pay/setup/start', 'pay/setup/finish', 'pay/recovery/start', 'pay/recovery/cancel',
        'pay/customers', 'pay/settings/check', 'early-access/search', 'payments/search', 'customers/search', 'accounts/delete-preview',
        'mobile/login', 'mobile/logout', 'mobile/customers/search')}
    assert len(routes) - len(allowed) > 30
    for method, path in sorted(routes):
        if path in allowed:
            continue
        request = type('Request', (), {'method': method, 'url': type('Url', (), {'path': re.sub(r'\{[^}]+\}', '1', path)}), 'headers': {},
                                       'cookies': {}, 'client': None})()
        with pytest.raises(server.HTTPException) as refused:
            pay.pause_owner_changes(request)
        assert (refused.value.status_code, refused.value.detail) == (409, pay.PAUSED), path
    bearer = {'Authorization': 'Bearer ' + OWNER_KEY}                                               # scripts with the key too
    assert trusted.client().post('/api/owner/reward-lock/reset', headers=bearer).json()['detail'] == pay.PAUSED
    assert trusted.client().post('/api/owner/reward-lock/reset').status_code == 401                  # a stranger learns nothing about it


# ------------------------------------------------------------------ the warnings, and what happens without them

def failing_mail(shop):  # noqa: F811
    works = server._send_text_email
    shop.monkeypatch.setattr(server, '_send_text_email', lambda *_: (_ for _ in ()).throw(OSError('synthetic')))
    return lambda: shop.monkeypatch.setattr(server, '_send_text_email', works)


def shown(shop):  # noqa: F811
    return shop.owner.get('/api/owner/pay/home').json()['recovery']


def test_the_day_of_waiting_starts_when_the_last_warning_is_sent(trusted):  # noqa: F811
    repaired = failing_mail(trusted)
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    assert (shown(trusted)['notices'], shown(trusted)['ready_at']) == ('waiting', None)
    later(trusted, 20 * 3600)
    sign_in_again(trusted)
    repaired()
    trusted.run('UPDATE pay_outbox SET next_attempt=next_attempt+? WHERE to_email=?', (9 * DAY, SECOND))
    pay.send_outbox(100)
    assert shown(trusted)['notices'] == 'waiting' and SECOND in str(trusted.rows("SELECT to_email FROM pay_outbox WHERE status='pending'"))  # one of two people
    trusted.run("UPDATE pay_outbox SET next_attempt=0 WHERE status='pending'")
    pay.send_outbox(100)
    assert shown(trusted)['notices'] == 'sent' and abs(shown(trusted)['ready_at'] - time.time() - pay.RECOVERY_WAIT) < 60
    later(trusted, 6 * 3600)                                                                        # 26 hours after the start: still too early
    sign_in_again(trusted)
    assert post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[0]).status_code == 409
    later(trusted, 19 * 3600)
    sign_in_again(trusted)
    assert post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[0]).status_code == 200


def test_without_the_warnings_only_the_supervisors_code_finishes_a_recovery(trusted):  # noqa: F811
    failing_mail(trusted)
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    trusted.run("UPDATE pay_outbox SET attempts=7, next_attempt=0 WHERE id LIKE ?", ('recovery-started:%',))
    pay.send_outbox(100)
    home = trusted.owner.get('/api/owner/pay/home').json()
    number, code, other = home['recovery']['request'], make(1)[0][0], make(1)[0][0]
    assert home['recovery']['notices'] == 'failed' and home['failed_emails'] >= 2 and re.fullmatch('[0-9a-f]{12}', number)
    assert not any(c in str(home) for c in (*CODES, pay.recovery_hash(CODES[0])))
    trusted.monkeypatch.setenv('AVARA_OWNER_RECOVERY_SUPERVISOR', pay.supervisor_hash(number, code))
    early = post(trusted, 'setup/start', email=REVIEWER, code=code)
    assert early.status_code == 409 and 'finished from' in early.json()['detail']                   # the same day of waiting
    later(trusted, pay.RECOVERY_WAIT + 60)
    sign_in_again(trusted)
    refused = post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[0])
    assert refused.status_code == 409 and 'supervise' in refused.json()['detail']                    # an emailed code cannot do it
    for wrong in (other, CODES[0], CODES[1], pay.supervisor_hash(number, code)):
        assert post(trusted, 'setup/start', email=REVIEWER, code=wrong).status_code == 403
    assert post(trusted, 'setup/start', email=SECOND, code=code).status_code == 403
    trusted.monkeypatch.setenv('AVARA_OWNER_RECOVERY_SUPERVISOR', pay.supervisor_hash('0' * 12, code))
    assert post(trusted, 'setup/start', email=REVIEWER, code=code).status_code == 403                # agreed to another recovery
    trusted.monkeypatch.setenv('AVARA_OWNER_RECOVERY_SUPERVISOR', pay.supervisor_hash(number, code))
    assert len(trusted.rows(KEYS)) == 1
    done, new = finish(trusted, code)
    assert done.status_code == 200, done.text
    assert trusted.rows(KEYS) == [(Passkey.b64(new.id),)] and not shown(trusted)
    trusted.run('DELETE FROM rate_limits')
    assert finish(trusted, code)[0].status_code == 403 and signs_in(trusted, new) == 200             # once
    assert '"supervised"' in str(trusted.rows("SELECT detail FROM audit_log WHERE action='pay_reviewer_enrolled'"))
    assert not any(code in text for text in owner_answers(trusted).values())


def test_a_supervisor_makes_a_code_for_one_request():
    run = lambda *a: subprocess.run([sys.executable, '-m', 'storefront.owner_recovery_codes', *a], capture_output=True, text=True)  # noqa: E731
    made = run('supervise', '0123456789ab').stdout.splitlines()
    assert pay.supervisor_hash('0123456789AB', made[2].strip()) == made[-1] != pay.supervisor_hash('0123456789ac', made[2].strip())
    assert run('supervise', 'short').returncode and run('something').returncode


# ------------------------------------------------------------------ a device that still works always gets through; somebody always can

def test_a_surviving_device_cancels_even_when_every_limit_is_used_up(trusted):  # noqa: F811
    path, (_web, order_id) = 'recovery/cancel', trusted.submitted()
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    failed = "SELECT COUNT(*) FROM audit_log WHERE action='owner_passkey_login_failed'"
    stranger, junk = trusted.client(), {'role': 'full', 'challenge_id': 'x', 'credential': {'id': 'x'}}
    for _ in range(14):
        assert stranger.post('/api/owner/passkey/finish', json=junk).status_code == 403
    assert trusted.rows(failed) == [(10,)]                                                          # the permanent log does not grow without end
    trusted.run('UPDATE rate_limits SET hits=100000')
    for _ in range(35):
        assert post(trusted, path, confirm={'challenge_id': 'x', 'credential': {'id': 'x'}}).status_code == 403
    web = trusted.client()                                                                          # a new sign-in, as after "every other device was signed out"
    asked = web.post('/api/owner/passkey/start', json={'role': 'full'}).json()
    answer = web.post('/api/owner/passkey/finish', json={'role': 'full', 'challenge_id': asked['challenge_id'], 'credential': trusted.computer.get(asked['publicKey'])})
    assert answer.status_code == 200, answer.text
    headers = {'X-CSRF-Token': answer.json()['csrf']}
    trusted.run('UPDATE rate_limits SET hits=100000')
    proof = trusted.proof(post(trusted, path, web, headers))
    assert post(trusted, path, web, headers, confirm=proof).status_code == 200 and not trusted.rows("SELECT 1 FROM pay_challenges WHERE id='recovery'")
    trusted.run('UPDATE rate_limits SET hits=100000')
    assert post(trusted, f'orders/{order_id}/approve', web, headers, **APPROVAL).status_code == 429   # everything else is limited as before
    assert stranger.post('/api/owner/passkey/finish', json=junk).status_code == 429


def test_the_last_person_who_can_approve_cannot_be_removed(trusted):  # noqa: F811
    second = trusted.add_passkey(SECOND)
    trusted.run('DELETE FROM rate_limits')
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', REVIEWER)                                     # the second person left the allow list, their passkey stays
    asked = post(trusted, 'reviewers/revoke', email=REVIEWER)
    answer = post(trusted, 'reviewers/revoke', email=REVIEWER, confirm=trusted.proof(asked, trusted.computer))
    assert answer.status_code == 409 and 'Nobody else' in answer.json()['detail']
    asked = post(trusted, 'reviewers/revoke', email=SECOND)
    assert post(trusted, 'reviewers/revoke', email=SECOND, confirm=trusted.proof(asked, trusted.computer)).status_code == 200
    assert trusted.rows(KEYS) == [(Passkey.b64(trusted.computer.id),)] and signs_in(trusted, second) == 403


def test_a_changed_allow_list_does_not_lock_everybody_out(trusted):  # noqa: F811
    """The only passkey belongs to somebody no longer on the list: nobody can approve, add a device or cancel. The written code still helps."""
    _web, order_id = trusted.submitted()
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', SECOND)
    asked = post(trusted, 'setup/code', email=SECOND)
    assert asked.status_code == 428 and 'publicKey' not in asked.json()['confirm']                  # the Owner key and the mailbox alone still do not
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 403
    trusted.run('DELETE FROM rate_limits')
    assert post(trusted, 'recovery/start', email=SECOND, recovery_code=CODES[1]).status_code == 200
    later(trusted, pay.RECOVERY_WAIT + 60)
    sign_in_again(trusted)
    assert post(trusted, 'setup/code', email=SECOND, recovery_code=CODES[1]).status_code == 200
    done, new = finish(trusted, trusted.emailed_code(SECOND), SECOND)
    assert done.status_code == 200, done.text
    assert sorted(r[0] for r in trusted.rows(KEYS)) == sorted(Passkey.b64(k.id) for k in (new, trusted.computer))  # the earlier passkey is kept
    path = f'orders/{order_id}/approve'
    assert post(trusted, path, **APPROVAL, confirm=trusted.proof(post(trusted, path, **APPROVAL), new)).status_code == 200
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', f'{REVIEWER},{SECOND}')
    assert signs_in(trusted, trusted.computer) == 200                                               # and works again once its owner is back on the list
