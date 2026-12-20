"""Owner plan changes, subscription labels, expiry enforcement and the account-switch case.

Run from the repository root: python -m pytest storefront/security_tests/test_subscriptions.py
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from storefront import licensing, server
from storefront.security_tests.test_pay import MOBILE_KEY, SIGNED, shop, token_of  # noqa: F401  (shop is the fixture)

DAY = 86400


def inst(n=1):
    return licensing.installation_id(token_of(n))


def give(shop, n=1, plan='pro', state='active', left=10 * DAY, **cols):
    """A subscription row exactly as the store would hold it."""
    now = int(time.time())
    chosen = {p['id']: p for p in (*licensing.DEFAULT_PLANS, server.FREE_PLAN, server.PRO_TRIAL)}[plan]
    with server.db() as con:
        if plan in ('free', 'pro_trial'):
            server._upsert_hidden_plan(con, chosen)
        row = {'installation_id': inst(n), 'plan_id': plan, 'tier': chosen['tier'], 'six_month': int(chosen.get('six_month', 0)),
               'state': state, 'starts_at': now - DAY, 'expires_at': now + left, 'updated_at': now,
               'paused_at': now - 3600 if state == 'paused' else None, **cols}
        return con.execute(f"INSERT INTO entitlements({','.join(row)}) VALUES ({','.join('?' * len(row))}) RETURNING id",
                           tuple(row.values())).fetchone()[0]


def listed(shop, entitlement_id):
    return next(e for e in shop.owner.get('/api/owner/entitlements').json()['entitlements'] if e['id'] == entitlement_id)


def preview(shop, entitlement_id, plan):
    return shop.owner.get(f'/api/owner/entitlements/{entitlement_id}/plan-change', params={'plan_id': plan})


def post(shop, entitlement_id, **body):
    return shop.owner.post(f'/api/owner/entitlements/{entitlement_id}', headers=shop.owner_headers, json={**body, 'confirm': SIGNED})


def ledger(shop):
    return shop.rows('SELECT COUNT(*) FROM owner_payment_events')[0][0]


# ------------------------------------------------------------------ labels

@pytest.mark.parametrize('plan,state,left,label,shown', [
    ('free', 'active', 10 * DAY, 'Free', 'active'), ('pro_trial', 'active', 6 * DAY, 'Trial', 'active'),
    ('pro_trial', 'active', -1, 'Trial', 'expired'), ('basic', 'active', 10 * DAY, 'Granted by you', 'active'),
    ('pro', 'active', 10 * DAY, 'Granted by you', 'active'), ('six_month_basic', 'active', 100 * DAY, 'Granted by you', 'active'),
    ('six_month_pro', 'active', 100 * DAY, 'Granted by you', 'active'), ('pro', 'active', 0, 'Granted by you', 'expired'),
    ('pro', 'paused', 10 * DAY, 'Granted by you', 'paused'), ('pro', 'cancelled', 10 * DAY, 'Granted by you', 'cancelled')])
def test_every_subscription_is_named_and_never_counted_without_a_payment(shop, plan, state, left, label, shown):
    shop.customer()
    item = listed(shop, give(shop, plan=plan, state=state, left=left))
    assert (item['type_label'], item['state']) == (label, shown)
    centre = shop.owner.get('/api/owner/command-centre').json()['payments']
    assert (centre['verified_receipts'], centre['paying_customers'], centre['net_paise']) == (0, 0, 0)


def test_only_a_verified_payment_is_paid_and_a_full_refund_ends_that(shop):
    _web, order_id = shop.submitted()
    assert shop.approve(order_id).status_code == 200
    entitlement = shop.rows('SELECT id FROM entitlements')[0][0]
    assert listed(shop, entitlement)['type'] == 'paid'
    assert shop.act(order_id, 'refund', amount_paise=20000, bank_reference='REFUND0001', reason='Asked to stop').status_code == 200
    assert listed(shop, entitlement)['type'] == 'refunded'
    shop.customer(2)  # an order approved the old way: no bank evidence, so not "paid"
    old = shop.order(2)
    shop.run("UPDATE license_orders SET status='approved' WHERE id=?", (old,))
    assert listed(shop, give(shop, 2, source_order_id=old))['type'] == 'unverified'


# ------------------------------------------------------------------ changing a plan

@pytest.mark.parametrize('plan,state', [('free', 'active'), ('pro_trial', 'active'), ('basic', 'active'), ('six_month_basic', 'active'),
                                        ('six_month_pro', 'active'), ('basic', 'paused')])
def test_a_confirmed_change_does_exactly_what_was_shown(shop, plan, state):
    shop.customer()
    entitlement = give(shop, plan=plan, state=state)
    before = listed(shop, entitlement)
    shown = preview(shop, entitlement, 'pro').json()
    assert (shown['current']['id'], shown['proposed']['id'], shown['proposed']['expires_at']) == (plan, 'pro', before['expires_at'])
    assert {a['label'] for a in shown['allowances']} >= {'Websites', 'Presentations', 'Screen tasks', 'AVARA AI messages'}
    assert listed(shop, entitlement) == before  # looking changes nothing
    done = post(shop, entitlement, action='change_plan', plan_id='pro', version=shown['version'], reason='Agreed by phone')
    assert done.status_code == 200, done.text
    after = listed(shop, entitlement)
    assert (after['plan_id'], after['state'], after['expires_at'], after['type']) == ('pro', state, before['expires_at'], 'granted')
    detail = json.loads(shop.rows("SELECT detail FROM audit_log WHERE action='entitlement_change_plan'")[0][0])
    assert (detail['from_plan'], detail['plan_id'], detail['from_expires'], detail['expires'], detail['reason']) == \
        (plan, 'pro', before['expires_at'], before['expires_at'], 'Agreed by phone')
    assert ledger(shop) == 0 and shop.owner.get('/api/owner/pay/summary').json()['gross_paise'] == 0


def test_a_six_month_change_shows_its_new_expiry(shop):
    shop.customer()
    entitlement = give(shop, plan='basic')
    shown = preview(shop, entitlement, 'six_month_pro').json()
    assert abs(shown['proposed']['expires_at'] - time.time() - 180 * DAY) < 10
    assert post(shop, entitlement, action='change_plan', plan_id='six_month_pro', version=shown['version'], reason='Upgrade').status_code == 200
    assert abs(listed(shop, entitlement)['expires_at'] - shown['proposed']['expires_at']) < 10


@pytest.mark.parametrize('target', ['', 'free', 'pro_trial', 'free_week', 'owner', 'pro'])
def test_trials_free_unknown_and_the_same_plan_are_refused(shop, target):
    shop.customer()
    entitlement = give(shop)
    version = listed(shop, entitlement)['version']
    assert preview(shop, entitlement, target).status_code in (400, 409)
    refused = post(shop, entitlement, action='change_plan', version=version, reason='Try anyway', **({'plan_id': target} if target else {}))
    assert refused.status_code in (400, 409)
    assert listed(shop, entitlement)['version'] == version


@pytest.mark.parametrize('state,left', [('active', -1), ('cancelled', DAY)])
def test_ended_subscriptions_cannot_be_revived_by_a_plan_change(shop, state, left):
    shop.customer()
    entitlement = give(shop, plan='basic', state=state, left=left)
    assert preview(shop, entitlement, 'six_month_pro').status_code == 409
    assert post(shop, entitlement, action='change_plan', plan_id='six_month_pro', version=listed(shop, entitlement)['version'],
                reason='Try anyway').status_code == 409


def test_a_change_needs_the_summary_a_reason_and_the_full_owner_session(shop):
    shop.customer()
    entitlement = give(shop, plan='pro_trial')
    version = preview(shop, entitlement, 'basic').json()['version']
    assert post(shop, entitlement, action='change_plan', plan_id='basic', reason='No summary').status_code == 400
    assert post(shop, entitlement, action='change_plan', plan_id='basic', version=version).status_code == 400
    assert shop.client().get(f'/api/owner/entitlements/{entitlement}/plan-change', params={'plan_id': 'basic'}).status_code == 401
    assert shop.owner.post(f'/api/owner/entitlements/{entitlement}', json={'action': 'change_plan', 'plan_id': 'basic',
                           'version': version, 'reason': 'No CSRF'}).status_code == 403
    assert listed(shop, entitlement)['plan_id'] == 'pro_trial'


def test_double_clicks_and_old_screens_change_nothing_twice(shop):
    shop.customer()
    entitlement = give(shop, plan='basic')
    version = preview(shop, entitlement, 'pro').json()['version']
    body = {'action': 'change_plan', 'plan_id': 'pro', 'version': version, 'reason': 'Double click'}
    with ThreadPoolExecutor(4) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: post(shop, entitlement, **body), range(4)))
    assert codes == [200, 409, 409, 409]
    item = listed(shop, entitlement)
    assert [post(shop, entitlement, action='extend', days=30, version=item['version']).status_code for _ in range(2)] == [200, 409]
    assert listed(shop, entitlement)['expires_at'] == item['expires_at'] + 30 * DAY


def test_a_waiting_payment_blocks_a_plan_change(shop):
    shop.submitted(plan='pro')
    entitlement = give(shop, plan='basic')
    assert preview(shop, entitlement, 'pro').status_code == 409


# ------------------------------------------------------------------ expiry is enforced on the server

def status(shop, n=1, version='1.3.4'):
    answer = shop.client().post('/api/v2/activation/status', json={'token': token_of(n), 'platform': 'windows', 'app_version': version})
    assert answer.status_code == 200, answer.text
    return json.loads(licensing._b64d(answer.json()['ticket']['payload']))


def test_trial_expiry_survives_sign_ins_updates_and_refreshes(shop):
    shop.customer()
    entitlement = give(shop, plan='pro_trial', left=6 * DAY)
    expires = listed(shop, entitlement)['expires_at']
    for version in ('1.3.4', '1.3.5', '1.4.0'):
        shop.customer()                                     # signs in again
        status(shop, version=version)                       # the updated app checks in
        shop.owner.get('/api/owner/entitlements')           # the dashboards refresh
        shop.owner.get('/api/owner/command-centre')
    assert listed(shop, entitlement)['expires_at'] == expires


def test_an_expired_plan_is_expired_everywhere_at_once(shop):
    web = shop.customer()
    entitlement = give(shop, plan='pro', left=0)
    ticket = status(shop)
    assert ticket['state'] == 'expired'
    with server.db() as con:
        assert server.ai_account(con, inst(), int(time.time()))[1:3] in (('none', 0), ('soon', 0))
    assert web.get('/api/pay/me').json()['plans'][0]['state'] == 'expired'
    assert web.get('/api/account/installations').json()['installations'][0]['state'] == 'expired'
    assert listed(shop, entitlement)['state'] == 'expired'
    phone = shop.client()
    assert phone.post('/api/owner/mobile/login', json={'key': MOBILE_KEY}).status_code == 200
    assert phone.get('/api/owner/mobile/installations').json()['installations'][0]['status'] == 'expired'


# ------------------------------------------------------------------ another account signs in while a payment waits

def switch(shop, to, n=1):
    """Another account signs in on computer n before the payment is decided."""
    shop.customer(to)
    other = shop.rows('SELECT id FROM users WHERE email=?', (f'customer{to}@example.test',))[0][0]
    shop.run('UPDATE app_installations SET user_id=? WHERE id=?', (other, inst(n)))
    return other


def test_an_account_switch_never_hides_or_moves_a_payment(shop):
    buyer, order_id = shop.submitted()
    switch(shop, 2)
    mine = buyer.get('/api/pay/me')
    assert mine.status_code == 200 and mine.json()['orders'][0]['state'] == 'under_review'
    assert buyer.get(f'/api/pay/orders/{order_id}').status_code == 200
    stranger = shop.client()
    assert stranger.post('/api/login', json={'email': 'customer2@example.test', 'password': 'synthetic-password'}).status_code == 200
    assert stranger.get('/api/pay/me').json()['orders'] == [] and stranger.get(f'/api/pay/orders/{order_id}').status_code == 404
    assert shop.owner.get('/api/owner/pay/queue').json()['items'][0]['account_changed'] is True
    held = shop.approve(order_id)
    assert held.status_code == 409 and 'nothing was activated' in held.json()['detail']
    assert shop.plan() == [] and ledger(shop) == 0
    shop.customer(1)  # the buyer signs in there again
    assert shop.approve(order_id).status_code == 200 and len(shop.plan()) == 1


@pytest.mark.parametrize('action', ['reject', 'request-correction'])
def test_a_switched_order_can_still_be_answered_and_refunded(shop, action):
    buyer, order_id = shop.submitted()
    switch(shop, 2)
    assert shop.act(order_id, action, reason='Computer changed hands').status_code == 200
    if action == 'reject':
        assert shop.act(order_id, 'refund', amount_paise=20000, bank_reference='REFUND0002', reason='Returned').status_code == 200
    assert buyer.get('/api/pay/me').status_code == 200 and shop.plan() == []


def test_sign_in_waits_while_another_accounts_payment_is_checked(shop):
    _buyer, order_id = shop.submitted()
    shop.customer(2)
    attempt = lambda email: shop.client().post('/api/v2/account/login', json={
        'token': token_of(1), 'email': email, 'password': 'synthetic-password', 'platform': 'windows', 'app_version': '1.3.4'})
    refused = attempt('customer2@example.test')
    assert refused.status_code == 409 and 'being checked' in refused.json()['detail'], refused.text
    assert attempt('customer1@example.test').status_code == 200
    assert shop.act(order_id, 'reject', reason='Not found at the bank').status_code == 200
    assert attempt('customer2@example.test').status_code == 200
