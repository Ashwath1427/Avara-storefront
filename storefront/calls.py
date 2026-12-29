"""AVARA calls you (1.3.1): internet "calls" to the user's own phone web page.

Calls have their OWN keys (Render env only), never the chat keys. Stored per call: when, kind, a short note, how it
ended and how long. Audio and words are never stored or logged. `install(app, store)` adds the routes; `store` is
server.py, whose database, rate limit and owner sign-in are reused.
"""
import base64
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

try:
    from . import ai_chat, licensing
except ImportError:
    import ai_chat
    import licensing

logger = logging.getLogger('avara.calls')

MONTHLY = {'free': 0, 'free_week': 3, 'basic': 5, 'pro': 15}  # free week is counted over the trial
LEGACY_MONTHLY = {'free_week': 3, 'basic': 20, 'pro': 60}  # accounts with no AVARA 1.3.4 computer
TESTS_A_DAY = 5               # customers; the owner's computers have no limit
MAX_SECONDS = 300
RETRY_SECONDS = 120
ATTEMPTS = 3                  # the first ring and 2 retries
RINGS, RING_GAP = 5, 6        # one "ring" is a few notifications in a row
LATE_SECONDS = 1800           # found this late (server was down): say it was missed, don't ring
KEEP_SECONDS = 30 * 86400
# the server POSTs to the address the phone gives, so only real push services are accepted
PUSH_HOSTS = ('fcm.googleapis.com', 'android.googleapis.com', 'updates.push.services.mozilla.com', '.push.apple.com',
              '.notify.windows.com')
CODE_LETTERS = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
OFF_MESSAGE = 'AVARA calls are switched off right now.'
PHONE_GONE = ("Your phone stopped accepting AVARA's notifications, so it was disconnected. "
              'Press New code in AVARA and connect the phone again.')

# Emergency pause, 29 December 2026: a phone can stay paired after the computer changed its account, and would still get its
# reminder notes, also with calls switched off. On purpose no setting ends the pause; that takes a reviewed change and a
# phone bound to its account. To reopen, write the moment of reopening here (Unix time): a call booked before it never rings,
# answers or shows again and has to be booked anew. Without that moment no call does, even if PHONE_PAUSED is changed.
REOPENED_AT = None
PHONE_PAUSED = REOPENED_AT is None
PAUSED = ('Phone calls and phone notifications are paused for now while we improve their privacy. '
          'Reminders in AVARA on your computer work as before.')

