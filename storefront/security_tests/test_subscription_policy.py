"""When a paid term starts and ends, the same on every way to activate a plan (owner's rule, 25 December 2026):
Free and trial days never become paid days, a renewal of the same plan keeps the paid days that are left, and an ended plan starts anew."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from storefront import licensing, server
from storefront.security_tests.test_cash_state import everything
from storefront.security_tests.test_pay import SIGNED, cash_body, money_rows, preview, proof, shop, take_cash, token_of  # noqa: F401

DAY = 86400
PRICE = {'basic': 150, 'pro': 200, 'six_month_basic': 1000, 'six_month_pro': 1400}
TERM = {'basic': 30, 'pro': 30, 'six_month_basic': 180, 'six_month_pro': 180}
LABEL = {'basic': 'Basic — ₹150/month', 'pro': 'Pro — ₹200/month', 'six_month_basic': '6-Month Basic — ₹1,000/6 months',
         'six_month_pro': '6-Month Pro — ₹1,400/6 months'}
WAYS = ['cash', 'upi', 'app_order', 'website_order']


def give(shop, plan, left, state='active', paused=None):  # noqa: F811
    """This customer's computer has a plan with so many days left."""
    now = int(time.time())
    with server.db() as con:
        for free in (server.FREE_PLAN, server.PRO_TRIAL, server.FREE_WEEK):
            if not con.execute('SELECT 1 FROM plans WHERE id=?', (free['id'],)).fetchone():
                con.execute('INSERT INTO plans(id,name,tier,price_inr,term_days,six_month,active,sort,legacy_label) VALUES (?,?,?,0,?,0,0,0,?)',
                            (free['id'], free['name'], free['tier'], free['term_days'], free['name']))
        con.execute('INSERT INTO entitlements(installation_id,plan_id,tier,six_month,state,starts_at,expires_at,paused_at,updated_at) '
                    'VALUES (?,?,?,?,?,?,?,?,?)', (licensing.installation_id(token_of(1)), plan, 'pro' if 'pro' in plan else 'basic',
                                                   int(plan.startswith('six')), state, now - 5 * DAY, now + left * DAY, paused, now - 5 * DAY))


def buy(shop, web, plan, way, n=1):  # noqa: F811
    if way == 'cash':
        shown = preview(shop, web.user_id, plan).json()
        done = take_cash(shop, cash_body(web.user_id, f'cash-policy-{n:08d}', plan_id=plan, amount_paise=PRICE[plan] * 100, again=n > 1,
                                         seen_version=shown['seen_version']))
        assert done.status_code != 200 or abs(done.json()['expires'] - shown['expires']) < 5  # the page showed the real end
        return done
    if way == 'upi':
        order_id, utr = shop.order(plan=plan), f'{n}23456789012'
        assert shop.upload(shop.link(web, order_id), utr, upload_id=f'upload-{n:04d}').status_code == 200
        return shop.approve(order_id, utr=utr, amount=PRICE[plan] * 100)
    if way == 'app_order':
        return shop.owner.post('/api/owner/license-orders/approve', headers=shop.owner_headers, json={'order_id': shop.order(plan=plan), 'confirm': SIGNED})
    return activate(shop, website_order(shop, web, plan), plan)


def website_order(shop, web, plan='pro'):  # noqa: F811
    """An older order from the website, paid and approved, not used yet."""
    with server.db() as con:
        server.activation_table(con)
        return con.execute("INSERT INTO orders(user_id,plan,addon,terms_version,created,status,platform,approved_at) VALUES "
                           "(?,?,'None','t',?,'approved','windows',?) RETURNING id", (web.user_id, LABEL[plan], int(time.time()), int(time.time()))).fetchone()[0]


def activate(shop, order_id, plan='pro', n=1, confirm=SIGNED):  # noqa: F811
    return shop.owner.post(f'/api/admin/order/{order_id}/activate', headers=shop.owner_headers, json={
        'code': ('PRO-' if 'pro' in plan else 'BASIC-') + licensing.legacy_code(token_of(n)), 'replace_existing': True, 'confirm': confirm})


