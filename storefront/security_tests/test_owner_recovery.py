"""Dot's audit of 26 December 2026: the Owner key and the mailbox together must never replace a trusted passkey, and what allowed
a setup code must still stand, checked under the lock, at the moment the new passkey is saved."""
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from storefront import pay, server
from storefront.owner_recovery_codes import make
from storefront.security_tests.test_cash_state import seen, with_plan
from storefront.security_tests.test_pay import APPROVAL, OWNER_KEY, PASSWORD, REVIEWER, SECOND, SIGNED, Passkey, shop, waiting_orders  # noqa: F401

PAY = '/api/owner/pay/'
CODES, HASHES = make(4)
KEYS = 'SELECT credential_id FROM pay_passkeys ORDER BY credential_id'


def post(shop, path, web=None, headers=None, **body):  # noqa: F811
    return (web or shop.owner).post(PAY + path, headers=headers or (shop.owner_headers if web is None else None), json=body)


def same_browser(shop):  # noqa: F811
    web = shop.client()
    web.cookies.update(shop.owner.cookies)
    web.headers.update(shop.owner_headers)
    return web


def sign_in_again(shop):  # noqa: F811
    shop.owner = shop.client()
    shop.owner_headers = {'X-CSRF-Token': shop.owner.post('/api/owner/login', json={'key': OWNER_KEY}).json()['csrf']}


def finish(shop, code, email=REVIEWER, web=None, key=None):  # noqa: F811
    """Both setup steps on one device; returns the answer and the new passkey."""
    key, start = key or Passkey(), post(shop, 'setup/start', web, email=email, code=code)
    if start.status_code != 200:
        return start, key
    start = start.json()
    return post(shop, 'setup/finish', web, email=email, code=code, challenge_id=start['challenge_id'],
                credential=key.create(start['publicKey'])), key


def signs_in(shop, key):  # noqa: F811
    web = shop.client()
    asked = web.post('/api/owner/passkey/start', json={'role': 'full'}).json()
    return web.post('/api/owner/passkey/finish', json={'role': 'full', 'challenge_id': asked['challenge_id'],
                                                       'credential': key.get(asked['publicKey'])}).status_code


def later(shop, seconds):  # noqa: F811
    real = time.time
    shop.monkeypatch.setattr(time, 'time', lambda: real() + seconds)


@pytest.fixture
def trusted(shop):  # noqa: F811
    """One person with a passkey on the computer, and recovery codes on paper."""
    shop.monkeypatch.setenv('AVARA_OWNER_RECOVERY_HASHES', HASHES)
    shop.computer = shop.add_passkey(device='Windows PC, Edge')
    shop.run('DELETE FROM rate_limits')
    return shop


# ------------------------------------------------------------------ the Owner key and the mailbox are not enough

def test_the_owner_key_and_the_mailbox_cannot_replace_a_passkey(trusted):
    before, mails, phone = trusted.rows(KEYS), trusted.rows('SELECT COUNT(*) FROM pay_outbox'), trusted.phone()
    bearer = {'Authorization': 'Bearer ' + OWNER_KEY}
    assert post(trusted, 'reviewers/revoke', email=REVIEWER, owner_key=OWNER_KEY).status_code == 428
    for web, headers in ((None, None), (phone, None)):
        for email in (REVIEWER, SECOND, 'intruder@example.test'):                                  # the same answer for everybody
            assert post(trusted, 'setup/code', web, headers, email=email, owner_key=OWNER_KEY).status_code == 428
    assert post(trusted, 'setup/code', email=REVIEWER, confirm=SIGNED).status_code == 403           # no approval password either
    for path in ('setup/code', 'setup/start', 'setup/finish', 'devices/revoke', 'reviewers/revoke', 'recovery/start', 'recovery/cancel'):
        answer = post(trusted, path, trusted.client(), bearer, email=REVIEWER, code='abcdef1234', device='0' * 16, recovery_code=CODES[0])
        assert answer.status_code == 403 and 'Sign in' in answer.json()['detail'], path
    assert trusted.rows(KEYS) == before and trusted.rows('SELECT COUNT(*) FROM pay_outbox') == mails
    assert signs_in(trusted, trusted.computer) == 200


