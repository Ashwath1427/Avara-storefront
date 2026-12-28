"""28 December 2026: four first requests each calculated the signing key (128 MB) at the same time and the 512 MB server was stopped."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from storefront import licensing, server


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(server, '_signing_cache', {})
    monkeypatch.setenv('AVARA_TICKET_SIGNING_KEY', 'made up for this test')
    return monkeypatch


def ask_at_once(n=8):
    start = threading.Barrier(n)

    def ask(_):
        start.wait()
        try:
            return server.signing_key()
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(ask, range(n)))


def test_first_requests_at_once_calculate_the_key_only_once(fresh):
    calls, key = [], object()
    fresh.setattr(licensing, 'load_private_key', lambda text: (calls.append(text), time.sleep(.2), key)[2])
    assert ask_at_once() == [key] * 8 and len(calls) == 1


def test_a_wrong_key_still_answers_everyone_and_never_blocks(fresh):
    running, most = [], []

    def broken(text):
        running.append(1); most.append(len(running)); time.sleep(.02); running.pop()
        raise ValueError
    fresh.setattr(licensing, 'load_private_key', broken)
    assert ask_at_once() == [503] * 8 and max(most) == 1