def now_has(shop):  # noqa: F811
    """What the customer's app is told: plan, days left, days since the start."""
    row, = shop.rows('SELECT plan_id,state,expires_at,starts_at FROM entitlements WHERE installation_id=? OR legacy_code=?',
                     (licensing.installation_id(token_of(1)), licensing.legacy_code(token_of(1))))
    told = shop.client().post('/api/activation/check', json={'token': token_of(1)}).json()
    assert (told['status'], told['expires']) == ('active', row[2]) and row[1] == 'active'
    return row[0], round((row[2] - time.time()) / DAY, 2), round((time.time() - row[3]) / DAY, 2)


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('plan', ['pro', 'six_month_basic'])
@pytest.mark.parametrize('before,left', [('free', 25), ('pro_trial', 5), ('free_week', 5)])
def test_free_and_trial_days_never_become_paid_days(shop, way, plan, before, left):  # noqa: F811
    web = shop.customer()
    give(shop, before, left)
    done = buy(shop, web, plan, way)
    assert done.status_code == 200, done.text
    assert now_has(shop) == (plan, TERM[plan], 0)


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('plan', ['basic', 'pro', 'six_month_pro'])
def test_an_early_renewal_keeps_every_paid_day(shop, way, plan):  # noqa: F811
    web = shop.customer()
    give(shop, plan, 12)
    assert buy(shop, web, plan, way).status_code == 200
    assert now_has(shop) == (plan, 12 + TERM[plan], 5)
    assert buy(shop, web, plan, way, 2).status_code == 200  # and once more
    assert now_has(shop)[:2] == (plan, 12 + 2 * TERM[plan])


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('before,state', [('pro', 'active'), ('basic', 'active'), ('free', 'active'), ('pro_trial', 'active'), ('pro', 'cancelled')])
def test_an_ended_plan_starts_anew(shop, way, before, state):  # noqa: F811
    web = shop.customer()
    give(shop, before, 20 if state == 'cancelled' else -3, state)
    assert buy(shop, web, 'pro', way).status_code == 200
    assert now_has(shop) == ('pro', 30, 0)


@pytest.mark.parametrize('way', WAYS)
def test_a_paused_plan_gets_its_pause_back_but_a_paused_free_plan_does_not(shop, way):  # noqa: F811
    web, now = shop.customer(), int(time.time())
    give(shop, 'pro', 10, 'paused', now - 4 * DAY)
    assert buy(shop, web, 'pro', way).status_code == 200
    assert now_has(shop)[:2] == ('pro', 44)
    shop.run("UPDATE entitlements SET plan_id='free',state='paused',paused_at=?", (now - 4 * DAY,))
    assert buy(shop, web, 'pro', way, 2).status_code == 200
    assert now_has(shop)[:2] == ('pro', 30)


@pytest.mark.parametrize('way', WAYS[:3])
@pytest.mark.parametrize('before,plan', [('basic', 'pro'), ('pro', 'basic'), ('pro', 'six_month_pro'), ('six_month_pro', 'pro')])
def test_changing_between_paid_plans_is_as_before(shop, way, before, plan):  # noqa: F811
    web = shop.customer()
    give(shop, before, 12)
    assert buy(shop, web, plan, way).status_code == 200
    assert now_has(shop)[:2] == (plan, 12 + TERM[plan])


def test_a_website_order_for_another_plan_is_as_before(shop):  # noqa: F811
    web = shop.customer()
    assert buy(shop, web, 'basic', 'website_order').status_code == 200
    assert buy(shop, web, 'pro', 'website_order').status_code == 200
    assert now_has(shop)[:2] == ('pro', 30)