def test_a_trusted_device_lets_in_a_phone_and_both_keep_working(trusted):
    phone, asked = trusted.phone(), post(trusted, 'setup/code', email=REVIEWER)
    proof = trusted.proof(asked)
    assert post(trusted, 'setup/code', email=SECOND, confirm=proof).status_code == 403              # confirmed for another address
    proof = trusted.proof(post(trusted, 'setup/code', email=REVIEWER))
    assert post(trusted, 'setup/code', email=REVIEWER, confirm=proof).status_code == 200
    code = trusted.emailed_code()
    assert post(trusted, 'setup/code', email=REVIEWER, confirm=proof).status_code == 403            # one confirmation, one code
    assert post(trusted, 'setup/start', phone, email=SECOND, code=code).status_code == 403          # for this reviewer only
    done, iphone = finish(trusted, code, web=phone)
    assert done.status_code == 200, done.text
    assert finish(trusted, code, web=phone)[0].status_code == 403                                  # and used up
    assert (signs_in(trusted, trusted.computer), signs_in(trusted, iphone)) == (200, 200)
    for key, web, n in ((iphone, phone, 1), (trusted.computer, None, 2)):
        _web, order_id = trusted.submitted(n, utr=f'{n}' * 12)
        body, path = {**APPROVAL, 'utr': f'{n}' * 12}, f'orders/{order_id}/approve'
        assert post(trusted, path, web, **body, confirm=trusted.proof(post(trusted, path, web, **body), key)).status_code == 200


# ------------------------------------------------------------------ what allowed a code must still stand

def test_a_code_dies_with_whatever_allowed_it(trusted):
    second = trusted.add_passkey(SECOND)

    def dead(code, email=REVIEWER):
        count = trusted.rows(KEYS)
        answer = finish(trusted, code, email)[0]
        assert answer.status_code == 403 and trusted.rows(KEYS) == count, answer.text
        trusted.run('DELETE FROM rate_limits')

    trusted.trusted = second                                                                       # confirmed by the second person,
    code = trusted.setup_code()
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', REVIEWER)                                    # who is then taken off the list
    dead(code)
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', f'{REVIEWER},{SECOND}')
    code = trusted.setup_code()
    trusted.run("UPDATE pay_reviewers SET state='revoked' WHERE email=?", (SECOND,))
    dead(code)
    trusted.run("UPDATE pay_reviewers SET state='active' WHERE email=?", (SECOND,))
    code = trusted.setup_code()
    trusted.run('DELETE FROM pay_passkeys WHERE credential_id=?', (Passkey.b64(second.id),))        # the approving passkey itself is gone
    dead(code)
    trusted.trusted = trusted.computer
    code = trusted.setup_code()
    trusted.run('UPDATE pay_reviewers SET code_expires=1')
    dead(code)
    code = trusted.setup_code()
    trusted.run('UPDATE pay_reviewers SET code_expires=code_expires+3600')                          # a longer life breaks the seal
    dead(code)
    trusted.setup_code(SECOND)
    first = trusted.emailed_code(SECOND)
    assert finish(trusted, trusted.setup_code())[0].status_code == 200                             # another device came in between
    dead(first, SECOND)


def test_removing_a_device_ends_its_codes_questions_and_sign_ins(trusted):
    phone_key, elsewhere, phone = trusted.add_passkey(device='iPhone, Safari'), trusted.client(), trusted.phone()
    elsewhere.post('/api/owner/login', json={'key': OWNER_KEY})
    _web, order_id = trusted.submitted()
    asked = post(trusted, f'orders/{order_id}/approve', phone, **APPROVAL)
    code = trusted.setup_code(SECOND)                                                              # let in by the phone, which is lost next
    body = {'device': pay.device_id(Passkey.b64(phone_key.id))}
    assert post(trusted, 'devices/revoke', **body, confirm=trusted.proof(post(trusted, 'devices/revoke', **body), trusted.computer)).status_code == 200
    assert finish(trusted, code, SECOND)[0].status_code == 403
    assert trusted.rows('SELECT COUNT(*) FROM pay_challenges') == [(0,)]
    assert elsewhere.get('/api/owner/session').status_code == phone.get('/api/owner/mobile/session').status_code == 401
    late = post(trusted, f'orders/{order_id}/approve', **APPROVAL, confirm=trusted.proof(asked, trusted.computer))
    assert late.status_code == 403 and trusted.plan() == []


