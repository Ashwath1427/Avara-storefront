"""A removed phone or a signed-out computer opens nothing on the server, and an ended call stays ended.

Run from the repository root: python -m pytest storefront/security_tests/test_phone_calls.py
The page itself: node storefront/security_tests/phone_microphone.mjs
"""
import base64
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from storefront import server
from storefront.security_tests.test_pay import MIGRATIONS, PG_URL, shop, token_of  # noqa: F401  (shop is the fixture)
from storefront.security_tests.test_subscriptions import give, inst

calls = sys.modules[server.calls.__name__]
WORDS = base64.b64encode(b'made-up sound').decode()
PUSH = {'endpoint': 'https://fcm.googleapis.com/fcm/send/made-up', 'keys': {'p256dh': 'x', 'auth': 'y'}}


class Phone:
    def __init__(self, shop, monkeypatch):
        for name, value in {'AVARA_CALLS_ENABLED': '1', 'AVARA_CALLS_GROQ_KEY': 'made-up'}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.delenv('AVARA_CALLS_GEMINI_KEY', raising=False)
        monkeypatch.setattr(calls, 'PHONE_PAUSED', False)  # these tests are about calls after the pause
        monkeypatch.setattr(calls, 'REOPENED_AT', 1)
        monkeypatch.setattr(calls, 'vapid', lambda: ('a', 'b'))
        monkeypatch.setattr(calls, 'push', lambda *_a: None)
        self.heard, self.while_hearing, self.while_answering, self.says = [], lambda: None, lambda: None, 'what is new'
        self.real_transcribe, self.real_answer_turn = calls.transcribe, calls.answer_turn
        monkeypatch.setattr(calls, 'transcribe', self.transcribe)
        monkeypatch.setattr(calls, 'answer_turn', self.answer_turn)
        self.shop, self.web = shop, TestClient(server.app)
        if shop.backend == 'postgres':
            import psycopg
            with psycopg.connect(PG_URL, autocommit=True) as con:
                for file in ('20261207000011_ai_owner_computers.sql', '20261208000013_calls.sql'):
                    con.execute((MIGRATIONS / file).read_text(encoding='utf-8'))
        shop.customer()
        give(shop)
        self.key = self.pair(self.code())
        self.id = self.ring()
        assert self.act('answer').status_code == 200

    def transcribe(self, *_a):
        self.heard.append(1)
        self.while_hearing()
        return self.says

    def answer_turn(self, *_a):
        self.while_answering()
        return 'an answer'

    def pc(self, **body):
        return self.web.post('/api/v2/calls', json={'token': token_of(1), **body})

    def code(self):
        return self.pc(action='pair').json()['code']

    def pair(self, code, status=200):
        answer = self.web.post('/api/phone/pair', json={'code': code, 'subscription': PUSH})
        assert answer.status_code == status, answer.text
        return answer.json().get('token')

    def ring(self, status='ringing', ago=0):
        now = int(time.time())
        with server.db() as con:
            return con.execute('INSERT INTO calls(installation_id,subject,kind,note,tz,due_at,next_at,status,answered_at,created) VALUES '
                               "(?,1,'reminder','water',330,?,?,?,?,?) RETURNING id", (inst(), now, now + 900, status, now - ago, now)).fetchone()[0]

    def post(self, path, **body):
        return self.web.post('/api/phone/' + path, headers={'Authorization': f'Bearer {self.key}'}, json=body)

    def act(self, do, call_id=None):
        return self.post('call', id=call_id or self.id, do=do)

    def say(self, page=2, **body):
        return self.post('say', id=self.id, page=page, audio=WORDS, **body)

    def sign_out(self):
        return self.web.post('/api/v2/account/sign-out', json={'token': token_of(1)})

    def state(self, call_id=None):
        return self.shop.rows('SELECT status FROM calls WHERE id=?', (call_id or self.id,))[0][0]


@pytest.fixture
def phone(shop, monkeypatch):  # noqa: F811
    return Phone(shop, monkeypatch)


def refused(phone, status):
    """Every way in is closed and no words go to the speech service."""
    before = len(phone.heard)
    assert phone.act('live').status_code == status and phone.say().status_code == status
    assert phone.say(transcribe_only=True).status_code == status
    assert len(phone.heard) == before


def test_an_allowed_call_goes_on(phone):
    assert 0 < phone.act('live').json()['left'] <= 300
    assert phone.say().json() == {'heard': 'what is new', 'say': 'an answer', 'end': False}
    assert phone.say(transcribe_only=True).json() == {'heard': 'what is new'}