@pytest.mark.parametrize('way', WAYS)
def test_other_customers_keep_what_they_have(shop, way):  # noqa: F811
    web, _other = shop.customer(), shop.customer(2)
    give(shop, 'free', 25)
    now = int(time.time())
    shop.run("INSERT INTO entitlements(installation_id,plan_id,tier,six_month,state,starts_at,expires_at,updated_at) VALUES (?,'pro','pro',0,'active',?,?,?)",
             (licensing.installation_id(token_of(2)), now - DAY, now + 55 * DAY, now))
    before = shop.rows('SELECT * FROM entitlements WHERE installation_id=?', (licensing.installation_id(token_of(2)),))
    assert buy(shop, web, 'pro', way).status_code == 200
    assert shop.rows('SELECT * FROM entitlements WHERE installation_id=?', (licensing.installation_id(token_of(2)),)) == before
    assert shop.rows("SELECT COUNT(*) FROM entitlement_history")[0][0] >= 1  # the old Free plan is kept in the history


def test_one_website_order_activated_many_times_at_once_gives_one_term(shop):  # noqa: F811
    web = shop.customer()
    give(shop, 'pro', 12)
    with server.db() as con:
        server.activation_table(con)
        order_id = con.execute("INSERT INTO orders(user_id,plan,addon,terms_version,created,status,platform,approved_at) VALUES "
                               "(?,?,'None','t',1,'approved','windows',1) RETURNING id", (web.user_id, LABEL['pro'])).fetchone()[0]

    def go(_):
        client = shop.client()
        client.cookies.update(shop.owner.cookies)
        return client.post(f'/api/admin/order/{order_id}/activate', headers=shop.owner_headers, json={
            'code': 'PRO-' + licensing.legacy_code(token_of(1)), 'confirm': SIGNED}).status_code

    with ThreadPoolExecutor(5) as pool:
        assert sorted(pool.map(go, range(5))) == [200] + [409] * 4
    assert now_has(shop)[:2] == ('pro', 42)


def test_two_devices_record_one_cash_payment_for_a_free_customer(shop):  # noqa: F811
    web = shop.customer()
    give(shop, 'free', 25)
    seen = preview(shop, web.user_id).json()
    assert seen['current']['name'] == 'AVARA Free' and abs(seen['expires'] - time.time() - 30 * DAY) < 60

    def go(n):
        client = shop.client()
        client.cookies.update(shop.owner.cookies)
        return client.post('/api/owner/pay/cash', headers=shop.owner_headers, json={
            **cash_body(web.user_id, f'cash-request-20000{n}', again=True, seen_version=seen['seen_version']), 'confirm': SIGNED}).status_code

    with ThreadPoolExecutor(5) as pool:
        assert sorted(pool.map(go, range(5))) == [200] + [409] * 4
    assert now_has(shop) == ('pro', 30, 0) and money_rows(shop) == [1] * 5


# ------------------------------------------------------------------ whose computer an older website order may activate (Dot's audit)

HANDS = {'somebody else': 'UPDATE app_installations SET user_id=(SELECT id FROM users WHERE email=\'customer2@example.test\') WHERE id=?',
         'nobody signed in': 'UPDATE app_installations SET user_id=NULL WHERE id=?'}


@pytest.mark.parametrize('hands', HANDS)
@pytest.mark.parametrize('before', [None, 'free', 'pro'])
def test_a_website_order_never_activates_a_computer_that_is_not_the_buyers(shop, hands, before):  # noqa: F811
    web, _other = shop.customer(), shop.customer(2)
    if before:
        give(shop, before, 12)
    order_id = website_order(shop, web)
    shop.run(HANDS[hands], (licensing.installation_id(token_of(1)),))
    records = everything(shop)
    refused = activate(shop, order_id)
    assert refused.status_code == 409 and 'Nothing was changed' in refused.json()['detail'] and everything(shop) == records


def test_a_computer_that_changes_hands_after_the_fingerprint_is_refused(shop):  # noqa: F811
    web, _other = shop.customer(), shop.customer(2)
    give(shop, 'pro', 12)
    key, order_id = shop.add_passkey(), website_order(shop, web)
    signed = proof(key, activate(shop, order_id, confirm=None))['confirm']
    assert signed['credential']
    shop.run(HANDS['somebody else'], (licensing.installation_id(token_of(1)),))
    records = everything(shop)
    assert activate(shop, order_id, confirm=signed).status_code == 409 and everything(shop) == records
    assert activate(shop, order_id, confirm=signed).status_code == 403  # the fingerprint is used up
    shop.run('UPDATE app_installations SET user_id=? WHERE id=?', (web.user_id, licensing.installation_id(token_of(1))))
    assert activate(shop, order_id, confirm=proof(key, activate(shop, order_id, confirm=None))['confirm']).status_code == 200
    assert now_has(shop)[:2] == ('pro', 42)