def test_a_passkey_removed_after_it_confirmed_changes_nothing(trusted):
    """The removal lands between the passkey check and the locked transaction."""
    _web, order_id = trusted.submitted()
    path, real = f'orders/{order_id}/approve', pay._passkey_owner

    def then_removed(*args):
        person = real(*args)
        trusted.run('DELETE FROM pay_passkeys')
        return person
    proof = trusted.proof(post(trusted, path, **APPROVAL))
    trusted.monkeypatch.setattr(pay, '_passkey_owner', then_removed)
    answer = post(trusted, path, **APPROVAL, confirm=proof)
    assert answer.status_code == 403 and 'removed' in answer.json()['detail'] and trusted.plan() == []


# ------------------------------------------------------------------ at the same moment

def test_two_first_enrolments_at_once_leave_one_trusted_person(shop):  # noqa: F811
    shop.monkeypatch.setenv('AVARA_STORE_PUBLIC_URL', 'https://testserver')
    ready = []
    for email in (REVIEWER, SECOND):                                                               # both codes and both questions are open
        code, key, web = shop.setup_code(email), Passkey(), same_browser(shop)
        start = post(shop, 'setup/start', web, email=email, code=code).json()
        ready.append((web, {'email': email, 'code': code, 'challenge_id': start['challenge_id'], 'credential': key.create(start['publicKey'])}))
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda x: post(shop, 'setup/finish', x[0], **x[1]).status_code, ready))
    assert codes == [200, 403] and len(shop.rows(KEYS)) == 1
    web, email = same_browser(shop), SECOND
    assert post(shop, 'setup/code', web, email=email).status_code == 428                           # and the door is shut


def test_one_confirmation_and_one_code_give_one_device(trusted):
    proof = trusted.proof(post(trusted, 'setup/code', email=REVIEWER))
    webs = [same_browser(trusted) for _ in range(5)]
    with ThreadPoolExecutor(5) as pool:
        codes = sorted(pool.map(lambda w: post(trusted, 'setup/code', w, email=REVIEWER, confirm=proof).status_code, webs))
    assert codes == [200] + [403] * 4
    code, ready = trusted.emailed_code(), []
    for web in webs:
        start = post(trusted, 'setup/start', web, email=REVIEWER, code=code).json()
        ready.append((web, {'email': REVIEWER, 'code': code, 'challenge_id': start['challenge_id'], 'credential': Passkey().create(start['publicKey'])}))
    with ThreadPoolExecutor(5) as pool:
        codes = sorted(pool.map(lambda x: post(trusted, 'setup/finish', x[0], **x[1]).status_code, ready))
    assert codes == [200] + [403] * 4 and len(trusted.rows(KEYS)) == 2


@pytest.mark.parametrize('_round', range(3))
def test_a_device_removed_while_its_guest_is_saved(trusted, _round):
    """Either the guest came first, or the removal did and the guest is refused. Never a guest of a removed device."""
    phone_key = trusted.add_passkey(device='iPhone, Safari')
    code, guest, web = trusted.setup_code(), Passkey(), same_browser(trusted)
    start = post(trusted, 'setup/start', web, email=REVIEWER, code=code).json()
    save = {'email': REVIEWER, 'code': code, 'challenge_id': start['challenge_id'], 'credential': guest.create(start['publicKey'])}
    body = {'device': pay.device_id(Passkey.b64(phone_key.id))}
    proof = trusted.proof(post(trusted, 'devices/revoke', **body), trusted.computer)
    with ThreadPoolExecutor(2) as pool:
        saved, removed = pool.submit(post, trusted, 'setup/finish', web, **save), pool.submit(post, trusted, 'devices/revoke', **body, confirm=proof)
    assert removed.result().status_code == 200 and saved.result().status_code in (200, 400, 403)  # 400: the removal had already ended the question
    order = [r[0] for r in trusted.rows("SELECT action FROM audit_log WHERE action IN ('pay_device_removed','pay_reviewer_enrolled') ORDER BY id")][-2:]
    kept = {r[0] for r in trusted.rows(KEYS)}
    assert Passkey.b64(phone_key.id) not in kept
    if saved.result().status_code == 200:
        assert order == ['pay_reviewer_enrolled', 'pay_device_removed'] and Passkey.b64(guest.id) in kept
    else:
        assert order[-1] == 'pay_device_removed' and Passkey.b64(guest.id) not in kept


