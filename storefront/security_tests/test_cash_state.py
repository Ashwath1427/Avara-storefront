"""Dot's audit of 25 December 2026: a cash confirmation counts only for the exact customer, computer, plan, amount and complete
plan record the page showed, checked in the same transaction that writes the money."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from storefront import licensing, pay, server
from storefront.security_tests.test_pay import SIGNED, cash_body, preview, proof, shop, take_cash, token_of  # noqa: F401

DAY = 86400
CASH = '/api/owner/pay/cash'


def everything(shop):  # noqa: F811
    """Every record except the open questions themselves, the attempt counters and when a passkey was last used."""
    with server.db() as con:
        names = [r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='avara_store'" if server.DATABASE_URL
                                          else "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        assert len(names) > 20
        return {n: sorted(map(str, con.execute(f'SELECT * FROM {n}').fetchall())) for n in names
                if n not in ('pay_challenges', 'rate_limits', 'pay_passkeys')}


def with_plan(shop, plan='pro', left=20, state='active', n=1):  # noqa: F811
    """A signed-in customer whose computer has this plan, last changed yesterday."""
    web, now = shop.customer(n), int(time.time())
    if not shop.rows('SELECT 1 FROM plans WHERE id=?', (plan,)):
        shop.run("INSERT INTO plans(id,name,tier,price_inr,term_days,six_month,active,sort,legacy_label) VALUES (?,?,'basic',0,30,0,0,0,?)", (plan, plan, plan))
    shop.run('INSERT INTO entitlements(installation_id,plan_id,tier,six_month,state,starts_at,expires_at,paused_at,updated_at) VALUES (?,?,?,0,?,?,?,?,?)',
             (licensing.installation_id(token_of(n)), plan, 'pro' if 'pro' in plan else 'basic', state, now - 5 * DAY, now + left * DAY,
              now - DAY if state == 'paused' else None, now - DAY))
    return web


def seen(shop, web, plan='pro', **more):  # noqa: F811
    shown = preview(shop, web.user_id, plan)
    assert shown.status_code == 200, shown.text
    return cash_body(web.user_id, plan_id=plan, seen_version=shown.json()['seen_version'], **more), shown.json()


def ask(shop, body, **more):  # noqa: F811
    return shop.owner.post(CASH, headers=shop.owner_headers, json={**body, **more})


NOW = 'SELECT expires_at FROM entitlements'
CHANGES = {  # what happens between the page and the confirmation; the end date stays the same every time
    'other plan': "UPDATE entitlements SET plan_id='basic',tier='basic',updated_at=?",
    'paused': "UPDATE entitlements SET state='paused',paused_at=?",
    'cancelled': "UPDATE entitlements SET state='cancelled',paused_at=?",
    'only the update time': 'UPDATE entitlements SET updated_at=?',
}


@pytest.mark.parametrize('change', CHANGES)
def test_a_changed_plan_record_refuses_even_with_the_same_end_date(shop, change):  # noqa: F811
    web = with_plan(shop)
    key = shop.add_passkey()
    body, _shown = seen(shop, web)
    signed = proof(key, ask(shop, body))  # the fingerprint was given for what the page showed
    end = shop.rows(NOW)
    shop.run(CHANGES[change], (int(time.time()),))
    before = everything(shop)
    refused = ask(shop, body, **signed)
    assert refused.status_code == 409 and refused.json()['stale'] and shop.rows(NOW) == end
    assert everything(shop) == before
    assert ask(shop, body, **signed).status_code == 403  # that fingerprint is used up
    fresh, shown = seen(shop, web)
    assert fresh['seen_version'] != body['seen_version']
    done = ask(shop, fresh, **proof(key, ask(shop, fresh)))  # a new page and a new fingerprint
    assert done.status_code == 200 and abs(done.json()['expires'] - shown['expires']) < 5


def test_a_resumed_plan_refuses_the_paused_page(shop):  # noqa: F811
    web = with_plan(shop, state='paused')
    body, shown = seen(shop, web)
    assert shown['current']['state'] == 'paused'
    shop.run("UPDATE entitlements SET state='active',paused_at=NULL")  # same end date, same update time
    before = everything(shop)
    assert take_cash(shop, body).json()['stale'] and everything(shop) == before


@pytest.mark.parametrize('field', ['user_id', 'installation_id', 'plan_id', 'amount_paise', 'seen_version', 'request_id', 'again'])
def test_the_fingerprint_is_for_exactly_this_payment(shop, field):  # noqa: F811
    web, other = with_plan(shop), with_plan(shop, 'basic', n=2)
    key = shop.add_passkey()
    body, _ = seen(shop, web)
    theirs, _ = seen(shop, other, 'basic', request_id='cash-request-000077', again=True)
    theirs['amount_paise'] = 15000
    before = everything(shop)
    assert ask(shop, {**body, field: theirs[field]}, **proof(key, ask(shop, body))).status_code == 403
    assert everything(shop) == before


def test_the_wrong_customer_or_computer_is_refused(shop):  # noqa: F811
    web, other = with_plan(shop), with_plan(shop, n=2)
    body, _ = seen(shop, web)
    before = everything(shop)
    theirs = licensing.installation_id(token_of(2))
    for wrong in ({'installation_id': theirs}, {'user_id': other.user_id}, {'installation_id': 'ins_unknown'}, {'user_id': 99999}):
        assert take_cash(shop, {**body, **wrong}).status_code in (404, 409), wrong
    for missing in ('installation_id', 'seen_version'):
        assert take_cash(shop, {k: v for k, v in body.items() if k != missing}).status_code == 422
        assert take_cash(shop, {**body, missing: ''}).status_code == 422
    assert everything(shop) == before


@pytest.mark.parametrize('owner', ['somebody else', 'nobody'])
def test_a_computer_that_changed_hands_after_the_fingerprint_is_refused(shop, owner):  # noqa: F811
    web, other = with_plan(shop), shop.customer(2)
    key = shop.add_passkey()
    body, _ = seen(shop, web)
    signed = proof(key, ask(shop, body))
    shop.run('UPDATE app_installations SET user_id=? WHERE id=?', (other.user_id if owner == 'somebody else' else None, body['installation_id']))
    before = everything(shop)
    assert ask(shop, body, **signed).status_code == 409 and everything(shop) == before


def test_a_change_that_is_being_saved_right_now_is_waited_for_and_then_refused(shop):  # noqa: F811
    """The older subscription screens do not ask for the shared lock, so the payment must hold the rows itself."""
    web = with_plan(shop)
    body, _ = seen(shop, web)
    client, answer = shop.client(), []
    client.cookies.update(shop.owner.cookies)
    pay_now = threading.Thread(target=lambda: answer.append(client.post(CASH, headers=shop.owner_headers, json={**body, 'confirm': SIGNED})))
    with server.db() as con:
        con.execute("UPDATE entitlements SET plan_id='basic',tier='basic'")
        pay_now.start()
        time.sleep(1.5)
        assert not answer  # it waits
    pay_now.join(20)
    assert answer[0].status_code == 409 and answer[0].json()['stale']
    assert shop.rows('SELECT COUNT(*) FROM pay_receipts')[0][0] == 0


def test_nobody_changes_the_plan_between_the_check_and_the_last_write(shop):  # noqa: F811
    web = with_plan(shop)
    body, shown = seen(shop, web)
    order, real = [], pay.tell

    def change():
        with server.db() as con:
            con.execute("UPDATE entitlements SET state='paused',paused_at=1")
        order.append('changed')

    def slow(*args, **how):  # the last write of the payment
        other = threading.Thread(target=change)
        other.start()
        other.join(1.5)
        order.append('still waiting' if other.is_alive() else 'came between')
        threads.append(other)
        return real(*args, **how)

    threads = []
    shop.monkeypatch.setattr(pay, 'tell', slow)
    done = take_cash(shop, body)
    threads[0].join(20)
    assert done.status_code == 200 and order == ['still waiting', 'changed']
    assert abs(shop.rows(NOW)[0][0] - shown['expires']) < 5


def test_one_of_many_different_changes_wins(shop):  # noqa: F811
    """Three devices take the cash, three others change the plan by hand, all from the same page."""
    web = with_plan(shop, 'basic')
    body, _ = seen(shop, web)
    entitlement, version = shop.rows('SELECT id FROM entitlements')[0][0], body['seen_version']

    def go(n):
        client = shop.client()
        client.cookies.update(shop.owner.cookies)
        if n % 2:
            return 'plan', client.post(f'/api/owner/entitlements/{entitlement}', headers=shop.owner_headers, json={
                'action': 'extend', 'days': 30, 'version': version, 'confirm': SIGNED}).status_code
        return 'cash', client.post(CASH, headers=shop.owner_headers, json={**body, 'request_id': f'cash-request-30000{n}', 'again': True, 'confirm': SIGNED}).status_code

    with ThreadPoolExecutor(6) as pool:
        answers = sorted(pool.map(go, range(6)), key=lambda a: a[1])
    assert [a[1] for a in answers] == [200] + [409] * 5, answers
    left = round((shop.rows(NOW)[0][0] - time.time()) / DAY)
    assert left == 50 and shop.rows('SELECT COUNT(*) FROM pay_receipts')[0][0] == (answers[0][0] == 'cash')


@pytest.mark.parametrize('broken', ['book', 'tell', 'audit'])
def test_a_fault_in_the_middle_writes_nothing_at_all(shop, broken):  # noqa: F811
    web = with_plan(shop)
    body, _ = seen(shop, web)
    before = everything(shop)

    def fail(*_args, **_how):
        raise RuntimeError('synthetic fault')

    with shop.monkeypatch.context() as patch:
        patch.setattr(*{'book': (pay, 'fingerprint'), 'tell': (pay, 'tell'), 'audit': (server, 'audit')}[broken], fail)
        with pytest.raises(RuntimeError):
            take_cash(shop, body)
    assert everything(shop) == before
    assert take_cash(shop, body).status_code == 200  # and the same page can simply be confirmed again