def test_a_plan_that_moved_to_another_computer_or_exists_twice_is_refused(shop):  # noqa: F811
    web = shop.customer()
    shop.customer(2, email='customer1@example.test')  # the same customer's second computer
    give(shop, 'pro', 12)
    code, order_id = licensing.legacy_code(token_of(1)), website_order(shop, web)
    shop.run('UPDATE entitlements SET legacy_code=?,installation_id=?', (code, licensing.installation_id(token_of(2))))
    records = everything(shop)
    assert activate(shop, order_id).status_code == 409 and everything(shop) == records
    now = int(time.time())
    shop.run("INSERT INTO entitlements(installation_id,plan_id,tier,six_month,state,starts_at,expires_at,updated_at) VALUES (?,'pro','pro',0,'active',?,?,?)",
             (licensing.installation_id(token_of(1)), now, now + DAY, now))
    records = everything(shop)
    assert activate(shop, order_id).status_code == 409 and everything(shop) == records


def activated_long_ago(shop, web, n=7, left=5):  # noqa: F811
    """An old app that was activated for this customer in the past and has never signed in."""
    order_id, now, code = website_order(shop, web), int(time.time()), licensing.legacy_code(token_of(n))
    with server.db() as con:
        con.execute("INSERT INTO installations(code,order_id,plan,expires,state) VALUES (?,?,'pro',?,'active')", (code, order_id, now + left * DAY))
        server.sync_legacy_entitlement(con, code)
    return order_id


def signed_in(shop, web, n, platform='windows'):  # noqa: F811
    with server.db() as con:
        server.upsert_installation(con, token_of(n), platform, '1.3.4', int(time.time()))
        con.execute('UPDATE app_installations SET user_id=? WHERE legacy_code=?', (web.user_id, licensing.legacy_code(token_of(n))))


def test_a_code_alone_never_activates_a_computer_nobody_is_known_to_own(shop):  # noqa: F811
    web, other = shop.customer(), shop.customer(2)
    order_id = website_order(shop, web)
    for plan, confirm in (('pro', None), ('pro', SIGNED), ('basic', SIGNED)):  # it says no before it asks for the passkey
        records = everything(shop)
        refused = activate(shop, order_id, plan, n=7, confirm=confirm)
        assert refused.status_code == 409 and 'does not prove it' in refused.json()['detail'] and everything(shop) == records
    signed_in(shop, other, 7)  # somebody else signs in there: still no
    records = everything(shop)
    assert activate(shop, order_id, n=7).status_code == 409 and everything(shop) == records
    signed_in(shop, web, 8)  # the customer signs in on their computer: now it is known
    assert activate(shop, order_id, n=8).status_code == 200
    assert shop.rows("SELECT state,plan_id FROM entitlements WHERE legacy_code=?", (licensing.legacy_code(token_of(8)),)) == [('active', 'pro')]


def test_a_code_alone_is_also_refused_before_the_licensing_tables_exist(shop):  # noqa: F811
    web = shop.customer()
    shop.monkeypatch.setattr(server, 'licensing_ready', lambda _con: False)
    with server.db() as con:
        server.activation_table(con)
        with pytest.raises(HTTPException) as refused:
            server.website_order_plan(con, licensing.legacy_code(token_of(7)), web.user_id, 'windows')
    assert refused.value.status_code == 409