# ------------------------------------------------------------------ every device lost

def test_recovery_needs_a_written_code_and_a_wrong_one_is_reported(trusted):
    for body in ({'email': REVIEWER, 'recovery_code': make(1)[0][0]}, {'email': SECOND, 'recovery_code': CODES[0]},
                 {'email': 'intruder@example.test', 'recovery_code': CODES[0]}):
        assert post(trusted, 'recovery/start', **body).status_code == 403
    assert post(trusted, 'recovery/start', trusted.phone(), email=REVIEWER, recovery_code=CODES[0]).status_code == 403  # not from the phone key
    assert post(trusted, 'recovery/start', trusted.client(), email=REVIEWER, recovery_code=CODES[0]).status_code == 401
    assert len(trusted.rows("SELECT 1 FROM pay_outbox WHERE subject='AVARA Pay: a wrong recovery code was entered'")) == 2  # both people, once a day
    assert len(trusted.rows("SELECT 1 FROM audit_log WHERE action='pay_recovery_refused'")) == 3
    assert [post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0][:-1] + 'A').status_code for _ in range(3)][-1] == 429
    trusted.run('DELETE FROM rate_limits')
    trusted.monkeypatch.delenv('AVARA_OWNER_RECOVERY_HASHES')
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 403   # switched off: no way in at all
    assert pay.recovery_hash('') not in pay.recovery_hashes() and trusted.rows("SELECT 1 FROM pay_challenges WHERE id='recovery'") == []


def test_an_open_recovery_stops_approvals_until_a_surviving_device_cancels_it(trusted):
    _web, order_id = trusted.submitted()
    cash, _shown = seen(trusted, with_plan(trusted, n=2))
    elsewhere, phone = trusted.client(), trusted.phone()
    elsewhere.post('/api/owner/login', json={'key': OWNER_KEY})
    pending = trusted.setup_code()
    asked = post(trusted, f'orders/{order_id}/approve', **APPROVAL)
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0].lower()).status_code == 200
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[1]).status_code == 409      # one at a time
    assert elsewhere.get('/api/owner/session').status_code == phone.get('/api/owner/mobile/session').status_code == 401
    assert finish(trusted, pending)[0].status_code == 403
    assert post(trusted, f'orders/{order_id}/approve', **APPROVAL, confirm=trusted.proof(asked)).status_code in (403, 409)
    device = {'device': pay.device_id(Passkey.b64(trusted.computer.id))}
    for path, body in ((f'orders/{order_id}/approve', APPROVAL), (f'orders/{order_id}/reject', {'reason': 'Synthetic'}), ('cash', cash),
                       ('setup/code', {'email': REVIEWER}), ('devices/revoke', device), ('reviewers/revoke', {'email': REVIEWER})):
        answer = post(trusted, path, **body)
        assert answer.status_code == 409 and ('paused' in answer.json()['detail'] or path == 'devices/revoke'), (path, answer.text)  # the last device stays anyway
    assert trusted.plan() == [] and len(trusted.plan(2)) == 1
    early = post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[0])
    assert early.status_code == 409 and 'finished from' in early.json()['detail']
    assert trusted.owner.get(PAY + 'home').json()['recovery']['email'] == REVIEWER
    trusted.run('DELETE FROM rate_limits')
    assert post(trusted, 'recovery/cancel').status_code == 428                                     # not with the Owner key alone
    assert signs_in(trusted, trusted.computer) == 200                                              # the surviving device still gets in
    assert post(trusted, 'recovery/cancel', confirm=trusted.proof(post(trusted, 'recovery/cancel'))).status_code == 200
    assert post(trusted, f'orders/{order_id}/approve', **APPROVAL, confirm=trusted.proof(post(trusted, f'orders/{order_id}/approve', **APPROVAL))).status_code == 200
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 403      # that code is used up
    kept = str(trusted.rows('SELECT * FROM audit_log')) + str(trusted.rows('SELECT * FROM pay_outbox'))
    assert not any(c in kept for c in CODES) and kept.count('device recovery') >= 4


