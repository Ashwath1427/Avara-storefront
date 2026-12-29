"""Google's Gemini is off unless its own switch is on, for AVARA AI and for calls separately, and the Privacy Notice says what is true."""
import io
import re
import subprocess
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from storefront import ai_chat, calls, server

NAMES = ('AVARA_GROQ_KEY', 'AVARA_GEMINI_KEY', 'AVARA_AI_GEMINI', 'AVARA_CALLS_GROQ_KEY', 'AVARA_CALLS_GEMINI_KEY', 'AVARA_CALLS_GEMINI')
JOB = {'prompt': 'x', 'system': '', 'json': False, 'image': '', 'mime': '', 'no_backup': False, 'max_tokens': 50}
OFF = "AVARA AI does not send your requests to Google's Gemini."


@pytest.fixture
def world(monkeypatch):
    """Both keys are saved and Groq is always busy. `asked` lists who was called."""
    asked = []

    def answer(request, timeout=0):
        host = request.full_url.split('/')[2]
        asked.append(host)
        if 'groq' in host:
            raise HTTPError(request.full_url, 429, 'busy', {}, io.BytesIO(b''))
        return io.BytesIO(b'data: {"candidates":[{"content":{"parts":[{"text":"hello"}]}}]}\n\n')
    monkeypatch.setattr('urllib.request.urlopen', answer)
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    for name in NAMES[0], NAMES[1], NAMES[3], NAMES[4]:
        monkeypatch.setenv(name, 'synthetic')

    def google(do):
        asked.clear()
        try:
            do()
        except (OSError, HTTPError):
            pass
        assert asked  # somebody was really called
        return any('google' in host for host in asked)
    google.set = monkeypatch.setenv
    return google


def used(world):
    return (world(lambda: ai_chat.start(JOB)), world(lambda: calls.reply('', 'x')), world(lambda: calls.transcribe('k', b'x', 'audio/webm')))


def notice():
    page = TestClient(server.app, base_url='https://testserver').get('/privacy.html').text
    assert '{{' not in page
    return page


@pytest.mark.parametrize('value', [None, '', '0', 'true', 'on', 'yes', '11'])
def test_a_saved_key_alone_never_switches_gemini_on(world, value):
    for name in ('AVARA_AI_GEMINI', 'AVARA_CALLS_GEMINI') if value is not None else ():
        world.set(name, value)
    assert used(world) == (False, False, False)
    assert OFF in notice() and "may be sent to Google's Gemini" not in notice()


def test_each_switch_turns_on_only_its_own_part_and_the_notice_follows(world):
    world.set('AVARA_AI_GEMINI', '1')
    assert used(world) == (True, False, False)
    page = notice()
    assert OFF not in page and 'your question may be sent' in page and 'recording of what you say' not in page and 'never its Gemini backup' in page
    world.set('AVARA_AI_GEMINI', '0')
    world.set('AVARA_CALLS_GEMINI', '1')
    assert used(world) == (False, True, True)
    page = notice()
    assert OFF in page and 'recording of what you say' in page and 'your question may be sent' not in page


def test_google_data_and_todays_plan_never_go_to_gemini(world):
    world.set('AVARA_AI_GEMINI', '1')
    world.set('AVARA_CALLS_GEMINI', '1')
    assert not world(lambda: ai_chat.start({**JOB, 'no_backup': True}))
    assert not world(lambda: calls.reply('Their plan is: dentist at 5.', 'x', private=True))


def test_a_switch_without_a_key_stays_off(world):
    world.set('AVARA_AI_GEMINI', '1')
    world.set('AVARA_GEMINI_KEY', ' ')
    assert not world(lambda: ai_chat.start(JOB)) and OFF in notice()


def test_switched_off_the_notice_is_word_for_word_the_approved_one(world):
    """91f0e0f is the text the responsible adult approved on 24 December 2026."""
    got = subprocess.run(['git', 'show', '91f0e0f:storefront/privacy.html'], capture_output=True, cwd=server.ROOT)
    if got.returncode:
        pytest.skip('not a git checkout')
    approved = re.sub(r'\{\{\w+\}\}', '', got.stdout.decode().replace('\r\n', '\n'))
    text = (server.ROOT / 'privacy.html').read_text(encoding='utf-8')
    text = text.replace('{{AI_BACKUP}}', ai_chat.backup_sentence()).replace('{{AI_GOOGLE_DATA}}', ai_chat.google_data_sentence())
    assert re.sub(r'\{\{\w+\}\}', '', text) == approved