SQLITE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS call_phones (installation_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
  subscription TEXT NOT NULL, label TEXT NOT NULL, calls_on INTEGER NOT NULL DEFAULT 1, plan_text TEXT,
  plan_until INTEGER, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS call_pairings (code_hash TEXT PRIMARY KEY, installation_id TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, installation_id TEXT NOT NULL, subject INTEGER NOT NULL,
  kind TEXT NOT NULL, note TEXT NOT NULL, tz INTEGER NOT NULL, due_at INTEGER NOT NULL, next_at INTEGER NOT NULL,
  status TEXT NOT NULL, plain INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, answered_at INTEGER,
  seconds INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL);
'''


def fresh_from() -> int:
    """Only calls booked from this moment on count; while paused, none."""
    return REOPENED_AT or 2 ** 62


def switch_on() -> bool:
    return os.environ.get('AVARA_CALLS_ENABLED', '').strip().lower() in ('1', 'true', 'yes', 'on')


def pc_tasks_on() -> bool:
    """Spoken laptop tasks stay off until they are proven on a real phone."""
    return os.environ.get('AVARA_CALL_TASKS', '').strip() == '1'


def keys() -> dict:
    return {'groq': os.environ.get('AVARA_CALLS_GROQ_KEY', '').strip(),
            'gemini': ai_chat.gemini_key('AVARA_CALLS_GEMINI', 'AVARA_CALLS_GEMINI_KEY')}


def vapid() -> tuple[str, str]:
    return (os.environ.get('AVARA_VAPID_PUBLIC_KEY', '').strip(), os.environ.get('AVARA_VAPID_PRIVATE_KEY', '').strip())


def fcm_account() -> dict | None:
    """The Firebase service account (Render variable AVARA_FCM_SERVICE_ACCOUNT, the whole JSON file), or None."""
    try:
        account = json.loads(os.environ.get('AVARA_FCM_SERVICE_ACCOUNT', '') or 'null')
    except ValueError:
        logger.warning('AVARA_FCM_SERVICE_ACCOUNT is not valid JSON')
        return None
    needed = ('project_id', 'client_email', 'private_key')
    return account if isinstance(account, dict) and all(account.get(k) for k in needed) else None


def enabled() -> bool:
    """Real calls need the switch, the calls' own Groq key and a way to ring: web push keys and/or Firebase (the
    Android app). Gemini is an optional backup."""
    return bool(not PHONE_PAUSED and switch_on() and keys()['groq'] and (all(vapid()) or fcm_account()))


def can_ring(subscription: str) -> bool:
    try:
        value = json.loads(subscription or '{}')
    except ValueError:
        return False
    return bool(fcm_account()) if 'fcm' in value else all(vapid())


def backup_sentence() -> str:
    """For the privacy page: only mention Google while calls may really use it."""
    if not keys()['gemini']:
        return ''
    return (' <strong>When Groq is busy, the recording of what you say and the words of your call may be sent to Google\'s Gemini, and '
            'Google may use them to improve its products.</strong> People at Google may hear or read them. Today\'s plan is not sent to Gemini.')


_fcm_token: dict = {}


def _fcm_access(account: dict) -> str:
    """A Google access token for sending, from the service account (kept about 50 minutes)."""
    if _fcm_token.get('until', 0) > time.time():
        return _fcm_token['value']
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()
    now = int(time.time())
    claims = {'iss': account['client_email'], 'scope': 'https://www.googleapis.com/auth/firebase.messaging',
              'aud': account.get('token_uri') or 'https://oauth2.googleapis.com/token', 'iat': now, 'exp': now + 3600}
    unsigned = b64(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode()) + '.' + b64(json.dumps(claims).encode())
    key = serialization.load_pem_private_key(account['private_key'].encode(), password=None)
    assertion = unsigned + '.' + b64(key.sign(unsigned.encode(), padding.PKCS1v15(), hashes.SHA256()))
    body = urllib.parse.urlencode({'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': assertion})
    request = urllib.request.Request(claims['aud'], data=body.encode(),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
    with urllib.request.urlopen(request, timeout=15) as response:
        answer = json.load(response)
    _fcm_token.update(value=answer['access_token'], until=now + min(int(answer.get('expires_in', 3600)), 3600) - 600)
    return _fcm_token['value']


def push_fcm(token: str, payload: dict, ios: bool = False) -> None:
    """A high-priority data message to the AVARA Android app: it rings with the phone's own incoming-call screen."""
    account = fcm_account()
    if not account:
        raise OSError('Firebase is not set up on the server')
    ring = payload.get('state') == 'ring'
    message = {'message': {'token': token, 'data': {k: str(v) for k, v in payload.items()},
                           'android': {'priority': 'HIGH', 'ttl': '60s' if ring else '86400s'}}}
    if ios:
        message['message'].pop('android', None)
        message['message']['apns'] = {
            'headers': {'apns-priority': '10', 'apns-push-type': 'alert',
                        'apns-expiration': str(int(time.time()) + (60 if ring else 86400))},
            'payload': {'aps': {'alert': {'title': str(payload.get('title') or 'AVARA'),
                                        'body': str(payload.get('body') or 'AVARA call')},
                                'sound': 'default'}}
        }
    request = urllib.request.Request(
        f"https://fcm.googleapis.com/v1/projects/{account['project_id']}/messages:send", data=json.dumps(message).encode(),
        headers={'Authorization': 'Bearer ' + _fcm_access(account), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=15):
            return
    except HTTPError as error:
        try:
            reason = json.dumps(json.loads(error.read(4096)))
        except ValueError:
            reason = ''
        if error.code == 404 or 'UNREGISTERED' in reason or (error.code == 400 and 'registration token' in reason.lower()):
            raise LookupError('gone') from None
        if error.code == 401:
            _fcm_token.clear()
        raise OSError(f'Firebase answered {error.code}') from None


def push(subscription: dict, payload: dict) -> None:
    """One notification (web push, or Firebase for the Android app). Raises LookupError when the phone's address no
    longer exists."""
    if PHONE_PAUSED:  # the last door: whatever asks, nothing leaves
        raise OSError('phone notifications are paused')
    if 'fcm' in subscription:
        return push_fcm(str(subscription['fcm']), payload, ios=subscription.get('platform') == 'ios')
    from py_vapid import Vapid02
    from pywebpush import WebPushException, webpush
    contact = os.environ.get('AVARA_CONTACT_EMAIL', '').strip()
    try:
        webpush(subscription, json.dumps(payload), vapid_private_key=Vapid02.from_string(vapid()[1]),
                vapid_claims={'sub': 'mailto:' + contact if contact else 'https://avara-storefront.onrender.com'},
                ttl=60 if payload.get('state') == 'ring' else 86400, headers={'Urgency': 'high'}, timeout=15)
    except WebPushException as error:
        status = getattr(error.response, 'status_code', 0)
        if status in (404, 410):
            raise LookupError('gone') from None
        raise OSError(f'push service answered {status}') from None


def allowed_subscription(value: dict) -> bool:
    if 'fcm' in value:  # the Android app: a Firebase registration token, nothing else
        return (set(value) in ({'fcm'}, {'fcm', 'platform'}) and value.get('platform', 'android') in ('ios', 'android') and bool(fcm_account())
                and bool(re.fullmatch(r'[A-Za-z0-9_:\-]{20,4096}', str(value['fcm']))))
    url = urlsplit(str(value.get('endpoint') or ''))
    host = url.hostname or ''
    keys_given = value.get('keys') or {}
    return (url.scheme == 'https' and any(host == h or (h.startswith('.') and host.endswith(h)) for h in PUSH_HOSTS)
            and bool(keys_given.get('p256dh')) and bool(keys_given.get('auth')) and len(json.dumps(value)) < 2000)


STT_MODELS = ('whisper-large-v3', 'whisper-large-v3-turbo')  # the full model first: better with Indian English
# what Whisper writes for silence, breathing or noise; never treated as something the user said
_NOT_SPEECH = re.compile(r"(?:thank you|thanks(?: for watching)?|you|bye|okay|so|uh+|um+|hmm+|music|silence|\W*)[.!?]*", re.I)


def _whisper(key: str, model: str, audio: bytes, mime: str, hint: str) -> str:
    boundary = secrets.token_hex(16)
    name = 'say.' + {'audio/mp4': 'mp4', 'audio/ogg': 'ogg', 'audio/wav': 'wav'}.get(mime, 'webm')
    fields = (('model', model), ('response_format', 'verbose_json'), ('language', 'en'), ('temperature', '0'),
              ('prompt', hint[:400]))
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode()
             for field, value in fields]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                 f'Content-Type: {mime}\r\n\r\n'.encode() + audio + f'\r\n--{boundary}--\r\n'.encode())
    request = urllib.request.Request('https://api.groq.com/openai/v1/audio/transcriptions', data=b''.join(parts),
                                     headers={'Authorization': 'Bearer ' + key, 'User-Agent': 'AVARA-Server',
                                              'Content-Type': 'multipart/form-data; boundary=' + boundary})
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.load(response)
    segments = result.get('segments')
    if isinstance(segments, list) and segments:  # drop the parts Whisper itself thinks were not speech
        kept = [s for s in segments if not (float(s.get('no_speech_prob') or 0) > 0.6 and float(s.get('avg_logprob') or 0) < -0.7)]
        return ' '.join(str(s.get('text') or '').strip() for s in kept).strip()
    return str(result.get('text') or '').strip()


def _gemini_hears(key: str, audio: bytes, mime: str, hint: str) -> str:
    job = {'prompt': 'Write down exactly what the speaker says, in English, and nothing else. If nobody speaks, write '
                     'nothing. Context: ' + hint, 'system': '', 'max_tokens': 200, 'json': False,
           'image': base64.b64encode(audio).decode(), 'mime': mime, 'no_backup': False}
    answer = ai_chat.start(job, {'groq': '', 'gemini': key})
    if not answer:
        raise OSError('Gemini did not answer')
    _provider, _model, first, rest, _notes = answer
    return (first + ''.join(rest)).strip()


def transcribe(key: str, audio: bytes, mime: str, hint: str = '', still=lambda: None) -> str:
    """Speech to text with the calls' own keys: Whisper large, then Whisper turbo, then Gemini (if its key is set).
    Silence and noise come back as "". still() raises when the call may not go on; asked before each service."""
    chosen = os.environ.get('AVARA_CALLS_STT_MODEL', '').strip()
    models = [m for m in dict.fromkeys((chosen, *STT_MODELS)) if m]
    failure = None
    for model in models if key else ():
        still()
        try:
            text = _whisper(key, model, audio, mime, hint)
            return '' if _NOT_SPEECH.fullmatch(text) else text
        except HTTPError as error:
            failure = error
            if error.code in (400, 401, 403, 413):  # the same audio or key fails on every model
                break
        except (OSError, ValueError) as error:
            failure = error
    if keys()['gemini']:
        still()
        text = _gemini_hears(keys()['gemini'], audio, mime, hint)
        return '' if _NOT_SPEECH.fullmatch(text) else text
    raise failure or OSError('no speech-to-text key')


def reply(system: str, prompt: str, private: bool = False, still=lambda: None) -> str:
    """private: today's plan is in it, which can hold calendar entries, so only Groq may see it."""
    job = {'prompt': prompt, 'system': system, 'max_tokens': 220, 'json': False, 'image': '', 'mime': '',
           'no_backup': private, 'still': still}
    answer = ai_chat.start(job, keys())
    if not answer:
        return ''
    _provider, _model, first, rest, _notes = answer
    try:
        text = first + ''.join(rest)
    except (OSError, ValueError, KeyError, TypeError):
        text = first
    return re.sub(r'<think>.*?</think>|[*_#`]', '', text, flags=re.S).strip()[:600]


_PC_WORDS = (r"laptop|computer|pc|desktop|screen|screenshot|webcam|camera|calculator|website|presentation|chrome|browser|spotify|youtube|whatsapp|notepad|"
             r"ms word|microsoft word|excel|vs ?code|file|folder|app|application|volume|wifi|bluetooth|music|song|window|tab")
_PC_ACTIONS = (r"open|close|start|launch|run|quit|create|build|make|generate|write|shut ?down|restart|reboot|turn (?:on|off)|switch (?:on|off)|lock|"
               r"play|pause|mute|unmute|type|send|delete|install|take (?:a )?(?:photo|picture|screenshot)|show|search")


def pc_request(words: str) -> bool:
    """'open camera on my laptop', 'play music on my pc', 'shut down the computer': things only the PC can do."""
    if re.search(r"\b(?:set|change|put|turn)\b.*\b(?:volume|sound|audio)\b", words):
        return True
    if re.fullmatch(r"(?:check |show |tell me |what is |what's |how much )?(?:my |the )?battery(?: level| percentage| percent| status)?(?: on (?:my|the) (?:laptop|computer|pc))?", words):
        return True
    asked = re.search(rf"\b(?:{_PC_ACTIONS})\b", words)
    return bool(asked and (re.search(rf"\b(?:{_PC_WORDS})\b", words[asked.start():])
                           or re.search(r"\b(?:on|in) (?:my|the) (?:laptop|computer|pc|desktop)\b", words)))


def time_of(words: str, now: int, tz: int) -> int | None:
    """'at 7 pm', 'at 7 30 am', 'at 7 tomorrow', "at 7 o'clock" (punctuation already removed) -> the next such moment.
    No am/pm: whichever of the morning or evening comes first; tomorrow without am/pm means the morning."""
    found = re.search(r"\bat (\d{1,2})(?: (\d{2}))? ?(am|pm|a m|p m|o'?clock|in the morning|in the evening|at night|tonight)?\b", words)
    if not found or int(found.group(1)) > 23 or int(found.group(2) or 0) > 59:
        return None
    hour, minute, part = int(found.group(1)), int(found.group(2) or 0), (found.group(3) or '').replace(' ', '')
    local = now + tz * 60
    day = local - local % 86400 + (86400 if re.search(r'\btomorrow\b', words) else 0)
    if part in ('am', 'inthemorning') or hour >= 13 or hour == 0:
        hours = [hour % 12 if part else hour]
    elif part in ('pm', 'intheevening', 'atnight', 'tonight'):
        hours = [hour % 12 + 12]
    else:
        hours = [hour % 12] if 'tomorrow' in words else [hour % 12, hour % 12 + 12]
    for extra in (0, 86400):
        for h in hours:
            moment = day + extra + h * 3600 + minute * 60
            if moment > local:
                return moment - tz * 60
    return None


def when_said(epoch: int, now: int, tz: int) -> str:
    days = (epoch + tz * 60) // 86400 - (now + tz * 60) // 86400
    return ('tomorrow ' if days == 1 else '') + 'at ' + local_clock(epoch, tz)


def answer_turn(kind: str, note: str, tz: int, now: int, plan: str, history: list[str], heard: str, still=lambda: None) -> str:
    """The AI's reply for one turn. The plan is background, only for questions about the day."""
    today = time.strftime('%A %d %B', time.gmtime(now + tz * 60))
    plan = plan.strip()
    plan_line = ("If the user asks about their day, plan or schedule: "
                 + ("their plan for today is empty." if not plan or plan.lower().startswith('nothing') else
                    f"today's plan is: {plan}.") + " Do not mention the plan otherwise."
                 if plan else
                 'You cannot see their plan; only if they ask, say they can switch on "Let calls read today\'s plan" in AVARA.')
    system = ('You are AVARA, a friendly personal assistant, on a short voice call with the user. Answer what they '
              'just said in one or two short spoken sentences, plain words, no lists or symbols. Do not repeat earlier '
              'answers or add extra news. If you did not understand, ask them to say it again. '
              f'It is {today}, {local_clock(now, tz)} their time. This is a {kind} call{": " + note if note else ""}. '
              + plan_line + (' Computer tasks require a connected AVARA PC and explicit approval in the phone remote interface.'
                             if pc_tasks_on() else ' You cannot control their computer or phone from this call yet.'))
    lines = [line[:300] for line in history[-6:] if line.startswith(('User: ', 'AVARA: '))]
    return reply(system, '\n'.join([*lines, 'User: ' + heard]), private=bool(plan), still=still)


def local_clock(epoch: int, tz: int) -> str:
    """The user's wall clock; tz is minutes ahead of UTC, as sent by their PC."""
    return time.strftime('%I:%M %p', time.gmtime(epoch + tz * 60)).lstrip('0')


_NUMBERS = {'a': 1, 'an': 1, 'one': 1, 'two': 2, 'five': 5, 'ten': 10, 'fifteen': 15, 'twenty': 20, 'thirty': 30}


def delay_of(text: str) -> int | None:
    match = re.search(r'\b(\d{1,3}|' + '|'.join(_NUMBERS) + r')\s*(minute|min|hour|hr)s?\b', text.lower())
    if not match:
        return None
    amount = _NUMBERS.get(match.group(1)) or int(match.group(1))
    return max(60, min(amount * (3600 if match.group(2).startswith('h') else 60), 7 * 86400))


def finish_calls(con, inst: str, now: int, call_id: int | None = None):
    """Ends the running call(s) of a computer for good: an ended call takes no more words and cannot be answered again."""
    con.execute("UPDATE calls SET status='ended', seconds=CASE WHEN ?-answered_at>? THEN ? ELSE ?-answered_at END "
                "WHERE installation_id=? AND status='answered' AND answered_at>? AND (? OR id=?)",
                (now, MAX_SECONDS, MAX_SECONDS, now, inst, now - 2 * MAX_SECONDS, call_id is None, call_id or 0))


def forget_phone(con, inst: str, now: int):
    """Disconnects a computer's phone: its key, a pairing code that was not used yet, and a call that is running."""
    con.execute('DELETE FROM call_phones WHERE installation_id=?', (inst,))
    con.execute('DELETE FROM call_pairings WHERE installation_id=?', (inst,))
    finish_calls(con, inst, now)


def install(app, store):
    def database():
        con = store.db()
        if isinstance(con, sqlite3.Connection):
            con.executescript(SQLITE_SCHEMA)
        return con

    def ready(con) -> bool:
        return isinstance(con, sqlite3.Connection) or bool(con.execute(
            "SELECT to_regclass('avara_store.calls') IS NOT NULL AND to_regclass('avara_store.call_phones') IS NOT NULL "
            "AND to_regclass('avara_store.call_pairings') IS NOT NULL AND to_regclass('avara_store.ai_owner_computers') "
            'IS NOT NULL').fetchone()[0])

    @contextmanager
    def locked():
        """The lock sign-out also takes: who may do something is checked and done as one step."""
        with database() as con:
            con.execute('BEGIN IMMEDIATE')
            yield con

    def hashed(value: str) -> str:
        return store.hashlib.sha256(value.encode()).hexdigest()

    def signed_in(con, inst: str) -> bool:
        """False for a computer that was signed out: its phone opens nothing, even if its pairing was left behind."""
        return bool(con.execute('SELECT 1 FROM app_installations WHERE id=? AND token_hash NOT LIKE ?',
                                (inst, store.SIGNED_OUT + '%')).fetchone())

    def account(con, inst: str, now: int):
        """(who to count, plan label, limit or None for unlimited, count from)."""
        contact = store.customer_contact(con, inst)
        who = contact[0] if contact else store.ai_subject(inst)
        month = time.gmtime(now)
        since = int(now - (month.tm_mday - 1) * 86400 - now % 86400)
        if con.execute('SELECT 1 FROM ai_owner_computers WHERE installation_id=?', (inst,)).fetchone():
            return who, 'owner', None, since
        row = con.execute("SELECT plan_id, tier, starts_at FROM entitlements WHERE installation_id=? AND state='active' "
                          'AND expires_at>?', (inst, now)).fetchone()
        if not row:
            return who, 'none', 0, since
        label = ('free' if row[0] == store.FREE_PLAN['id'] else
                 'free_week' if row[0] == store.FREE_WEEK['id'] else row[1])
        modern = store.app_134(con, user_id=contact[0]) if contact else store.app_134(con, inst)
        return who, label, (MONTHLY if modern else LEGACY_MONTHLY).get(label, 0), int(row[2]) if label == 'free_week' else since

    def used(con, who, since) -> int:
        return con.execute("SELECT COUNT(*) FROM calls WHERE subject=? AND kind!='test' AND plain=0 AND status!='cancelled' "
                           'AND created>=?', (who, since)).fetchone()[0]

    def add(con, inst, who, kind, note, tz, due, plain, now) -> int:
        return con.execute('INSERT INTO calls(installation_id,subject,kind,note,tz,due_at,next_at,status,plain,created) '
                           "VALUES (?,?,?,?,?,?,?,'booked',?,?) RETURNING id",
                           (inst, who, kind, note[:120], tz, due, due, int(plain), now)).fetchone()[0]

    def set_status(call_id: int, status: str):
        with database() as con:
            con.execute('UPDATE calls SET status=? WHERE id=?', (status, call_id))

    def ring(call_id: int, missed: bool = False, wait: bool = False, first: int = 0):
        """Send the notifications for one call (in a background thread). wait=True (Test call): the first notification
        is sent while the PC waits and a failure is raised, so the PC can say what went wrong; the rest follow."""
        if PHONE_PAUSED:
            return
        with database() as con:
            row = con.execute('SELECT c.kind, c.note, c.plain, c.status, p.subscription, p.calls_on, c.installation_id '
                              'FROM calls c LEFT JOIN call_phones p ON p.installation_id=c.installation_id WHERE c.id=? AND c.created>=?',
                              (call_id, fresh_from())).fetchone()
            row = row if row and signed_in(con, row[6]) else None
        if not row or not row[4] or not row[5] or not can_ring(row[4]):
            if wait:
                set_status(call_id, 'failed')
                raise PermissionError('not connected or switched off')
            return set_status(call_id, 'failed') if not missed else None
        kind, note, plain, _status, subscription, _on, inst = row
        what = {'wake': 'Wake-up call', 'test': 'Test call', 'task': 'About your PC'}.get(kind, 'Reminder')
        body = f'{what}: {note}' if note else what
        plain = plain or not enabled()
        try:
            if missed:
                return push(json.loads(subscription), {'title': 'Missed call from AVARA', 'body': body, 'call': call_id,
                                                       'state': 'missed'})
            if plain:
                push(json.loads(subscription), {'title': 'AVARA', 'body': body, 'call': call_id, 'state': 'plain'})
                return set_status(call_id, 'sent')
            for number in range(first, RINGS):
                if number:
                    time.sleep(RING_GAP)
                    with database() as con:
                        state = con.execute("SELECT 1 FROM calls c JOIN call_phones p ON p.installation_id=c.installation_id WHERE c.id=? "
                                            "AND c.status='ringing' AND p.calls_on=1 AND p.subscription=?", (call_id, subscription)).fetchone()
                    if not state:
                        return
                push(json.loads(subscription), {'title': 'AVARA is calling', 'body': body, 'call': call_id, 'state': 'ring'})
                if wait:
                    return start(ring, call_id, False, False, number + 1)
        except LookupError:  # the phone removed the app or its permission
            with database() as con:
                con.execute('DELETE FROM call_phones WHERE installation_id=? AND subscription=?', (inst, subscription))
            set_status(call_id, 'failed')
            if wait:
                raise
        except (OSError, ValueError) as error:
            logger.warning('call push failed (%s)', type(error).__name__)
            if wait:
                set_status(call_id, 'failed')
                raise OSError('push failed') from None

    def start(target, *args):
        threading.Thread(target=target, args=args, daemon=True).start()

    def tick(now: int) -> dict:
        """Ring what is due. Safe to call twice: each ring is claimed by changing the row first."""
        rung, missed = [], []
        with database() as con:
            if not ready(con):
                return {'rung': 0, 'missed': 0}
            # from before or during the pause: set aside, not deleted, and never rung later
            con.execute("UPDATE calls SET status='paused' WHERE status IN ('booked','ringing') AND created<?", (fresh_from(),))
            if PHONE_PAUSED:
                return {'rung': 0, 'missed': 0}
            con.execute('DELETE FROM calls WHERE created<? AND next_at<?', (now - KEEP_SECONDS, now - KEEP_SECONDS))
            con.execute('UPDATE call_phones SET plan_text=NULL, plan_until=NULL WHERE plan_until<?', (now,))
            con.execute('DELETE FROM call_pairings WHERE expires<?', (now,))
            due = con.execute("SELECT id, status, attempts, due_at FROM calls WHERE status IN ('booked','ringing') "
                              'AND next_at<=? ORDER BY next_at LIMIT 100', (now + 30,)).fetchall()
            for call_id, status, attempts, due_at in due:
                over = attempts >= ATTEMPTS or (status == 'booked' and now - due_at > LATE_SECONDS)
                done = con.execute('UPDATE calls SET status=?, attempts=?, next_at=? WHERE id=? AND status=? AND attempts=?',
                                   ('missed' if over else 'ringing', attempts if over else attempts + 1,
                                    now + RETRY_SECONDS, call_id, status, attempts)).rowcount
                if done:
                    (missed if over else rung).append(call_id)
        for call_id in rung:
            start(ring, call_id)
        for call_id in missed:
            start(ring, call_id, True)
        return {'rung': len(rung), 'missed': len(missed)}

    class PcRequest(BaseModel):
        token: str = Field(pattern=r'^[a-f0-9]{64}$')
        action: str = Field(pattern=r'^(status|pair|book|change|cancel|test|on|off|remove|plan)$')
        id: int = 0
        kind: str = Field(default='reminder', pattern=r'^(wake|reminder|task)$')
        note: str = Field(default='', max_length=120)
        due_at: int = 0
        tz: int = Field(default=0, ge=-840, le=840)
        plan: str = Field(default='', max_length=1500)
        until: int = 0

    @app.post('/api/v2/calls')
    def pc(data: PcRequest, request: Request, response: Response):
        """Everything the AVARA app asks about calls. The licence token says which computer it is."""
        response.headers['Cache-Control'] = 'no-store'
        inst = licensing.installation_id(data.token)
        store.rate_limit(f'calls-ip:{store.client_ip(request)}', 600, 600)
        store.rate_limit(f'calls:{inst}', 200, 600)
        if data.action in ('pair', 'test'):  # counted before the lock: the counter has its own connection
            store.rate_limit(f'calls-{data.action}:{inst}', 20, 3600)
        now = int(time.time())
        with database() if data.action == 'status' else locked() as con:
            store.require_licensing(con)
            if not ready(con):
                return {'enabled': False, 'message': 'Calls are being set up on the server.'}
            if con.execute('SELECT 1 FROM app_installations WHERE id=? AND token_hash LIKE ?', (inst, store.SIGNED_OUT + '%')).fetchone():
                raise HTTPException(401, 'This AVARA was signed out. Restart AVARA and sign in again.')
            if PHONE_PAUSED and data.action not in ('off', 'remove', 'cancel') and (data.action != 'plan' or data.plan):
                if data.action != 'status':
                    raise HTTPException(409, PAUSED)
                paired = con.execute('SELECT at FROM call_phones WHERE installation_id=?', (inst,)).fetchone()
                # only that there is a phone, so that it can be removed; its name and notes may be from another account
                return {'enabled': False, 'error': PAUSED, 'message': PAUSED, 'calls': [],
                        'phone': {'label': 'Phone', 'on': False, 'since': paired[0], 'sharing_plan': False} if paired else None}
            who, plan, limit, since = account(con, inst, now)
            phone = con.execute('SELECT label, calls_on, at, plan_text IS NOT NULL FROM call_phones WHERE installation_id=?',
                                (inst,)).fetchone()
            if data.action == 'pair':
                if not enabled():
                    raise HTTPException(503, OFF_MESSAGE)
                if limit == 0 and plan != 'free':
                    raise HTTPException(402, 'Calls come with the Pro trial, Plus and Pro.')
                code = ''.join(secrets.choice(CODE_LETTERS) for _ in range(8))
                con.execute('DELETE FROM call_pairings WHERE installation_id=?', (inst,))
                con.execute('INSERT INTO call_pairings(code_hash,installation_id,expires) VALUES (?,?,?)',
                            (hashed(code), inst, now + 600))
                return {'enabled': True, 'code': code, 'expires': now + 600}
            if data.action == 'remove':
                forget_phone(con, inst, now)
                con.execute("UPDATE calls SET status='cancelled' WHERE installation_id=? AND status IN ('booked','ringing')", (inst,))
                return {'enabled': enabled(), 'message': 'Phone removed.'}
            if data.action in ('on', 'off'):
                con.execute('UPDATE call_phones SET calls_on=? WHERE installation_id=?', (int(data.action == 'on'), inst))
                if data.action == 'off':
                    finish_calls(con, inst, now)
                return {'enabled': enabled()}
            if data.action == 'plan':  # empty text = stop sharing it
                until = min(max(data.until, now), now + 36 * 3600)
                con.execute('UPDATE call_phones SET plan_text=?, plan_until=? WHERE installation_id=?',
                            (data.plan or None, until if data.plan else None, inst))
                return {'enabled': enabled()}
            if data.action == 'cancel':
                con.execute("UPDATE calls SET status='cancelled' WHERE id=? AND installation_id=? "
                            "AND status IN ('booked','ringing')", (data.id, inst))
                return {'enabled': enabled(), 'message': 'Call cancelled.'}
            if data.action in ('book', 'change', 'test'):
                if not phone:
                    raise HTTPException(409, 'Connect your phone first: open Phone in AVARA.')
                due = now if data.action == 'test' else data.due_at
                if not now - 60 <= due <= now + 31 * 86400:
                    raise HTTPException(422, 'Choose a time in the next 31 days.')
            if data.action == 'change':
                changed = con.execute("UPDATE calls SET due_at=?, next_at=?, status='booked', attempts=0 WHERE id=? "
                                      "AND installation_id=? AND status IN ('booked','ringing') AND created>=?",
                                      (due, due, data.id, inst, fresh_from())).rowcount
                if not changed:
                    raise HTTPException(404, 'That call is no longer booked.')
                return {'enabled': enabled(), 'id': data.id, 'message': 'Time changed.'}
            if data.action == 'book':
                if limit == 0:
                    raise HTTPException(402, 'Calls come with the Pro trial, Plus and Pro.')
                waiting = con.execute("SELECT COUNT(*) FROM calls WHERE installation_id=? AND status='booked'", (inst,)).fetchone()[0]
                if waiting >= 20:
                    raise HTTPException(429, 'You already have 20 calls booked. Cancel one first.')
                plain = not enabled() or (limit is not None and used(con, who, since) >= limit)
                call_id = add(con, inst, who, data.kind, data.note, data.tz, due, plain, now)
                why = OFF_MESSAGE if not enabled() else "You've used your calls for now."
                booked = {'enabled': enabled(), 'id': call_id, 'plain': plain, 'now': due <= now + 30,
                          'message': why + " I'll send your phone a notification instead." if plain else ''}
            elif data.action == 'test':
                if limit == 0:
                    raise HTTPException(402, 'Phone calls require Plus or Pro.')
                if not enabled():
                    raise HTTPException(503, OFF_MESSAGE)
                tests = con.execute("SELECT COUNT(*) FROM calls WHERE installation_id=? AND kind='test' AND created>?",
                                    (inst, now - 86400)).fetchone()[0]
                if limit is not None and tests >= TESTS_A_DAY:
                    raise HTTPException(429, f"You've used today's {TESTS_A_DAY} test calls. Book one instead, "
                                             'for example "call me in 2 minutes".')
                if not phone[1]:
                    raise HTTPException(409, 'Calls are switched off for this phone. Turn on "Calls and notifications" first.')
                call_id = add(con, inst, who, 'test', '', data.tz, now, False, now)
                # claimed here, so the scheduler never rings it a second time
                con.execute("UPDATE calls SET status='ringing', attempts=1, next_at=? WHERE id=?", (now + RETRY_SECONDS, call_id))
                booked = {'enabled': True, 'id': call_id, 'now': False, 'message': 'Calling your phone now.'}
            else:  # status
                rows = con.execute("SELECT id, kind, note, due_at, status, plain FROM calls WHERE installation_id=? "
                                   "AND (status IN ('booked','ringing') OR due_at>?) ORDER BY due_at DESC LIMIT 20",
                                   (inst, now - 86400)).fetchall()
                return {'enabled': enabled(), 'plan': plan, 'limit': limit, 'used': used(con, who, since),
                        'phone': {'label': phone[0], 'on': bool(phone[1]), 'since': phone[2], 'sharing_plan': bool(phone[3])}
                        if phone else None,
                        # the apps know 'answered', not 'ended'
                        'calls': [{'id': r[0], 'kind': r[1], 'note': r[2], 'due_at': r[3], 'status': 'answered' if r[4] == 'ended' else r[4], 'plain': bool(r[5])}
                                  for r in rows]}
        if data.action == 'test':
            try:
                ring(booked['id'], wait=True)
            except LookupError:
                raise HTTPException(410, PHONE_GONE) from None
            except PermissionError:
                raise HTTPException(409, 'Connect your phone first: open Phone in AVARA.') from None
            except OSError:
                raise HTTPException(502, "Your phone's notification service didn't answer. Try again in a minute.") from None
        if booked['now']:
            tick(now)
        return booked

    # ---------------------------------------------------------------- the phone page
    def stop_if_paused():
        """Before anything is looked up. 409 is what the phone pages already take as "stop, microphone off"."""
        if PHONE_PAUSED:
            raise HTTPException(409, PAUSED)

    def page_file(name: str, media: str):
        return FileResponse(store.ROOT / name, media_type=media, headers={'Cache-Control': 'no-cache'})

    @app.get('/phone')
    def phone_page():
        return page_file('phone-paused.html' if PHONE_PAUSED else 'phone.html', 'text/html')

    @app.get('/phone-sw.js')
    def phone_worker():
        return page_file('phone-paused-sw.js' if PHONE_PAUSED else 'phone-sw.js', 'text/javascript')

    @app.get('/phone-icon.png')
    def phone_icon():
        return page_file('phone-icon.png', 'image/png')

    @app.get('/phone.webmanifest')
    def phone_manifest():
        # no start_url on purpose: "Add to Home Screen" then keeps the page's own address, with its pairing code
        icon = {'src': '/phone-icon.png', 'sizes': '192x192', 'type': 'image/png'}
        return Response(json.dumps({'name': 'AVARA', 'short_name': 'AVARA', 'display': 'standalone',
                                    'background_color': '#000000', 'theme_color': '#000000', 'icons': [icon]}),
                        media_type='application/manifest+json')

    @app.get('/api/phone/key')
    def phone_key():
        return {'key': vapid()[0], 'enabled': enabled()}

    class PairRequest(BaseModel):
        code: str = Field(min_length=8, max_length=12)
        subscription: dict
        label: str = Field(default='Phone', max_length=40)

    @app.post('/api/phone/pair')
    def phone_pair(data: PairRequest, request: Request):
        stop_if_paused()
        store.rate_limit(f'phone-pair:{store.client_ip(request)}', 6, 60)  # a few tries a minute; real visitor address
        store.rate_limit(f'phone-pair-hour:{store.client_ip(request)}', 30, 3600)
        if not allowed_subscription(data.subscription):
            if 'fcm' in data.subscription:
                raise HTTPException(422, 'Calls through the AVARA app are not switched on yet. Use the web page for now.')
            raise HTTPException(422, "This browser's notifications can't be used. Try Chrome on Android or Safari on iPhone.")
        if not enabled():  # the code stays unused
            raise HTTPException(503, OFF_MESSAGE)
        token, now = secrets.token_hex(32), int(time.time())
        with locked() as con:
            row = con.execute('DELETE FROM call_pairings WHERE code_hash=? AND expires>? RETURNING installation_id',
                              (hashed(re.sub(r'[^A-Z0-9]', '', data.code.upper())), now)).fetchone()
            if not row or not signed_in(con, row[0]):
                raise HTTPException(404, 'That code has expired. Press "New code" in AVARA and try again.')
            finish_calls(con, row[0], now)  # a call of the phone that was connected before
            con.execute('INSERT INTO call_phones(installation_id,token_hash,subscription,label,at) VALUES (?,?,?,?,?) '
                        'ON CONFLICT(installation_id) DO UPDATE SET token_hash=excluded.token_hash, '
                        'subscription=excluded.subscription, label=excluded.label, calls_on=1, at=excluded.at',
                        (row[0], hashed(token), json.dumps(data.subscription), data.label, now))
        return {'token': token}

    def phone_of(con, request: Request) -> str:
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        row = con.execute('SELECT installation_id FROM call_phones WHERE token_hash=?', (hashed(token),)).fetchone()
        if not row or not signed_in(con, row[0]):
            raise HTTPException(401, 'This phone is no longer connected. Scan a new code in AVARA.')
        return row[0]

    def call_of(con, inst: str, call_id: int):
        row = con.execute('SELECT kind, note, tz, status, subject, answered_at, plain FROM calls WHERE id=? AND installation_id=? AND created>=?',
                          (call_id, inst, fresh_from())).fetchone()
        if not row:
            raise HTTPException(404, 'That call is gone.')
        return row

    @app.get('/api/phone/me')
    def phone_me(request: Request, response: Response):
        stop_if_paused()
        response.headers['Cache-Control'] = 'no-store'
        now = int(time.time())
        with database() as con:
            inst = phone_of(con, request)
            ringing = con.execute("SELECT id, kind, note FROM calls WHERE installation_id=? AND status='ringing' "
                                  'AND created>=? ORDER BY due_at DESC LIMIT 1', (inst, fresh_from())).fetchone()
            booked = con.execute("SELECT kind, note, due_at FROM calls WHERE installation_id=? AND status='booked' "
                                 'AND due_at>? AND created>=? ORDER BY due_at LIMIT 5', (inst, now, fresh_from())).fetchall()
        return {'ringing': {'id': ringing[0], 'kind': ringing[1], 'note': ringing[2]} if ringing else None,
                'booked': [{'kind': r[0], 'note': r[1], 'due_at': r[2]} for r in booked]}

    @app.post('/api/phone/remove')
    def phone_remove(request: Request):
        with locked() as con:
            forget_phone(con, phone_of(con, request), int(time.time()))
        return {'message': 'Removed.'}

    class TokenUpdate(BaseModel):
        subscription: dict

    @app.post('/api/phone/token')
    def phone_token(data: TokenUpdate, request: Request):
        """The Android app got a new Firebase token: ring that one from now on."""
        stop_if_paused()
        if 'fcm' not in data.subscription or not allowed_subscription(data.subscription):
            raise HTTPException(422, "That app token can't be used.")
        with locked() as con:
            inst = phone_of(con, request)
            con.execute('UPDATE call_phones SET subscription=? WHERE installation_id=?', (json.dumps(data.subscription), inst))
        return {'ok': True}

    class CallAct(BaseModel):
        id: int
        do: str = Field(pattern=r'^(answer|decline|end|snooze|now|live)$')
        seconds: int = Field(default=0, ge=0, le=3600)

    def switched_on(con, inst: str) -> bool:
        return bool(con.execute('SELECT 1 FROM call_phones WHERE installation_id=? AND calls_on=1', (inst,)).fetchone())

    def running(con, request: Request, call_id: int, late: bool = False):
        """The phone's own call while it may go on. Raises when the phone was removed, the computer signed out, the call
        ended, its time is up (unless late) or calls were switched off. Asked again after every wait and before every
        service: words must not be used after that. What a service already received cannot be taken back."""
        inst = phone_of(con, request)
        row = call_of(con, inst, call_id)
        if not enabled() or not switched_on(con, inst):
            raise HTTPException(409, OFF_MESSAGE)
        if row[3] != 'answered' or (not late and time.time() - row[5] >= MAX_SECONDS):
            raise HTTPException(409, 'This call has ended.')
        return inst, row

    @app.post('/api/phone/call')
    def phone_call(data: CallAct, request: Request):
        stop_if_paused()
        now = int(time.time())
        if data.do == 'live':  # the page asks every 1.5 s while its microphone may be used: room for 15 calls at once behind one address
            store.rate_limit(f'phone-live:{store.client_ip(request)}', 6000, 600)
            with database() as con:
                return {'left': max(1, MAX_SECONDS - (now - running(con, request, data.id)[1][5]))}
        store.rate_limit(f'phone-ip:{store.client_ip(request)}', 600, 600)
        with locked() as con:
            inst = phone_of(con, request)
            kind, note, tz, status, _who, answered_at, _plain = call_of(con, inst, data.id)
            if data.do == 'decline':
                con.execute("UPDATE calls SET status='declined' WHERE id=? AND status IN ('booked','ringing')", (data.id,))
                return {'message': 'Declined.'}
            if data.do == 'end':
                finish_calls(con, inst, now, data.id)
                return {'message': 'Ended.'}
            if data.do == 'snooze':
                if status not in ('ringing', 'missed', 'answered') or (status == 'answered' and now - answered_at >= MAX_SECONDS):
                    raise HTTPException(409, 'That call can no longer be snoozed.')
                con.execute("UPDATE calls SET status='booked', attempts=0, due_at=?, next_at=? WHERE id=?",
                            (now + 600, now + 600, data.id))
                return {'message': f'I will call again at {local_clock(now + 600, tz)}.'}
            if status not in ('booked', 'ringing', 'missed'):
                raise HTTPException(409, 'That call has already ended.')
            if not enabled():
                raise HTTPException(503, OFF_MESSAGE)
            if not switched_on(con, inst):
                raise HTTPException(409, OFF_MESSAGE)
            con.execute("UPDATE calls SET status='answered', answered_at=? WHERE id=?", (now, data.id))
        hour = time.gmtime(now + tz * 60).tm_hour
        greeting = {'wake': f"Good {'morning' if hour < 12 else 'afternoon' if hour < 17 else 'evening'}! It's {local_clock(now, tz)}. This is your wake-up call.",
                    'task': f'Your PC has news: {note or "your task is finished"}.',
                    'test': 'This is your AVARA test call. Say something, or say goodbye.'}.get(
                        kind, f'Hi! Reminding you: {note}.' if note else 'Hi! This is the reminder you asked for.')
        return {'say': greeting, 'seconds_left': MAX_SECONDS, 'tasks': pc_tasks_on()}

    class Said(BaseModel):
        id: int
        audio: str = Field(default='', max_length=2_000_000, pattern=r'^[A-Za-z0-9+/=]*$')
        mime: str = Field(default='audio/webm', pattern=r'^audio/(webm|mp4|ogg|wav)$')
        text: str = Field(default='', max_length=300)
        history: list[str] = Field(default_factory=list, max_length=6)
        transcribe_only: bool = False
        page: int = 1

    @app.post('/api/phone/say')
    def phone_say(data: Said, request: Request):
        try:
            return turn(data, request)
        except HTTPException as error:
            if data.page < 2 and error.status_code in (401, 404, 409):
                # A phone page opened before this correction keeps listening after a refusal. Only "end" stops its microphone.
                return {'heard': '', 'say': error.detail, 'end': True}
            raise

    def turn(data: Said, request: Request):
        """One turn of the conversation. Nothing here is stored or logged."""
        stop_if_paused()
        now = int(time.time())
        with database() as con:
            inst, (kind, note, tz, _status, who, answered_at, _plain) = running(con, request, data.id, late=True)
            plan = con.execute('SELECT plan_text FROM call_phones WHERE installation_id=? AND plan_until>?', (inst, now)).fetchone()
        if now - answered_at >= MAX_SECONDS:
            with database() as con:
                finish_calls(con, inst, now, data.id)
            return {'heard': '', 'say': 'Our five minutes are up. Bye!', 'end': True}
        store.rate_limit(f'phone-say:{data.id}', 40, 3600)

        def still():
            with database() as con:
                running(con, request, data.id)
        heard = data.text.strip()
        if data.audio:
            hint = ("A phone call with AVARA, a personal assistant, in Indian English. "
                    f"{'About: ' + note + '. ' if note else ''}The user may say: remind me, call me back, snooze, goodbye.")
            try:
                heard = transcribe(keys()['groq'], base64.b64decode(data.audio), data.mime, hint, still)
            except HTTPError as error:
                logger.warning('call speech-to-text answered %s', error.code)
                raise HTTPException(503, "I couldn't hear that. Try again.") from None
            except (OSError, ValueError):
                raise HTTPException(503, "I couldn't hear that. Try again.") from None
            still()
        if data.transcribe_only:
            return {'heard': heard}
        words = re.sub(r"[^a-z0-9' ]+", ' ', heard.lower()).strip()
        if not words:
            return {'heard': '', 'say': '', 'end': False}
        if re.fullmatch(r"(?:ok(?:ay)? )?(?:good ?bye|bye(?: bye)?|hang up|end (?:the )?call|that'?s all|stop)(?: avara| thanks)?", words):
            with locked() as con:
                running(con, request, data.id)
                finish_calls(con, inst, int(time.time()), data.id)
            return {'heard': heard, 'say': 'Bye!', 'end': True}
        if 'snooze' in words:
            later = now + (delay_of(words) or 600)
            with locked() as con:
                running(con, request, data.id)
                con.execute("UPDATE calls SET status='booked', attempts=0, due_at=?, next_at=? WHERE id=?", (later, later, data.id))
            return {'heard': heard, 'say': f"Okay, I'll call again at {local_clock(later, tz)}.", 'end': True}
        remind = re.search(r'\b(?:remind me|call me(?: back| again)?|wake me(?: up)?)\b(.*)', words)
        if remind and (due := (now + delay if (delay := delay_of(remind.group(1))) else time_of(remind.group(1), now, tz))):
            about = re.search(r'\b(?:to|about) (.+)$', remind.group(1))
            what = re.sub(r"\s*\b(?:in \S+ (?:minute|min|hour|hr)s?|at \d.*|tomorrow|tonight|today)\b.*$", '',
                          about.group(1)).strip() if about else ''
            kind_now = 'wake' if remind.group(0).startswith('wake') else 'reminder'
            with locked() as con:
                running(con, request, data.id)
                limit, since = account(con, inst, now)[2:]
                plain = limit is not None and used(con, who, since) >= limit
                add(con, inst, who, kind_now, what or note, tz, due, plain, now)
            how = 'send you a notification' if plain else 'call you'
            return {'heard': heard, 'say': f"Done. I'll {how} {when_said(due, now, tz)}.", 'end': False}
        offer = re.search(r"Shall I remind you in 10 minutes to (.+?)\?$", (data.history or [''])[-1])
        if offer and re.match(r"(?:yes|yeah|yep|ya|haan|ha|sure|ok(?:ay)?|please|do it|go ahead)\b", words):
            with locked() as con:
                running(con, request, data.id)
                limit, since = account(con, inst, now)[2:]
                plain = limit is not None and used(con, who, since) >= limit
                add(con, inst, who, 'reminder', offer.group(1)[:120], tz, now + 600, plain, now)
            how = 'send you a notification' if plain else 'call you'
            return {'heard': heard, 'say': f"Done. I'll {how} at {local_clock(now + 600, tz)} about it.", 'end': False}
        if pc_request(words):
            if pc_tasks_on():
                return {'heard': heard, 'end': False, 'pc_task': heard[:1000], 'say': ''}
            task = re.sub(r"^(?:(?:hey |ok )?avara |please |can you |could you |will you )+|\b(?:please|for me)\b", '',
                          words).strip() or 'do that'
            return {'heard': heard, 'end': False,
                    'say': f"I can't control your computer from a call yet; that's coming soon. "
                           f"Shall I remind you in 10 minutes to {task}?"}
        said = answer_turn(kind, note, tz, now, plan[0] if plan else '', data.history, heard, still)
        still()
        return {'heard': heard, 'say': said or "Sorry, I'm busy right now. Try again in a moment.", 'end': False}

    # ---------------------------------------------------------------- scheduler and owner page
    @app.post('/api/calls/tick')
    def calls_tick(request: Request):
        """Called every minute (only when something is due) by the database's scheduled job."""
        secret = os.environ.get('AVARA_CALLS_CRON_SECRET', '').strip()
        if len(secret) < 20 or not secrets.compare_digest(request.headers.get('x-avara-cron', '').encode(), secret.encode()):
            store.rate_limit(f'calls-tick-bad:{store.client_ip(request)}', 10, 900)
            raise HTTPException(403, 'No.')
        return tick(int(time.time()))

    @app.get('/api/owner/calls')
    def owner_calls(request: Request, response: Response):
        """Owner page › Calls: counts only. Never notes, names or words."""
        store.owner_session(request)
        response.headers['Cache-Control'] = 'no-store'
        now = int(time.time())
        result = {'enabled': enabled(), 'switch': switch_on(), 'groq': bool(keys()['groq']), 'gemini': bool(keys()['gemini']), 'gemini_saved': bool(os.environ.get('AVARA_CALLS_GEMINI_KEY', '').strip()),
                  'push': all(vapid()), 'android': bool(fcm_account()), 'scheduler': bool(os.environ.get('AVARA_CALLS_CRON_SECRET')), 'limits': MONTHLY,
                  'ready': False, 'phones': 0, 'waiting': 0, 'days': []}
        with database() as con:
            if not ready(con):
                return result
            result['phones'] = con.execute('SELECT COUNT(*) FROM call_phones').fetchone()[0]
            result['waiting'] = con.execute("SELECT COUNT(*) FROM calls WHERE status='booked'").fetchone()[0]
            rows = con.execute('SELECT due_at, status, seconds FROM calls WHERE due_at BETWEEN ? AND ?',
                               (now - 14 * 86400, now)).fetchall()
        days: dict = {}
        for due_at, status, seconds in rows:
            day = days.setdefault(time.strftime('%Y-%m-%d', time.gmtime(due_at)),
                                  {'calls': 0, 'answered': 0, 'missed': 0, 'failed': 0, 'seconds': 0})
            day['calls'] += 1
            day['seconds'] += seconds
            status = 'answered' if status == 'ended' else status
            if status in ('answered', 'missed', 'failed'):
                day[status] += 1
        result.update(ready=True, days=[{'day': d, **v, 'minutes': round(v['seconds'] / 60, 1)} for d, v in sorted(days.items(), reverse=True)])
        return result

    return tick, ring