def test_an_open_recovery_also_stops_the_older_approval_screens(trusted):
    orders, state = waiting_orders(trusted)
    before, proofs = state(), []
    ask = lambda path, body, **more: trusted.owner.post(path, headers=trusted.owner_headers, json={**body, **more})  # noqa: E731
    for path, body in orders:
        asked = ask(path, body)
        assert asked.status_code == 428, (path, asked.text)
        proofs.append(trusted.proof(asked))                                                        # confirmed, but not sent yet
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    for (path, body), ready in zip(orders, proofs):
        assert ask(path, body, confirm=ready).status_code in (403, 409), path
        assert ask(path, body, confirm=SIGNED).status_code in (403, 409), path
        fresh = ask(path, body)
        if fresh.status_code == 428:                                                               # a fresh yes does not help either
            fresh = ask(path, body, confirm=trusted.proof(fresh))
        assert fresh.status_code == 409 and 'paused' in fresh.json()['detail'], (path, fresh.text)
        trusted.run('DELETE FROM rate_limits')
    assert state() == before


def test_recovery_replaces_the_lost_devices_after_the_wait(trusted):
    _web, order_id = trusted.submitted()
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[1]).status_code == 200
    later(trusted, pay.RECOVERY_WAIT + 60)
    sign_in_again(trusted)
    assert post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[2]).status_code == 403          # the same written code again
    assert post(trusted, 'setup/code', email=SECOND, recovery_code=CODES[1]).status_code == 403
    assert post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[1]).status_code == 200
    code = trusted.emailed_code()
    assert post(trusted, 'setup/finish', email=REVIEWER, code=code, password=PASSWORD).status_code == 400
    assert signs_in(trusted, trusted.computer) == 200 and post(trusted, f'orders/{order_id}/approve', **APPROVAL).status_code == 409
    elsewhere = same_browser(trusted)
    elsewhere.cookies.clear()
    elsewhere.post('/api/owner/login', json={'key': OWNER_KEY})
    done, new = finish(trusted, code)
    assert done.status_code == 200, done.text
    assert trusted.rows(KEYS) == [(Passkey.b64(new.id),)] and elsewhere.get('/api/owner/session').status_code == 401
    assert (signs_in(trusted, trusted.computer), signs_in(trusted, new)) == (403, 200)
    path = f'orders/{order_id}/approve'
    assert post(trusted, path, **APPROVAL, confirm=trusted.proof(post(trusted, path, **APPROVAL), new)).status_code == 200
    trusted.run('DELETE FROM rate_limits')
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[1]).status_code == 403


def test_a_forgotten_recovery_lapses_and_the_old_device_carries_on(trusted):
    _web, order_id = trusted.submitted()
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[3]).status_code == 200
    later(trusted, pay.RECOVERY_WAIT + pay.RECOVERY_OPEN - 600)
    sign_in_again(trusted)
    assert post(trusted, 'setup/code', email=REVIEWER, recovery_code=CODES[3]).status_code == 200
    code = trusted.emailed_code()
    later(trusted, 900)                                                                            # the code still lives, the recovery does not
    assert finish(trusted, code)[0].status_code == 403 and len(trusted.rows(KEYS)) == 1
    trusted.run('UPDATE pay_checkouts SET expires_at=expires_at+999999')
    assert post(trusted, f'orders/{order_id}/approve', **APPROVAL).status_code == 428


