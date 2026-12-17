"""Final 1.3.4 limits, their resets, and what 1.3.3 users keep. Synthetic data only."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from storefront import ai_chat, licensing, server
from tests import test_universal_licensing as fixtures

DAY = 86400
MONDAY = 1_798_416_000  # Mon 28 Dec 2026 00:00 UTC


@pytest.fixture
def store():
    case = fixtures.StoreTestCase()
    case.setUp()
    try:
        yield case
    finally:
        case.doCleanups()


def version(n, value):
    with server.db() as con:
        con.execute('UPDATE app_installations SET app_version=? WHERE id=?',
                    (value, licensing.installation_id(fixtures.token(n))))


def paid(store, n, tier, value='1.3.4'):
    store.account(n)
    version(n, value)
    now = int(time.time())
    with server.db() as con:
        con.execute("INSERT OR REPLACE INTO entitlements(installation_id,plan_id,tier,state,starts_at,expires_at,updated_at) "
                    "VALUES(?,?,?,'active',?,?,?)", (licensing.installation_id(fixtures.token(n)),
                    tier, tier, now - 10, now + 400 * DAY, now))


def use(store, feature, n=1):
    return store.client.post('/api/v2/feature/consume', json={'token': fixtures.token(n), 'feature': feature}).status_code


def clock(now):
    return patch.object(server.time, 'time', return_value=now)


@pytest.mark.parametrize('tier,screen,build', [('basic', 5, 5), ('pro', 10, 10)])
def test_paid_screen_is_daily_and_does_not_pile_up(store, tier, screen, build):
    paid(store, 1, tier)
    with clock(MONDAY):
        assert [use(store, 'screen') for _ in range(screen + 1)] == [200] * screen + [429]
        assert [use(store, 'website') for _ in range(build + 1)] == [200] * build + [429]
    with clock(MONDAY + DAY - 1):
        assert use(store, 'screen') == 429
    with clock(MONDAY + 3 * DAY):  # two unused days add nothing
        assert [use(store, 'screen') for _ in range(screen + 1)] == [200] * screen + [429]
        assert use(store, 'website') == 429
    with clock(MONDAY + 7 * DAY):
        assert use(store, 'website') == 200


def test_free_screen_is_three_a_week(store):
    store.account(1)
    version(1, '1.3.4')
    assert store.client.post('/api/v2/free/start', json={'token': fixtures.token(1), 'machine': hashlib.sha256(b'm').hexdigest()}).status_code == 200
    version(1, '1.3.4')
    now = int(time.time())
    next_week = ai_chat.week_start(now) + 7 * DAY
    assert [use(store, 'screen') for _ in range(4)] == [200, 200, 200, 429]
    assert [use(store, 'presentation') for _ in range(4)] == [200, 200, 200, 429]
    view = store.client.post('/api/v2/free/usage', json={'token': fixtures.token(1)}).json()['features']
    assert (view['screen']['limit'], view['screen']['used'], view['screen']['window']) == (3, 3, 'week')
    assert (view['presentation']['limit'], view['presentation']['window']) == (3, 'month')
    with clock(next_week):
        assert use(store, 'screen') == 200


def test_older_apps_keep_what_they_had(store):
    paid(store, 1, 'basic', '1.3.3')
    assert {use(store, 'screen') for _ in range(40)} == {200}
    assert {use(store, 'website') for _ in range(8)} == {200}
    store.account(2)
    assert store.client.post('/api/v2/free/start', json={'token': fixtures.token(2), 'machine': hashlib.sha256(b'n').hexdigest()}).status_code == 200
    version(2, '1.3.3')
    assert [use(store, 'screen', 2) for _ in range(31)] == [200] * 30 + [429]


def test_parallel_requests_cannot_pass_the_limit(store):
    paid(store, 1, 'basic')
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: use(store, 'screen'), range(20)))
    assert codes.count(200) == 5 and codes.count(429) == 15


def test_changing_plan_keeps_todays_use_and_devices_share_it(store):
    paid(store, 1, 'basic')
    assert [use(store, 'screen') for _ in range(5)] == [200] * 5
    paid(store, 1, 'pro')
    assert [use(store, 'screen') for _ in range(6)] == [200] * 5 + [429]
    paid(store, 1, 'basic')
    assert use(store, 'screen') == 429
    with server.db() as con:  # a second computer on the same account
        user = con.execute('SELECT user_id FROM app_installations WHERE id=?',
                           (licensing.installation_id(fixtures.token(1)),)).fetchone()[0]
    paid(store, 2, 'pro')
    with server.db() as con:
        con.execute('UPDATE app_installations SET user_id=? WHERE id=?', (user, licensing.installation_id(fixtures.token(2))))
    assert use(store, 'screen', 2) == 429


def test_hosted_ai_messages_are_weekly(store):
    assert {k: ai_chat.WEEKLY[k] for k in ('free', 'basic', 'pro', 'pro_trial')} == {'free': 15, 'basic': 100, 'pro': 250, 'pro_trial': 250}
