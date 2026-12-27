"""AVARA AI: the models behind /api/v2/ai/chat. Groq first, Gemini as the backup.

Nothing here touches the database, and nothing here ever logs or stores what was asked or answered:
only the provider's name and HTTP status go to the log. Keys come from Render's environment only.
"""
import json
import logging
import os
import time
import urllib.request
from urllib.error import HTTPError

logger = logging.getLogger('avara.ai')

WEEKLY = {'free': 15, 'free_week': 20, 'basic': 100, 'pro': 250, 'pro_trial': 250}   # messages a week; owners are unlimited
CALLS_PER_MESSAGE = 8       # one message may need a few model calls (plan, tool, answer)
WATCH_PER_MESSAGE = 40      # one Watch mode message covers this many checks (small, short ones)
TASK_PER_MESSAGE = 16       # screen tasks: 8 steps, each one plan and one look at the screen
WATCH_MAX_TOKENS, WATCH_MAX_CHARS = 1500, 24000
PER_MESSAGE = {'chat': CALLS_PER_MESSAGE, 'watch': WATCH_PER_MESSAGE, 'task': TASK_PER_MESSAGE}
COMING_SOON = 'AVARA AI is coming soon – use your own key or offline for now.'
WEEK = 7 * 86400
_MONDAY = 4 * 86400         # 5 Jan 1970 was a Monday
IST = 19800                 # India is UTC+5:30 all year: days and weeks start at midnight there


def enabled() -> bool:
    """The kill switch: AVARA_AI_ENABLED=1 on Render turns AVARA AI on."""
    return os.environ.get('AVARA_AI_ENABLED', '').strip().lower() in ('1', 'true', 'yes', 'on')


def beta_only() -> bool:
    """Only the owner's beta list (and unlimited accounts) may use it, until AVARA_AI_BETA=0 on Render."""
    return os.environ.get('AVARA_AI_BETA', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def groq_room(job: dict) -> int:
    """How many answer tokens fit beside this question in Groq's per-minute limit (free plan: 8,000).

    Set AVARA_AI_GROQ_TPM to the limit shown in the Groq console after upgrading. Estimate: 3.5 characters a token.
    """
    try:
        limit = int(os.environ.get('AVARA_AI_GROQ_TPM', '') or 8000)
    except ValueError:
        limit = 8000
    asked = int((len(job['prompt']) + len(job.get('system') or '')) / 3.5) + (2000 if job.get('image') else 0)
    return limit - asked - 200


def too_big(job: dict) -> bool:
    return (job.get('no_backup') or not keys()['gemini']) and groq_room(job) < 500


def gemini_key(switch: str, key: str) -> str:
    """Google's Gemini is used only while its own switch is exactly 1. A saved key alone changes nothing."""
    return os.environ.get(key, '').strip() if os.environ.get(switch, '').strip() == '1' else ''


def keys() -> dict:
    return {'groq': os.environ.get('AVARA_GROQ_KEY', '').strip(),
            'gemini': gemini_key('AVARA_AI_GEMINI', 'AVARA_GEMINI_KEY')}


def backup_sentence() -> str:
    """For the privacy page: what is true right now."""
    if not keys()['gemini']:
        return "AVARA AI does not send your requests to Google's Gemini."
    return ("<strong>When Groq is busy, your question may be sent to Google's Gemini, and Google may use it to improve its products.</strong> "
            'That includes any screen text or picture sent with the question, and people at Google may read it. Requests made after AVARA has '
            'read your Gmail, Calendar or Drive are not sent to Gemini.')


def google_data_sentence() -> str:
    return 'which uses only Groq' + (' for these requests, never its Gemini backup' if keys()['gemini'] else '')


def free_daily() -> int:
    """Model calls a day for all Free plans and free weeks together (AVARA_AI_FREE_DAILY)."""
    value = os.environ.get('AVARA_AI_FREE_DAILY', '').strip()
    return int(value) if value.isdigit() else 600


def week_start(now: int) -> int:
    return now - (now - _MONDAY + IST) % WEEK


def _model(name: str, default: str) -> str:
    return os.environ.get(name, '').strip() or default


def _groq(key: str, job: dict):
    content = job['prompt']
    if job.get('image'):
        content = [{'type': 'text', 'text': job['prompt']},
                   {'type': 'image_url', 'image_url': {'url': f"data:{job['mime']};base64,{job['image']}"}}]
    model = (_model('AVARA_AI_GROQ_VISION_MODEL', 'qwen/qwen3.8-27b') if job.get('image')
             else _model('AVARA_AI_GROQ_MODEL', 'openai/gpt-oss-120b'))
    messages = ([{'role': 'system', 'content': job['system']}] if job.get('system') else [])
    body = {'model': model, 'messages': messages + [{'role': 'user', 'content': content}],
            'max_completion_tokens': job['max_tokens'], 'temperature': 0.3, 'stream': True}
    if job.get('json'):
        body['response_format'] = {'type': 'json_object'}
    if model.startswith('openai/gpt-oss'):
        body['reasoning_effort'] = 'low'
        body['max_completion_tokens'] += 600  # its thinking counts too: a short answer must not come back empty
    room = groq_room(job)
    if room < 500:
        raise ValueError('too big for the Groq limit')
    body['max_completion_tokens'] = min(body['max_completion_tokens'], room)
    return urllib.request.Request('https://api.groq.com/openai/v1/chat/completions', data=json.dumps(body).encode(),
                                  headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                                           'User-Agent': 'AVARA-Server'}), model


