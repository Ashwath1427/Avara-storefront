"""The customer mobile app at /app/ (Android and iPhone): who is signed in, their plan and allowance, and AI chat.

It signs in with the same AVARA account and uses the plan on that account's computer, so phone messages count against the
same weekly allowance. Calls and phone remote keep their own pages and pairing (/phone): signing in here never gives
control of a computer.
"""
import hashlib
import secrets
import time

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

try:
    from . import ai_chat, licensing, live_facts
except ImportError:
    import ai_chat
    import licensing
    import live_facts

KEEP_SIGNED_IN = 60 * 86400     # since the app was last opened
RENEW_EVERY = 86400

SYSTEM = ('You are AVARA, a friendly personal assistant, answering in the AVARA app on the user\'s phone. Answer directly and '
          'briefly, in plain text without tables. Never invent facts, people, numbers or links; say so when you are not sure. '
          'From here you cannot see or control their computer, calendar, reminders or files; if they ask for that, say it is done '
          'in AVARA on their computer, or in the Remote tab. Today is {today}. The user\'s name is {name}.')


class AppMessage(BaseModel):
    turn: str = Field(pattern=r'^[a-f0-9]{32}$')
    message: str = Field(min_length=1, max_length=4000)
    history: list[str] = Field(default_factory=list, max_length=12)   # "User: ..." / "AVARA: ...", oldest first


def plan_of(con, user_id: int, now: int):
    """The computer whose plan this account uses: a running plan first, then paid before free, then the latest expiry."""
    return con.execute(
        "SELECT i.id, e.plan_id, p.name, e.state, e.expires_at, i.platform, i.app_version "
        "FROM app_installations i JOIN entitlements e ON e.installation_id=i.id JOIN plans p ON p.id=e.plan_id "
        "WHERE i.user_id=? AND e.state IN ('active','paused') "
        "ORDER BY CASE WHEN e.state='active' AND e.expires_at>? THEN 0 WHEN e.state='paused' THEN 1 ELSE 2 END, "
        "CASE WHEN e.plan_id IN ('free','pro_trial','free_week') THEN 1 ELSE 0 END, e.expires_at DESC LIMIT 1",
        (user_id, now)).fetchone()


def allowance(store, con, inst_id: str, now: int) -> dict:
    if not ai_chat.enabled() or not store.ai_ready(con):
        return {'on': False, 'why': 'AVARA AI is not switched on right now.'}
    who = store.ai_account(con, inst_id, now)
    if who[1] == 'soon':
        return {'on': False, 'why': 'AVARA AI is coming soon for your account.'}
    used, device = store.ai_used(con, who[0], who[3]), store._ai_shared(con, who, now)
    if device:
        used = max(used, store.shared_free.used(con, device, 'ai', who[3]))
    return {'on': who[2] != 0, 'why': '' if who[2] != 0 else 'Your plan is not active.', 'used': used, 'limit': who[2]}


def dashboard(store, con, user_id: int, name: str, now: int) -> dict:
    result = {'id': user_id, 'name': name, 'confirm': store.email_unconfirmed(con, user_id), 'plan': None, 'computer': None,
              'pending': None, 'ai': {'on': False, 'why': 'Sign in to AVARA on your computer first, then choose a plan there.'}}
    if not store.licensing_ready(con):
        return result
    found = plan_of(con, user_id, now)
    if found:
        inst, plan_id, plan, state, expires, platform, version = found
        running = state == 'active' and expires > now
        result['plan'] = {'id': plan_id, 'name': licensing.plan_label(plan), 'expires': expires,
                          'state': 'expired' if state == 'active' and not running else state}
        result['computer'] = {'platform': platform, 'version': version}
        result['ai'] = allowance(store, con, inst, now) if running else {'on': False, 'why': 'Your plan is not active.'}
    waiting = con.execute(
        "SELECT p.name, o.price_inr FROM license_orders o JOIN activation_codes c ON c.code_hash=o.code_hash "
        "JOIN plans p ON p.id=o.plan_id JOIN app_installations i ON i.id=o.installation_id "
        "WHERE i.user_id=? AND o.status='pending' AND c.expires_at>? ORDER BY o.id DESC LIMIT 1", (user_id, now)).fetchone()
    if waiting:
        result['pending'] = {'name': licensing.plan_label(waiting[0]), 'price_inr': waiting[1]}
    return result


def chat(store, user_id: int, name: str, data: AppMessage, request: Request):
    """One message. Nothing here is stored or logged; the answer comes in the same lines as /api/v2/ai/chat."""
    store.rate_limit(f'app-chat:{user_id}', 60, 600)
    now = int(time.time())
    with store.db() as con:
        store.require_licensing(con)
        if store.email_unconfirmed(con, user_id):
            raise HTTPException(403, store.CONFIRM_FIRST)
        found = plan_of(con, user_id, now)
    if not found or found[3] != 'active' or found[4] <= now:
        raise HTTPException(402, 'AVARA AI needs an active AVARA plan. Open AVARA on your computer and choose one.')
    said = data.message.strip()
    if not said:
        raise HTTPException(422, 'Type a message first.')
    lines = [line[:1500] for line in data.history if line.startswith(('User: ', 'AVARA: '))]
    prompt = '\n'.join(lines) + f'\n\nThe user now says: {said}\n\nReply to the user directly.'
    job = store.AiChatRequest(token=secrets.token_hex(32), turn=data.turn, max_tokens=900, prompt=prompt,
                              system=SYSTEM.format(today=live_facts.day(now), name=' '.join(name.split())[:40]))
    return store.ai_answer(found[0], job, request, links=True)


def install(app: FastAPI, store) -> None:
    @app.get('/api/app/home')
    def app_home(request: Request, response: Response):
        response.headers['Cache-Control'] = 'no-store'
        user_id, name, _email = store.session(request)
        now, token = int(time.time()), request.cookies.get('avara_store_session', '')
        with store.db() as con:
            # opening the app keeps this phone signed in; a session that ended or was signed out never comes back
            renewed = con.execute('UPDATE sessions SET expires=? WHERE token_hash=? AND expires>? AND expires<?',
                                  (now + KEEP_SIGNED_IN, hashlib.sha256(token.encode()).hexdigest(), now,
                                   now + KEEP_SIGNED_IN - RENEW_EVERY)).rowcount
            result = dashboard(store, con, user_id, name, now)
        if renewed:
            response.set_cookie('avara_store_session', token, httponly=True, secure=store.cookie_secure(), samesite='strict',
                                max_age=KEEP_SIGNED_IN)
        return result

    @app.post('/api/app/sign-out-others')
    def app_sign_out_others(request: Request):
        """A lost phone: end every other website and phone sign-in of this account."""
        user_id, _, _ = store.session(request)
        digest = hashlib.sha256(request.cookies.get('avara_store_session', '').encode()).hexdigest()
        with store.db() as con:
            ended = con.execute('DELETE FROM sessions WHERE user_id=? AND token_hash<>?', (user_id, digest)).rowcount
        return {'ended': ended}

    @app.post('/api/app/chat')
    def app_chat(data: AppMessage, request: Request):
        user_id, name, _email = store.session(request)
        return chat(store, user_id, name, data, request)