def test_sign_out_removes_the_phone_its_code_and_the_running_call(phone):
    code = phone.code()
    booked = phone.ring('booked')
    assert phone.sign_out().json() == {'ok': True}
    refused(phone, 401)
    phone.pair(code, 404)
    assert phone.pc(action='pair').status_code == 401  # and the dead computer gets no new code
    assert phone.state() == 'ended' and phone.state(booked) == 'booked'
    assert phone.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == phone.shop.rows('SELECT COUNT(*) FROM call_pairings')[0][0] == 0
    assert phone.shop.rows('SELECT state FROM entitlements')[0][0] == 'active'


def test_a_failed_removal_is_reported_repeated_and_never_opens_anything(phone, monkeypatch):
    code, real = phone.code(), calls.forget_phone
    def broken(con, *args):
        real(con, *args)
        raise RuntimeError('made-up fault')
    monkeypatch.setattr(server.calls, 'forget_phone', broken)
    assert phone.sign_out().status_code == 503  # the app keeps its sign-out and tries again
    assert phone.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == 1
    assert phone.shop.rows('SELECT token_hash FROM app_installations WHERE id=?', (inst(),))[0][0].startswith(server.SIGNED_OUT)
    refused(phone, 401)
    phone.pair(code, 404)
    monkeypatch.setattr(server.calls, 'forget_phone', real)
    assert phone.sign_out().json() == {'ok': True}
    assert phone.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == 0
    assert phone.sign_out().json() == {'ok': True}  # and once more changes nothing


@pytest.mark.parametrize('moment', ['while_hearing', 'while_answering'])
@pytest.mark.parametrize('how,status', [('sign_out', 401), ('remove', 401), ('end', 409)])
def test_nothing_is_answered_or_saved_after_the_end_came_in_between(phone, moment, how, status):
    phone.says = 'remind me in 20 minutes to call home' if moment == 'while_hearing' else 'what is new'
    change = {'sign_out': phone.sign_out, 'remove': lambda: phone.pc(action='remove'), 'end': lambda: phone.act('end')}[how]
    setattr(phone, moment, lambda: change().raise_for_status())
    assert phone.say().status_code == status
    assert phone.shop.rows('SELECT COUNT(*) FROM calls')[0][0] == 1


def test_a_reminder_said_in_time_is_saved(phone):
    phone.says = 'remind me in 20 minutes to call home'
    assert phone.say().json()['say'].startswith("Done. I'll call you")
    phone.says = 'snooze'
    assert phone.say().json()['end'] and phone.state() == 'booked'
    refused(phone, 409)


@pytest.mark.parametrize('how', ['hang up', 'goodbye', 'time is up', 'new phone', 'removed on the phone'])
def test_an_ended_call_stays_ended(phone, how):
    if how == 'hang up':
        phone.act('end').raise_for_status()
    elif how == 'goodbye':
        phone.says = 'goodbye'
        assert phone.say().json()['end']
    elif how == 'time is up':
        phone.id = phone.ring('answered', ago=301)
        assert phone.act('live').status_code == 409
        assert phone.say().json()['end'] and not phone.heard
    elif how == 'new phone':
        phone.key = phone.pair(phone.code())
    else:
        phone.post('remove').raise_for_status()
        phone.key = phone.pair(phone.code())
    assert phone.state() == 'ended'
    refused(phone, 409)
    assert phone.act('answer').status_code == phone.act('snooze').status_code == 409
    shown = [c['status'] for c in phone.pc(action='status').json()['calls'] if c['id'] == phone.id]
    assert shown == ['answered']  # what every published app already knows


def test_a_page_from_before_the_correction_is_told_to_end(phone):
    phone.act('end').raise_for_status()
    assert phone.say(page=1).json()['end'] is True
    phone.sign_out()
    answer = phone.web.post('/api/phone/say', headers={'Authorization': f'Bearer {phone.key}'}, json={'id': phone.id, 'audio': WORDS})
    assert answer.status_code == 200 and answer.json()['end'] is True and answer.json()['heard'] == '' and not phone.heard


def test_switching_calls_off_ends_running_calls_and_starts_none(phone, monkeypatch):
    monkeypatch.setenv('AVARA_CALLS_ENABLED', '0')
    refused(phone, 409)
    assert phone.say(page=1).json()['end'] is True
    assert phone.act('answer', phone.ring()).status_code == 503


def test_a_foreign_phone_or_call_opens_nothing(phone):
    other = phone.id
    phone.key = 'made-up'
    refused(phone, 401)
    assert phone.state(other) == 'answered'


def test_the_scheduler_does_not_ring_a_phone_of_a_signed_out_computer(phone, monkeypatch):
    rung = []
    monkeypatch.setattr(calls, 'push', lambda *a: rung.append(a))
    call_id = phone.ring()
    with server.db() as con:  # as if the pairing had been left behind
        con.execute('UPDATE app_installations SET token_hash=? WHERE id=?', (server.SIGNED_OUT + inst(), inst()))
    server.calls_ring(call_id)
    assert not rung and phone.state(call_id) == 'failed'