def _gemini(key: str, job: dict):
    model = _model('AVARA_AI_GEMINI_MODEL', 'gemini-3.8-flash')
    parts = [{'text': job['prompt']}]
    if job.get('image'):
        parts.append({'inlineData': {'mimeType': job['mime'], 'data': job['image']}})
    body = {'contents': [{'role': 'user', 'parts': parts}],
            'generationConfig': {'maxOutputTokens': job['max_tokens'], 'temperature': 0.3}}
    if job.get('system'):
        body['systemInstruction'] = {'parts': [{'text': job['system']}]}
    if job.get('json'):
        body['generationConfig']['responseMimeType'] = 'application/json'
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse'
    # the key goes in a header, so it can never appear in a URL that gets logged
    return urllib.request.Request(url, data=json.dumps(body).encode(),
                                  headers={'x-goog-api-key': key, 'Content-Type': 'application/json'}), model


def _text(provider: str, event: dict) -> str:
    if provider == 'groq':
        return ((event.get('choices') or [{}])[0].get('delta') or {}).get('content') or ''
    parts = ((event.get('candidates') or [{}])[0].get('content') or {}).get('parts') or []
    return ''.join(part.get('text', '') for part in parts if not part.get('thought'))


def _pieces(provider: str, response, notes: dict):
    """The words of a server-sent-event stream, as they arrive. notes['cut'] is set when the length limit ended it."""
    with response:
        for line in response:
            if not line.startswith(b'data:'):
                continue
            data = line[5:].strip()
            if data == b'[DONE]':
                return
            event = json.loads(data)
            ending = (event.get('choices') or event.get('candidates') or [{}])[0]
            if str(ending.get('finish_reason') or ending.get('finishReason')).lower() in ('length', 'max_tokens'):
                notes['cut'] = True
            piece = _text(provider, event)
            if piece:
                yield piece


def start(job: dict, use: dict | None = None):
    """(provider, model, first piece, the rest, notes) from the first provider that answers, or None.

    Waiting for the first piece means a provider that fails is replaced before the app has seen anything.
    """
    for provider, build in (('groq', _groq), ('gemini', _gemini)):
        key = (use or keys())[provider]  # calls pass their own keys
        if not key or (provider == 'gemini' and job.get('no_backup')):
            continue
        job.get('still', lambda: None)()  # a phone call asks here whether it may still go on
        started = time.monotonic()
        try:
            request, model = build(key, job)
            notes: dict = {}
            pieces = _pieces(provider, urllib.request.urlopen(request, timeout=40), notes)
            first = next(pieces, None)
        except HTTPError as error:
            logger.warning('AVARA AI: %s answered %s', provider, error.code)
            continue
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning('AVARA AI: %s failed (%s after %.0fs)', provider, type(error).__name__, time.monotonic() - started)
            continue
        if first is None:
            logger.warning('AVARA AI: %s answered with nothing', provider)
            continue
        return provider, model, first, pieces, notes
    return None