@pytest.mark.parametrize('order_for, computer', [('mac', 'windows'), ('windows', 'mac'), ('windows', 'linux'), ('windows', 'unknown')])
@pytest.mark.parametrize('before', [None, 'pro'])
def test_an_order_for_another_system_is_refused(shop, order_for, computer, before):  # noqa: F811
    web = shop.customer()
    if before:
        give(shop, before, 12)
    order_id = website_order(shop, web)
    shop.run('UPDATE orders SET platform=? WHERE id=?', (order_for, order_id))
    shop.run('UPDATE app_installations SET platform=?', (computer,))
    records = everything(shop)
    refused = activate(shop, order_id)
    assert refused.status_code == 409 and 'Nothing was changed' in refused.json()['detail'] and everything(shop) == records
    if computer != 'unknown':
        return
    shop.run('UPDATE app_installations SET platform=?', (order_for,))  # AVARA reports its system at the next start
    assert activate(shop, order_id).status_code == 200


def test_a_mac_order_activates_a_mac(shop):  # noqa: F811
    web = shop.customer()
    order_id = website_order(shop, web)
    shop.run("UPDATE orders SET platform='mac'")
    shop.run("UPDATE app_installations SET platform='mac'")
    assert activate(shop, order_id).status_code == 200


@pytest.mark.parametrize('table', ['both tables', 'only the plan', 'only the older table'])
def test_an_old_app_that_never_signed_in_stays_with_its_buyer(shop, table):  # noqa: F811
    web, other = shop.customer(), shop.customer(2)
    activated_long_ago(shop, web)
    if table == 'only the plan':
        shop.run('DELETE FROM installations')
    if table == 'only the older table':
        shop.run('DELETE FROM entitlements')
    theirs, for_mac = website_order(shop, other), website_order(shop, web)
    shop.run("UPDATE orders SET platform='mac' WHERE id=?", (for_mac,))
    records = everything(shop)
    for wrong in (theirs, for_mac):
        assert activate(shop, wrong, n=7).status_code == 409 and everything(shop) == records
    assert activate(shop, website_order(shop, web), n=7).status_code == 200  # its own buyer renews
    renewed = shop.rows('SELECT expires_at FROM entitlements WHERE legacy_code=?', (licensing.legacy_code(token_of(7)),))[0][0]
    assert round((renewed - time.time()) / DAY) == 35


def test_a_new_account_on_that_computer_does_not_get_the_old_plan(shop):  # noqa: F811
    web, other = shop.customer(), shop.customer(2)
    activated_long_ago(shop, web)
    signed_in(shop, other, 7)
    theirs = website_order(shop, other)
    records = everything(shop)
    assert activate(shop, theirs, n=7).status_code == 409 and everything(shop) == records
    shop.run('DELETE FROM app_installations WHERE legacy_code=?', (licensing.legacy_code(token_of(7)),))
    shop.run('UPDATE entitlements SET legacy_order_id=NULL')  # nobody can say whose plan it is
    mine = website_order(shop, web)
    records = everything(shop)
    assert activate(shop, mine, n=7).status_code == 409 and everything(shop) == records


def test_a_sign_in_that_is_being_saved_right_now_is_waited_for(shop):  # noqa: F811
    web, _other = shop.customer(), shop.customer(2)
    order_id, answer, client = website_order(shop, web), [], shop.client()
    client.cookies.update(shop.owner.cookies)
    go = threading.Thread(target=lambda: answer.append(client.post(f'/api/admin/order/{order_id}/activate', headers=shop.owner_headers, json={
        'code': 'PRO-' + licensing.legacy_code(token_of(1)), 'confirm': SIGNED})))
    with server.db() as con:
        con.execute(HANDS['somebody else'], (licensing.installation_id(token_of(1)),))
        go.start()
        time.sleep(1.5)
        assert not answer
    go.join(20)
    assert answer[0].status_code == 409 and shop.rows('SELECT COUNT(*) FROM entitlements')[0][0] == 0


@pytest.mark.parametrize('before', ['free', 'pro'])
def test_a_fault_while_activating_a_website_order_writes_nothing(shop, before):  # noqa: F811
    web = shop.customer()
    give(shop, before, 12)
    order_id = website_order(shop, web)
    records = everything(shop)

    def fail(*_args, **_how):
        raise RuntimeError('synthetic fault')

    with shop.monkeypatch.context() as patch:
        patch.setattr(server, 'audit', fail)
        with pytest.raises(RuntimeError):
            activate(shop, order_id)
    assert everything(shop) == records and activate(shop, order_id).status_code == 200