def test_recovery_races(trusted):
    webs = [same_browser(trusted) for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:                                                            # two codes at once: one recovery
        codes = sorted(pool.map(lambda x: post(trusted, 'recovery/start', x[0], email=REVIEWER, recovery_code=x[1]).status_code, zip(webs, CODES)))
    assert codes == [200, 409]
    used = json.loads(trusted.rows("SELECT detail FROM audit_log WHERE action='pay_recovery_started'")[0][0])
    assert used == {'for': REVIEWER} and len(trusted.rows("SELECT 1 FROM audit_log WHERE action='pay_recovery_started'")) == 1
    hashed = trusted.rows("SELECT session_hash FROM pay_challenges WHERE id='recovery'")[0][0]
    written = next(c for c in CODES if pay.recovery_hash(c) == hashed)
    later(trusted, pay.RECOVERY_WAIT + 60)
    sign_in_again(trusted)
    assert post(trusted, 'setup/code', email=REVIEWER, recovery_code=written).status_code == 200
    code, new, web = trusted.emailed_code(), Passkey(), same_browser(trusted)
    start = post(trusted, 'setup/start', web, email=REVIEWER, code=code).json()
    save = {'email': REVIEWER, 'code': code, 'challenge_id': start['challenge_id'], 'credential': new.create(start['publicKey'])}
    proof = trusted.proof(post(trusted, 'recovery/cancel'))
    with ThreadPoolExecutor(2) as pool:                                                            # finished and cancelled at once: one of them
        saved, cancelled = pool.submit(post, trusted, 'setup/finish', web, **save), pool.submit(post, trusted, 'recovery/cancel', confirm=proof)
    saved, cancelled = saved.result().status_code, cancelled.result().status_code
    assert (saved == 200) != (cancelled == 200), (saved, cancelled)
    assert trusted.rows(KEYS) == [(Passkey.b64((new if saved == 200 else trusted.computer).id),)]


def test_written_codes_are_long_random_and_only_hashes_are_configured():
    codes, value = make(8)
    assert len(set(codes)) == 8 and all(len(c.replace('-', '')) == 26 for c in codes)
    assert value.split(',') == [pay.recovery_hash(c) for c in codes] and not any(c[:5] in value for c in codes)
    assert pay.recovery_hash(codes[0].lower().replace('-', ' ')) == value.split(',')[0]
    assert hashlib.sha256(codes[0].encode()).hexdigest() not in value


# ------------------------------------------------------------------ corrections after the third audit

def supervise(shop, written):  # noqa: F811
    """The hosting account's holder agrees to the open recovery, a day after it started."""
    with server.db() as con:
        number = pay.recovery(con)['request']
    shop.monkeypatch.setenv('AVARA_OWNER_RECOVERY_SUPERVISOR', pay.supervisor_hash(number, written))
    later(shop, pay.RECOVERY_WAIT + 60)
    sign_in_again(shop)


def test_supervised_recovery_ends_for_somebody_taken_off_the_allow_list(trusted):
    assert post(trusted, 'recovery/start', email=REVIEWER, recovery_code=CODES[0]).status_code == 200
    supervise(trusted, CODES[0])
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', SECOND)
    assert finish(trusted, CODES[0])[0].status_code == 403
    assert trusted.rows(KEYS) == [(Passkey.b64(trusted.computer.id),)]                                # nothing was removed


def test_supervised_recovery_makes_a_person_without_an_entry_an_approver(trusted):
    """Every passkey belongs to somebody off the allow list, and the next person never asked for an emailed code."""
    new = 'reviewer.new@example.test'
    trusted.monkeypatch.setenv('AVARA_PAY_REVIEWERS', new)
    assert post(trusted, 'recovery/start', email=new, recovery_code=CODES[1]).status_code == 200
    supervise(trusted, CODES[1])
    assert trusted.rows('SELECT 1 FROM pay_reviewers WHERE email=?', (new,)) == []
    done, key = finish(trusted, CODES[1], email=new)
    assert done.status_code == 200, done.text
    with server.db() as con:
        assert [p['email'] for p in pay.approvers(con) if p['passkeys']] == [new]
    assert signs_in(trusted, key) == 200


@pytest.mark.parametrize('step', ['recovery/start', 'setup/code', 'setup/finish'])
def test_a_sign_in_that_ends_on_the_way_starts_and_saves_nothing(shop, step):  # noqa: F811
    """The page was signed in when the request arrived; the sign-in is gone when the lock is taken."""
    shop.monkeypatch.setenv('AVARA_OWNER_RECOVERY_HASHES', HASHES)
    shop.monkeypatch.setenv('AVARA_STORE_PUBLIC_URL', 'https://testserver')
    body = {'email': REVIEWER}
    if step == 'recovery/start':
        shop.add_passkey()
        body['recovery_code'] = CODES[2]
    if step == 'setup/finish':
        assert post(shop, 'setup/code', email=REVIEWER).status_code == 200
        code, key = shop.emailed_code(), Passkey()
        start = post(shop, 'setup/start', email=REVIEWER, code=code).json()
        body.update(code=code, challenge_id=start['challenge_id'], credential=key.create(start['publicKey']))
    before, real = shop.rows(KEYS), pay._signed_in_owner

    def then_signed_out(*args, **kwargs):
        actor = real(*args, **kwargs)
        shop.run('DELETE FROM owner_sessions')
        return actor
    shop.monkeypatch.setattr(pay, '_signed_in_owner', then_signed_out)
    # action_start() reads the sign-in as well: only the check under the lock is under test here
    shop.monkeypatch.setattr(pay, 'confirmed', lambda *_: None)
    shop.monkeypatch.setattr(pay, '_owner', lambda *_args, **_kwargs: 'owner:test')
    assert post(shop, step, **body).status_code == 401
    assert shop.rows(KEYS) == before and shop.rows("SELECT 1 FROM pay_challenges WHERE id='recovery'") == []


@pytest.mark.parametrize('meanwhile', ['dispute', 'removed', 'recovery', 'signed out'])
def test_cleanup_stops_at_whatever_happened_after_it_was_confirmed(trusted, meanwhile):
    """Two pictures are due. Something happens while the first is being deleted: the second stays."""
    for n in (1, 2):
        trusted.submitted(n, utr=f'41234567890{n}')
    trusted.run("UPDATE pay_evidence SET state='approved', delete_after=1")
    path, db, stored, waiting = 'cleanup?apply=true', server.db, pay.storage, []
    proof = trusted.proof(post(trusted, path))
    event = {'dispute': 'UPDATE pay_evidence SET disputed=1 WHERE deleted_at IS NULL', 'removed': 'DELETE FROM pay_passkeys',
             'signed out': 'DELETE FROM owner_sessions',
             'recovery': "INSERT INTO pay_challenges(id,session_hash,action_hash,challenge,expires) VALUES ('recovery','x','recovery',"
                         f"""'{json.dumps({'email': REVIEWER, 'started': 1})}',{int(time.time()) + 999})"""}[meanwhile]

    def deletes(method, *args):
        if method == 'DELETE' and not inside:
            waiting.append(event)
        return stored(method, *args)

    def next_transaction():                                                                          # the lock of the first picture is free again
        if waiting and not inside:
            inside.append(1)
            trusted.run(waiting.pop())
        return db()
    inside = []
    trusted.monkeypatch.setattr(pay, 'storage', deletes)
    trusted.monkeypatch.setattr(server, 'db', next_transaction)
    answer = post(trusted, path, confirm=proof)
    trusted.monkeypatch.setattr(server, 'db', db)
    assert answer.status_code == {'dispute': 200, 'removed': 403, 'recovery': 409, 'signed out': 401}[meanwhile], answer.text
    assert len(trusted.rows('SELECT 1 FROM pay_evidence WHERE deleted_at IS NULL')) == 1
    assert len(trusted.rows("SELECT 1 FROM audit_log WHERE action='pay_screenshot_deleted'")) == 1    # what was deleted is on record even so