@pytest.mark.parametrize('do,status', [('pair', 404), ('answer', 401), ('snooze', 401), ('end', 401), ('goodbye', 401), ('token', 401), ('new code', 401), ('off', 401)])
def test_a_request_waits_for_a_sign_out_that_already_began(phone, monkeypatch, do, status):
    """Sign-out holds the lock, the other request arrives, sign-out finishes: the request must see the result, not the state before."""
    monkeypatch.setattr(server, 'rate_limit', lambda *_a: None)  # on SQLite the counter would wait too and hide a missing lock
    code, ringing, phone.says, answers = phone.code(), phone.ring(), 'goodbye', []
    monkeypatch.setattr(calls, 'fcm_account', lambda: {'project_id': 'made-up'})
    send = {'pair': lambda: phone.web.post('/api/phone/pair', json={'code': code, 'subscription': PUSH}),
            'answer': lambda: phone.act('answer', ringing), 'goodbye': phone.say, 'new code': lambda: phone.pc(action='pair'),
            'off': lambda: phone.pc(action='off'), 'token': lambda: phone.post('token', subscription={'fcm': 'x' * 30})}
    request = threading.Thread(target=lambda: answers.append(send.get(do, lambda: phone.act(do))().status_code))
    with server.db() as con:
        con.execute('BEGIN IMMEDIATE')
        request.start()
        request.join(1)
        assert request.is_alive(), f'did not wait: {answers}'
        con.execute('UPDATE app_installations SET token_hash=? WHERE id=?', (server.SIGNED_OUT + inst(), inst()))
        calls.forget_phone(con, inst(), int(time.time()))
    request.join(20)
    assert answers == [status]
    assert phone.shop.rows('SELECT COUNT(*) FROM call_phones')[0][0] == phone.shop.rows('SELECT COUNT(*) FROM call_pairings')[0][0] == 0
    assert phone.state() == 'ended' and phone.state(ringing) == 'ringing'


def test_calls_off_on_the_computer_ends_the_running_call(phone):
    ringing = phone.ring()
    phone.pc(action='off').raise_for_status()
    assert phone.state() == 'ended'
    refused(phone, 409)
    assert phone.act('answer', ringing).status_code == 409
    phone.pc(action='on').raise_for_status()
    refused(phone, 409)
    assert phone.act('answer', ringing).status_code == 200


def test_a_code_is_not_used_up_while_calls_are_off(phone, monkeypatch):
    code = phone.code()
    monkeypatch.setenv('AVARA_CALLS_ENABLED', '0')
    phone.pair(code, 503)
    monkeypatch.setenv('AVARA_CALLS_ENABLED', '1')
    assert phone.pair(code)


@pytest.mark.parametrize('moment', ['while_hearing', 'while_answering'])
def test_time_that_runs_out_during_an_answer_ends_it(phone, moment):
    def late():
        with server.db() as con:
            con.execute('UPDATE calls SET answered_at=answered_at-301 WHERE id=?', (phone.id,))
    setattr(phone, moment, late)
    assert phone.say().status_code == 409


@pytest.mark.parametrize('step', ['speech', 'answer'])
def test_no_further_service_gets_the_words_after_the_sign_out(phone, monkeypatch, step):
    asked = []
    monkeypatch.setattr(calls, 'keys', lambda: {'groq': 'made-up', 'gemini': 'made-up'})
    def first(*_a, **_k):
        asked.append(1)
        phone.sign_out().raise_for_status()
        raise OSError('made-up fault')
    if step == 'speech':
        monkeypatch.setattr(calls, 'transcribe', phone.real_transcribe)
        monkeypatch.setattr(calls, '_whisper', first)
        monkeypatch.setattr(calls, '_gemini_hears', first)
    else:
        monkeypatch.setattr(calls, 'answer_turn', phone.real_answer_turn)
        monkeypatch.setattr(calls.ai_chat.urllib.request, 'urlopen', first)
    assert phone.say().status_code == 401 and asked == [1]


def test_one_address_cannot_ask_without_end(phone):
    now = int(time.time())
    with server.db() as con:
        con.execute('INSERT INTO rate_limits(bucket,window_start,hits) VALUES (?,?,6000),(?,?,6000)',
                    ('phone-live:testclient', now - now % 600, 'phone-live:testclient', now - now % 600 + 600))
    assert phone.act('live').status_code == 429


def test_ringing_stops_when_another_phone_was_connected(phone, monkeypatch):
    rung, other = [], {**PUSH, 'endpoint': PUSH['endpoint'] + '-new'}
    monkeypatch.setattr(calls, 'RING_GAP', 0)
    def push(*_a):
        rung.append(1)
        phone.web.post('/api/phone/pair', json={'code': phone.code(), 'subscription': other}).raise_for_status()
    monkeypatch.setattr(calls, 'push', push)
    server.calls_ring(phone.ring())
    assert rung == [1]
