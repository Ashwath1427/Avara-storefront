"""Emergency pause: no phone gets a line to a laptop, a reminder note or a notification, whoever it is paired with.

Run from the repository root: python -m pytest storefront/security_tests/test_phone_pause.py
Does each guard matter? python storefront/security_tests/mutate_phone_pause.py
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.routing import WebSocketRoute

from storefront import server
from storefront.security_tests.test_pay import MIGRATIONS, PG_URL, shop, token_of  # noqa: F401  (shop is the fixture)
from storefront.security_tests.test_phone_calls import PUSH, WORDS, Phone, phone  # noqa: F401  (phone is the fixture)
from storefront.security_tests.test_subscriptions import inst

calls, remote = sys.modules[server.calls.__name__], sys.modules[server.remote.__name__]
REAL_PUSH, SHIPPED = calls.push, (calls.REOPENED_AT, calls.PHONE_PAUSED, remote.RELAY_PAUSED)
SIDES = ('pc', 'phone')
ASKED = [('me', None), ('token', {'subscription': PUSH}), ('pair', {'code': 'ABCDEFGH', 'subscription': PUSH}),
         ('say', {'id': 1, 'page': 2, 'audio': WORDS}), ('say', {'id': 1, 'page': 2, 'audio': WORDS, 'transcribe_only': True}),
         *(('call', {'id': 1, 'do': do}) for do in ('answer', 'decline', 'end', 'snooze', 'now', 'live'))]


@pytest.fixture
def paired(phone, monkeypatch):  # noqa: F811
    """A paid computer with a paired phone and a private note, from before the pause. Every setting says: on."""
    if phone.shop.backend == 'postgres':
        import psycopg
        with psycopg.connect(PG_URL, autocommit=True) as con:
            con.execute((MIGRATIONS / '20261214000019_remote_monthly_time.sql').read_text(encoding='utf-8'))
    phone.sent = []
    monkeypatch.setattr(calls, 'push', lambda _to, payload: phone.sent.append(payload))
    monkeypatch.setattr(remote, 'RELAY_PAUSED', False)
    monkeypatch.setenv('AVARA_CALLS_CRON_SECRET', 'made-up-secret-' + 'x' * 20)
    for name in ('AVARA_REMOTE_ENABLED', 'AVARA_CALL_TASKS'):
        monkeypatch.setenv(name, '1')
    phone.shop.run("UPDATE call_phones SET label='private label'")
    return phone


@pytest.fixture
def paused(paired, monkeypatch):
    monkeypatch.setattr(calls, 'REOPENED_AT', None)
    monkeypatch.setattr(calls, 'PHONE_PAUSED', True)
    monkeypatch.setattr(remote, 'RELAY_PAUSED', True)
    return paired


def reopen(phone, monkeypatch):  # noqa: F811
    """As if a reviewed later version had ended the pause just after everything that is booked now."""
    monkeypatch.setattr(calls, 'REOPENED_AT', int(time.time()) + 1)
    monkeypatch.setattr(calls, 'PHONE_PAUSED', False)


def ask(phone, path, body):  # noqa: F811
    headers = {'Authorization': f'Bearer {phone.key}'}
    return phone.web.get(f'/api/phone/{path}', headers=headers) if body is None else phone.web.post(f'/api/phone/{path}', headers=headers, json=body)


def tick(phone):  # noqa: F811
    answer = phone.web.post('/api/calls/tick', headers={'x-avara-cron': 'made-up-secret-' + 'x' * 20})
    assert answer.status_code == 200, answer.text
    return answer.json()


def due(phone, status, ago=0):  # noqa: F811
    call_id = phone.ring(status)
    phone.shop.run('UPDATE calls SET due_at=?, next_at=? WHERE id=?', (int(time.time()) - ago, int(time.time()) - ago, call_id))
    return call_id


def wait_for(sent, seconds=5):
    end = time.monotonic() + seconds
    while not sent and time.monotonic() < end:
        time.sleep(.05)
    return sent


def no_database(monkeypatch):
    def db():
        raise AssertionError('the database was asked')
    monkeypatch.setattr(server, 'db', db)


def token(phone, side):  # noqa: F811
    return token_of(1) if side == 'pc' else phone.key


def rest(line):
    """Everything the server still says until it closes the line."""
    said = []
    while (message := line.receive())['type'] != 'websocket.close':
        said.append(message['text'])
    return said


# ------------------------------------------------------------------ the faults are real: without the pause they are there
def test_before_the_pause_a_phone_reads_notes_with_calls_off(paired, monkeypatch):
    monkeypatch.setenv('AVARA_CALLS_ENABLED', '0')
    paired.ring('ringing')
    assert ask(paired, 'me', None).json()['ringing']['note'] == 'water'


def test_before_the_pause_a_note_is_sent_with_calls_off(paired, monkeypatch):
    monkeypatch.setenv('AVARA_CALLS_ENABLED', '0')
    due(paired, 'booked')
    assert tick(paired)['rung'] == 1
    assert 'water' in wait_for(paired.sent)[0]['body']


@pytest.mark.parametrize('side', SIDES)
def test_before_the_pause_the_relay_is_open_with_calls_off(paired, monkeypatch, side):
    monkeypatch.setenv('AVARA_CALLS_ENABLED', '0')
    with paired.web.websocket_connect(f'/api/v2/remote/{side}') as line:
        line.send_json({'token': token(paired, side)})
        assert line.receive_json() == {'t': 'ready', 'peer': False}


# ------------------------------------------------------------------ the pause
def test_the_pause_is_in_the_code_and_no_setting_ends_it(paused):
    assert SHIPPED == (None, True, True)
    assert calls.switch_on() and not calls.enabled()


def test_these_are_the_only_phone_routes():
    """A new one must be looked at before it goes live."""
    assert {r.path for r in server.app.routes if isinstance(r, WebSocketRoute)} == {'/api/v2/remote/pc', '/api/v2/remote/phone'}
    assert {r.path for r in server.app.routes if getattr(r, 'path', '').startswith('/api/phone')} == {
        '/api/phone/key', '/api/phone/remove', *('/api/phone/' + path for path, _ in ASKED)}


@pytest.mark.parametrize('path,body', ASKED)
def test_a_phone_is_refused_before_anything_is_looked_up(paused, monkeypatch, path, body):
    """So it cannot matter whose phone it is, what it says about its version, or whether the database answers."""
    heard = len(paused.heard)
    no_database(monkeypatch)
    answer = ask(paused, path, body)
    assert answer.status_code == 409 and answer.json() == {'detail': calls.PAUSED}
    assert len(paused.heard) == heard and not paused.sent


def test_the_oldest_page_is_told_to_stop_its_microphone(paused, monkeypatch):
    no_database(monkeypatch)
    assert ask(paused, 'say', {'id': 1, 'page': 1, 'audio': WORDS}).json() == {'heard': '', 'say': calls.PAUSED, 'end': True}


@pytest.mark.parametrize('side', SIDES)
@pytest.mark.parametrize('known', [True, False])
def test_the_relay_refuses_before_anything_is_looked_up(paused, monkeypatch, side, known):
    hello = {'token': token(paused, side) if known else 'f' * 64, 'v': 3, 'version': '9.9.9'}
    no_database(monkeypatch)
    with paused.web.websocket_connect(f'/api/v2/remote/{side}') as line:
        line.send_json(hello)
        assert line.receive_json() == {'t': 'refused', 'why': remote.PAUSED}
        assert line.receive()['code'] == 4001
    assert not remote.ROOMS


@pytest.mark.parametrize('side', SIDES)
@pytest.mark.parametrize('hello', ['x' * 300_000, 'not json', '[]', '{"token": 7}', None], ids=['huge', 'text', 'list', 'number', 'silent'])
def test_a_strange_or_silent_hello_gets_the_same_answer(paused, monkeypatch, side, hello):
    no_database(monkeypatch)
    if hello is None:  # the 15 seconds the server waits, shortened
        real = remote.asyncio.wait_for
        monkeypatch.setattr(remote.asyncio, 'wait_for', lambda what, seconds: real(what, seconds / 50))
    with paused.web.websocket_connect(f'/api/v2/remote/{side}') as line:
        if hello is not None:
            line.send_text(hello)
        assert line.receive_json() == {'t': 'refused', 'why': remote.PAUSED} and line.receive()['code'] == 4001
    assert not remote.ROOMS


@pytest.mark.parametrize('owner', ['another', 'nobody'])
def test_after_a_change_of_account_the_old_phone_and_the_new_owner_see_nothing(paused, owner):
    paused.ring('booked')
    paused.shop.customer(2)
    new = paused.shop.rows('SELECT id FROM users ORDER BY id DESC LIMIT 1')[0][0] if owner == 'another' else None
    paused.shop.run('UPDATE app_installations SET user_id=? WHERE id=?', (new, inst()))
    answers = [ask(paused, path, body).text for path, body in ASKED] + [paused.pc(action='status').text]
    assert not [text for text in answers if 'water' in text or 'private label' in text]
    for side in SIDES:
        with paused.web.websocket_connect(f'/api/v2/remote/{side}') as line:
            line.send_json({'token': token(paused, side)})
            assert line.receive_json()['t'] == 'refused'


def test_a_replaced_phone_cannot_remove_the_new_one(paused):
    old = paused.key
    paused.shop.run('UPDATE call_phones SET token_hash=?', (server.hashlib.sha256(b'new phone').hexdigest(),))
    assert ask(paused, 'remove', {}).status_code == 401 and paused.key == old
    assert paused.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == 1


def test_a_laptop_and_its_phone_never_meet(paused):
    with paused.web.websocket_connect('/api/v2/remote/pc') as pc, paused.web.websocket_connect('/api/v2/remote/phone') as mobile:
        pc.send_json({'token': token_of(1)})
        mobile.send_json({'token': paused.key})
        assert [line.receive_json()['t'] for line in (pc, mobile)] == ['refused', 'refused']
    assert not remote.ROOMS


@pytest.fixture
def joined(paired):
    """A laptop and its phone that were already talking."""
    with paired.web.websocket_connect('/api/v2/remote/pc') as pc:
        pc.send_json({'token': token_of(1)})
        assert pc.receive_json()['t'] == 'ready'
        with paired.web.websocket_connect('/api/v2/remote/phone') as mobile:
            mobile.send_json({'token': paired.key})
            assert mobile.receive_json() == {'t': 'ready', 'peer': True} and pc.receive_json() == {'t': 'peer', 'on': True}
            mobile.send_json({'t': 'x', 'd': 'before'})
            assert pc.receive_json() == {'t': 'x', 'd': 'before'}
            yield pc, mobile


def ended(paired, pc, mobile):
    """Both lines close, no late frame arrives, and the minutes are booked once."""
    assert not [text for line in (mobile, pc) for text in rest(line) if '"x"' in text]
    assert not remote.ROOMS
    assert paired.shop.rows('SELECT COUNT(*) FROM remote_month_sessions')[0][0] == 0


def test_a_line_that_is_open_ends_without_a_word(paired, joined, monkeypatch):
    monkeypatch.setattr(remote, 'RELAY_PAUSED', True)
    ended(paired, *joined)


@pytest.mark.parametrize('sender', SIDES)
def test_a_frame_on_its_way_is_dropped(paired, joined, monkeypatch, sender):
    pc, mobile = joined
    if sender == 'pc':
        monkeypatch.setattr(remote, 'RELAY_PAUSED', True)
        pc.send_json({'t': 'x', 'd': 'late'})
    else:  # the pause comes while the server is still checking this very frame
        real = server.db
        def db():
            monkeypatch.setattr(remote, 'RELAY_PAUSED', True)
            return real()
        monkeypatch.setattr(server, 'db', db)
        mobile.send_json({'t': 'x', 'd': 'late'})
    ended(paired, pc, mobile)


@pytest.mark.parametrize('side', SIDES)
def test_a_pause_during_the_sign_in_check_still_refuses(paired, monkeypatch, side):
    real = server.db
    def db():
        monkeypatch.setattr(remote, 'RELAY_PAUSED', True)
        return real()
    with paired.web.websocket_connect(f'/api/v2/remote/{side}') as line:
        monkeypatch.setattr(server, 'db', db)
        line.send_json({'token': token(paired, side)})
        assert line.receive_json() == {'t': 'refused', 'why': remote.PAUSED}
    assert not remote.ROOMS


# ------------------------------------------------------------------ notifications and the queue
def test_everything_waiting_is_set_aside_and_nothing_is_deleted(paused):
    waiting = [due(paused, 'booked'), due(paused, 'booked', ago=7200), due(paused, 'ringing'), due(paused, 'ringing', ago=7200), paused.ring('booked')]
    paused.shop.run('UPDATE calls SET created=1, next_at=1 WHERE id=?', (paused.id,))  # so old that the clock normally clears it away
    count = paused.shop.rows('SELECT COUNT(*) FROM calls')
    assert tick(paused) == {'rung': 0, 'missed': 0} == tick(paused)
    assert [paused.state(i) for i in waiting] == ['paused'] * 5 and paused.state() == 'answered'
    assert paused.shop.rows('SELECT COUNT(*) FROM calls') == count and not paused.sent


def test_many_clocks_at_once_send_nothing(paused):
    waiting = [due(paused, 'booked') for _ in range(5)]
    with ThreadPoolExecutor(6) as pool:
        assert list(pool.map(lambda _: tick(paused), range(12))) == [{'rung': 0, 'missed': 0}] * 12
    assert [paused.state(i) for i in waiting] == ['paused'] * 5 and not paused.sent


@pytest.mark.parametrize('clock_ran', [True, False])
def test_after_reopening_nothing_from_before_comes_back(paused, monkeypatch, clock_ran):
    """clock_ran=False: the safe fallback was live, or the clock never came during the pause."""
    old = {status: due(paused, status, ago=60) for status in ('booked', 'ringing', 'missed')} | {'later': paused.ring('booked'), 'answered': paused.id}
    paused.shop.run('UPDATE calls SET due_at=due_at+3600, next_at=next_at+3600 WHERE id=?', (old['later'],))
    if clock_ran:
        tick(paused)
    reopen(paused, monkeypatch)
    assert ask(paused, 'me', None).json() == {'ringing': None, 'booked': []}
    for call_id in old.values():
        for do in ('answer', 'now', 'snooze', 'live'):
            assert paused.act(do, call_id).status_code == 404
        assert paused.pc(action='change', id=call_id, due_at=int(time.time()) + 600).status_code == 404
    assert paused.say().status_code == 404
    assert tick(paused) == {'rung': 0, 'missed': 0}
    server.calls_ring(old['ringing']), server.calls_ring(old['missed'], True)
    assert not wait_for(paused.sent, .5)
    assert paused.shop.rows('SELECT COUNT(*) FROM calls')[0][0] == len(old)


def test_after_reopening_a_new_booking_rings(paused, monkeypatch):
    """Otherwise the silence above would prove nothing."""
    monkeypatch.setattr(calls, 'REOPENED_AT', int(time.time()) - 5)
    monkeypatch.setattr(calls, 'PHONE_PAUSED', False)
    new = due(paused, 'booked')
    assert tick(paused)['rung'] == 1 and 'water' in wait_for(paused.sent)[0]['body']
    assert paused.act('answer', new).status_code == 200


def test_without_a_moment_of_reopening_nothing_rings_at_all(paused, monkeypatch):
    monkeypatch.setattr(calls, 'PHONE_PAUSED', False)  # only this line changed, the moment forgotten
    due(paused, 'booked')
    assert tick(paused)['rung'] == 0 and not wait_for(paused.sent, .5)


@pytest.mark.parametrize('missed', [False, True])
def test_a_ring_that_was_already_started_sends_nothing(paused, missed):
    call_id = due(paused, 'ringing')
    server.calls_ring(call_id, missed)
    assert not paused.sent and paused.state(call_id) == 'ringing'


@pytest.mark.parametrize('address', [PUSH, {'fcm': 'x' * 30}, {'fcm': 'x' * 30, 'platform': 'ios'}])
def test_the_last_door_is_shut(monkeypatch, address):
    monkeypatch.setattr(calls, 'push_fcm', lambda *_a, **_k: pytest.fail('sent'))
    with pytest.raises(OSError, match='paused'):
        REAL_PUSH(address, {'title': 'AVARA', 'body': 'water', 'state': 'plain'})


# ------------------------------------------------------------------ the laptop
@pytest.mark.parametrize('body', [{'action': 'pair'}, {'action': 'test'}, {'action': 'on'}, {'action': 'plan', 'plan': 'my day', 'until': 9_999_999_999},
                                  {'action': 'book', 'note': 'water', 'due_at': 0}, {'action': 'change', 'id': 1, 'due_at': 0}])
def test_the_laptop_adds_nothing_and_says_why(paused, body):
    before = [paused.shop.rows(f'SELECT * FROM {table}') for table in ('calls', 'call_phones', 'call_pairings')]
    answer = paused.pc(**{**body, **({'due_at': int(time.time()) + 600} if 'due_at' in body else {})})
    assert answer.status_code == 409 and answer.json() == {'detail': calls.PAUSED}
    assert [paused.shop.rows(f'SELECT * FROM {table}') for table in ('calls', 'call_phones', 'call_pairings')] == before


def test_the_laptop_sees_that_there_is_a_phone_but_no_name_or_note(paused):
    paused.ring('booked')
    answer = paused.pc(action='status')
    assert 'water' not in answer.text and 'private label' not in answer.text
    assert answer.json()['phone']['label'] == 'Phone' and answer.json()['calls'] == [] and answer.json()['error'] == calls.PAUSED
    assert paused.shop.rows('SELECT label FROM call_phones')[0][0] == 'private label'  # the pairing itself is kept


def test_stopping_is_still_possible_from_the_laptop(paused):
    call_id = paused.ring('booked')
    assert paused.pc(action='cancel', id=call_id).status_code == 200 and paused.state(call_id) == 'cancelled'
    assert paused.pc(action='plan', plan='').status_code == 200
    assert paused.pc(action='off').status_code == 200 and paused.shop.rows('SELECT calls_on FROM call_phones')[0][0] == 0
    assert paused.pc(action='remove').status_code == 200 and paused.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == 0


def test_a_phone_can_still_remove_only_itself(paused):
    call_id = paused.ring('booked')
    assert ask(paused, 'remove', {}).status_code == 200
    assert paused.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == 0 and paused.state(call_id) == 'booked'
    assert ask(paused, 'remove', {}).status_code == 401


def test_a_signed_out_laptop_gets_nothing(paused):
    paused.sign_out()
    assert paused.pc(action='status').status_code == 401 and paused.pc(action='remove').status_code == 401


# ------------------------------------------------------------------ pages, and what stays as it was
def test_the_phone_page_has_no_program_and_no_microphone(paused, monkeypatch):
    no_database(monkeypatch)
    page, worker = paused.web.get('/phone'), paused.web.get('/phone-sw.js')
    assert page.status_code == worker.status_code == 200
    assert 'paused' in page.text and '<script' not in page.text and 'noindex' in page.text
    assert 'event.data' not in worker.text and "addEventListener('fetch'" not in worker.text
    assert page.headers['cache-control'] == worker.headers['cache-control'] == 'no-cache'


def test_wifi_minutes_and_the_plan_are_not_touched(paused):
    before = paused.shop.rows('SELECT * FROM entitlements')
    given = paused.web.post('/api/v2/remote/lan-usage', json={'token': token_of(1)})
    assert given.status_code == 200 and given.json()['seconds'] == 30
    assert paused.shop.rows('SELECT * FROM entitlements') == before and paused.shop.rows('SELECT COUNT(*) FROM users')[0][0] >= 1
    assert paused.shop.rows('SELECT COUNT(*) FROM app_installations WHERE id=?', (inst(),))[0][0] == 1
