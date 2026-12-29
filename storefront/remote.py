"""Phone remote control (1.3.2 Part E): the website passes messages between one PC and its own paired phone.

Both sides dial out to the website over a WebSocket. Everything they send each other is encrypted end to end with a
key the PC made and gave the phone in the QR code's #fragment, which browsers never send to a server: this relay only
sees noise, keeps nothing, and only joins a phone to the PC it was paired with (call_phones)."""
import asyncio
import calendar
import hashlib
import json
import logging
import secrets
import sqlite3
import time

from fastapi import HTTPException, Request, Response, WebSocket, WebSocketDisconnect

logger = logging.getLogger('avara.remote')

PC_MAX = 600_000       # one encrypted screen picture
PHONE_MAX = 8_000      # one command
PER_SECOND = {'pc': 12, 'phone': 25}
SESSION_SECONDS = 3600  # a phone may watch for an hour at a time
PHONE_QUIET = 900       # a phone that sends nothing for 15 minutes is dropped (the PC ends a session after 10)
AUTH_CHECK_SECONDS = 5  # bound idle revocation and entitlement checks without cancelling socket reads
REMOTE_MONTH_SECONDS = {'free': 20 * 60, 'free_week': 60 * 60, 'basic': 60 * 60,
                        'pro': 3 * 60 * 60, 'pro_trial': 3 * 60 * 60}
REMOTE_MAX_RESERVATION = max(REMOTE_MONTH_SECONDS.values())

# Emergency pause, 29 December 2026: a phone can stay paired after the computer changed its account, and older laptops show
# their screen without a Yes. On purpose no setting opens the relay; that takes a reviewed change of this line.
RELAY_PAUSED = True
PAUSED = 'Phone Remote is paused for now while we improve its privacy. AVARA on your computer works as before.'

# installation id -> {'pc': WebSocket, 'phone': WebSocket}. shortcut: in memory, so it needs the single Render
# instance AVARA runs on; with several instances, move this to Redis/Key Value.
ROOMS: dict[str, dict] = {}
SOCKET_LOOPS: dict[int, asyncio.AbstractEventLoop] = {}


def install(app, store):
    async def first(websocket: WebSocket) -> str:
        try:
            data = json.loads(await asyncio.wait_for(websocket.receive_text(), 15))
            return str(data.get('token', ''))[:200] if isinstance(data, dict) else ''
        except Exception:
            return ''

    def phone_installation(token: str) -> str | None:
        try:
            with store.db() as con:
                row = con.execute('SELECT installation_id FROM call_phones WHERE token_hash=?',
                                  (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        except Exception:  # calls not set up on this server
            logger.warning('remote: phone lookup failed', exc_info=True)
            return None
        return row[0] if row else None

    def pc_plan(token: str) -> tuple[str, str] | None:
        """Return plan and account-scoped quota key, or None when its ticket is not eligible."""
        try:
            inst = store.licensing.installation_id(token)
            return plan_for_installation(inst)
        except Exception:
            logger.warning('remote: plan check failed')
            return None

    def plan_for_installation(inst: str) -> tuple[str, str] | None:
        try:
            with store.db() as con:
                if not store.licensing_ready(con):
                    return None
                row = con.execute("SELECT e.plan_id,i.user_id,e.tier FROM entitlements e JOIN app_installations i "
                                  "ON i.id=e.installation_id WHERE e.installation_id=? AND e.state='active' AND e.expires_at>? "
                                  "AND i.token_hash NOT LIKE ?",  # a signed-out computer relays nothing
                                  (inst, int(time.time()), store.SIGNED_OUT + '%')).fetchone()
            if not row:
                return None
            plan = row[0] if row[0] in ('free', 'free_week', 'pro_trial') else row[2]
            if plan not in REMOTE_MONTH_SECONDS:
                return None
            with store.db() as con:
                modern = store.app_134(con, inst)
            if not modern:  # AVARA 1.3.3 and older: as before, unmetered on paid plans and not on Free
                return None if row[0] in ('free', 'free_week') else ('legacy', f'installation:{inst}')
            return plan, (f'user:{row[1]}' if row[1] else f'installation:{inst}')
        except Exception:
            logger.warning('remote: plan lookup failed')
            return None

    def usage_tables_ready(con) -> bool:
        if isinstance(con, sqlite3.Connection):
            con.execute('''CREATE TABLE IF NOT EXISTS remote_month_usage (
                owner_key TEXT NOT NULL, period INTEGER NOT NULL, used_seconds INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(owner_key, period))''')
            con.execute('''CREATE TABLE IF NOT EXISTS remote_month_sessions (
                id TEXT PRIMARY KEY, owner_key TEXT NOT NULL, period INTEGER NOT NULL,
                started_at INTEGER NOT NULL, reserved_seconds INTEGER NOT NULL)''')
            con.execute('CREATE INDEX IF NOT EXISTS remote_month_sessions_owner_idx ON remote_month_sessions(owner_key,period)')
            return True
        try:
            found = con.execute("SELECT to_regclass('avara_store.remote_month_usage') IS NOT NULL, "
                                "to_regclass('avara_store.remote_month_sessions') IS NOT NULL").fetchone()
            return bool(found and found[0] and found[1])
        except Exception:
            return False

    def month_period(now: int) -> int:
        parts = time.gmtime(now)
        return parts.tm_year * 100 + parts.tm_mon

    def quota_keys(con, owner_key: str, plan: str) -> list[str]:
        """AVARA Free minutes come out of both the account's allowance and its computer's."""
        if plan != 'free' or not owner_key.startswith('user:') or not store.shared_free.enabled(con):
            return [owner_key]
        device = store.shared_free.device_for_use(con, int(owner_key[5:]), int(time.time()), store._seed_shared_free)
        return [owner_key, f'device:{device}'] if device else [owner_key]

    def month_left(con, key: str, period: int, cap: int) -> int:
        used = con.execute('SELECT used_seconds FROM remote_month_usage WHERE owner_key=? AND period=?', (key, period)).fetchone()
        active = con.execute('SELECT COALESCE(SUM(reserved_seconds),0) FROM remote_month_sessions '
                             'WHERE owner_key=? AND period=?', (key, period)).fetchone()[0]
        return max(0, cap - (int(used[0]) if used else 0) - int(active or 0))

    def add_used(con, key: str, period: int, seconds: int) -> None:
        con.execute('INSERT INTO remote_month_usage(owner_key,period,used_seconds) VALUES (?,?,?) '
                    'ON CONFLICT(owner_key,period) DO UPDATE SET used_seconds=remote_month_usage.used_seconds+excluded.used_seconds',
                    (key, period, seconds))

    def reserve_remote(owner_key: str, plan: str) -> tuple[str | None, int, int, int, str]:
        """Reserve available monthly seconds atomically so concurrent sockets cannot exceed the plan cap."""
        now = int(time.time())
        period = month_period(now)
        if plan == 'legacy':
            return 'legacy', SESSION_SECONDS, 0, period, ''
        cap = REMOTE_MONTH_SECONDS[plan]
        utc = time.gmtime(now)
        year, month = (utc.tm_year + 1, 1) if utc.tm_mon == 12 else (utc.tm_year, utc.tm_mon + 1)
        month_seconds_left = calendar.timegm((year, month, 1, 0, 0, 0)) - now
        reservation_id = secrets.token_hex(16)
        with store.db() as con:
            if not usage_tables_ready(con):
                return None, 0, cap, period, 'unavailable'
            con.execute('BEGIN IMMEDIATE')
            keys = quota_keys(con, owner_key, plan)
            for key in keys:
                for old_id, seconds in con.execute('SELECT id,reserved_seconds FROM remote_month_sessions '
                                                   'WHERE owner_key=? AND period=? AND started_at<=?',
                                                   (key, period, now - REMOTE_MAX_RESERVATION - 600)).fetchall():
                    add_used(con, key, period, int(seconds))
                    con.execute('DELETE FROM remote_month_sessions WHERE id=?', (old_id,))
            reserved = min(SESSION_SECONDS, month_seconds_left, *(month_left(con, key, period, cap) for key in keys))
            if reserved <= 0:
                return None, 0, cap, period, 'exhausted'
            for key, suffix in zip(keys, ('', ':computer')):
                con.execute('INSERT INTO remote_month_sessions(id,owner_key,period,started_at,reserved_seconds) '
                            'VALUES (?,?,?,?,?)', (reservation_id + suffix, key, period, now, reserved))
        return reservation_id, reserved, cap, period, ''

    def reservation_error(plan: str, reason: str) -> str:
        if reason == 'unavailable':
            return 'Remote control is temporarily unavailable while its secure usage records are prepared. Please try again later.'
        upgrade = ('Upgrade to Plus for 60 minutes/month.' if plan == 'free' else
                   'Upgrade to Pro for 180 minutes/month.' if plan in ('basic', 'free_week') else
                   'The allowance resets next month.')
        return f'This plan’s {REMOTE_MONTH_SECONDS[plan] // 60}-minute monthly remote-control allowance is used. {upgrade}'

    @app.post('/api/v2/remote/lan-usage')
    def lan_usage(data: dict, request: Request, response: Response):
        """Prepay a short LAN-control interval against the same account allowance as the relay."""
        response.headers['Cache-Control'] = 'no-store'
        token = data.get('token')
        if not isinstance(token, str) or len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
            raise HTTPException(403, 'An active AVARA plan is required.')
        store.rate_limit(f'remote-lan-ip:{store.client_ip(request)}', 600, 600)
        entitlement = pc_plan(token)
        if not entitlement:
            raise HTTPException(403, 'An active AVARA plan is required.')
        plan, owner = entitlement
        if plan == 'legacy':
            return {'seconds': 30}
        now = int(time.time())
        period = month_period(now)
        with store.db() as con:
            if not usage_tables_ready(con):
                raise HTTPException(503, 'Remote usage tracking is temporarily unavailable.')
            con.execute('BEGIN IMMEDIATE')
            keys = quota_keys(con, owner, plan)
            utc = time.gmtime(now)
            year, month = (utc.tm_year + 1, 1) if utc.tm_mon == 12 else (utc.tm_year, utc.tm_mon + 1)
            grant = min(30, calendar.timegm((year, month, 1, 0, 0, 0)) - now,
                        *(month_left(con, key, period, REMOTE_MONTH_SECONDS[plan]) for key in keys))
            if grant <= 0:
                raise HTTPException(429, reservation_error(plan, 'exhausted'))
            for key in keys:
                add_used(con, key, period, grant)
        return {'seconds': grant}

    def finish_remote(session_id: str, owner_key: str, period: int, reserved: int, elapsed: float) -> None:
        if session_id == 'legacy':
            return
        used = min(reserved, max(1, int(elapsed + 0.999)))
        try:
            with store.db() as con:
                con.execute('BEGIN IMMEDIATE')
                rows = con.execute('SELECT id,owner_key FROM remote_month_sessions WHERE id IN (?,?)',
                                   (session_id, session_id + ':computer')).fetchall()
                for row_id, key in rows:
                    add_used(con, key, period, used)
                    con.execute('DELETE FROM remote_month_sessions WHERE id=?', (row_id,))
        except Exception:
            # Keep the reservation in place if accounting cannot be finalized: this fails closed against quota bypass.
            logger.exception('remote monthly usage could not be finalized')

    def release_remote(session_id: str) -> None:
        try:
            with store.db() as con:
                con.execute('DELETE FROM remote_month_sessions WHERE id IN (?,?)', (session_id, session_id + ':computer'))
        except Exception:
            logger.exception('remote monthly usage reservation could not be released')

    async def tell(websocket, message: dict) -> None:
        if websocket is None:
            return
        try:
            coro = websocket.send_text(json.dumps(message))
            loop = SOCKET_LOOPS.get(id(websocket))
            current = asyncio.get_running_loop()
            if loop is not None and loop is not current and loop.is_running():
                future = asyncio.run_coroutine_threadsafe(coro, loop)
                await asyncio.wrap_future(future)
            else:
                await coro
        except Exception:
            pass

    async def close_socket(websocket, code: int = 1000) -> None:
        if websocket is None:
            return
        try:
            coro = websocket.close(code)
            loop = SOCKET_LOOPS.get(id(websocket))
            current = asyncio.get_running_loop()
            if loop is not None and loop is not current and loop.is_running():
                future = asyncio.run_coroutine_threadsafe(coro, loop)
                await asyncio.wrap_future(future)
            else:
                await coro
        except Exception:
            pass

    async def relay(websocket: WebSocket, inst: str, side: str,
                    quota: tuple[str, str, int, int] | None = None, entitlement_check=None) -> None:
        if RELAY_PAUSED:
            if quota:
                release_remote(quota[0])
            return await refused(websocket, PAUSED)
        SOCKET_LOOPS[id(websocket)] = asyncio.get_running_loop()
        other = 'phone' if side == 'pc' else 'pc'
        room = ROOMS.setdefault(inst, {})
        old = room.get(side)
        room[side] = websocket
        if old is not None:  # the same PC or phone again (one watcher per PC): the newest connection wins
            await tell(old, {'t': 'replaced'})
            await close_socket(old, 4000)
        await tell(websocket, {'t': 'ready', 'peer': room.get(other) is not None})
        if room.get(other) is not None:
            await tell(room[other], {'t': 'peer', 'on': True})
        started = time.monotonic()
        quota_session, quota_owner, quota_seconds, quota_period = quota if quota else (None, '', 0, 0)
        active_started = started if quota_session else None
        last_plan_check = started
        stop_reason = ''
        second, count = 0, 0
        limit = PC_MAX if side == 'pc' else PHONE_MAX
        receive_task = None
        if quota_session and room.get(other) is None:
            release_remote(quota_session)
            quota_session = None
        try:
            while True:
                if RELAY_PAUSED:
                    await tell(websocket, {'t': 'end', 'why': 'paused'})
                    break
                now_mono = time.monotonic()
                if entitlement_check and now_mono - last_plan_check >= AUTH_CHECK_SECONDS:
                    last_plan_check = now_mono
                    if not await asyncio.to_thread(entitlement_check):
                        stop_reason = 'plan_changed'
                        await tell(websocket, {'t': 'end', 'why': stop_reason})
                        break
                elapsed = now_mono - started
                if quota_session:
                    if ROOMS.get(inst, {}).get(other) is None:
                        stop_reason = 'peer_left'
                        await tell(websocket, {'t': 'end', 'why': stop_reason})
                        break
                    time_left = min(SESSION_SECONDS, quota_seconds) - elapsed
                    if time_left <= 0:
                        stop_reason = 'plan_limit' if elapsed >= quota_seconds else 'time'
                        await tell(websocket, {'t': 'end', 'why': stop_reason})
                        break
                else:
                    time_left = 30  # periodically check the room without charging an idle socket
                timeout = min(AUTH_CHECK_SECONDS, time_left)
                if receive_task is None:
                    receive_task = asyncio.create_task(websocket.receive_text())
                ready, _ = await asyncio.wait((receive_task,), timeout=timeout)
                if not ready:
                    continue
                text = receive_task.result()
                receive_task = None
                if quota_session and time.monotonic() - started >= min(SESSION_SECONDS, quota_seconds):
                    continue  # enforce the deadline even when messages arrive continuously
                now = int(time.monotonic())
                second, count = (now, 1) if now != second else (second, count + 1)
                if len(text) > limit or count > PER_SECOND[side]:
                    await tell(websocket, {'t': 'end', 'why': 'too much'})
                    break
                try:
                    message = json.loads(text)
                except ValueError:
                    break
                if isinstance(message, dict) and message.get('t') == 'peer' and not message.get('on') and quota_session:
                    stop_reason = 'peer_left'
                    await tell(websocket, {'t': 'end', 'why': 'peer_left'})
                    break
                if not isinstance(message, dict) or message.get('t') != 'x' or not isinstance(message.get('d'), str):
                    continue  # only sealed messages are passed on
                if side == 'phone' and entitlement_check:
                    # Phone control messages are rechecked immediately; the idle
                    # heartbeat also revokes a silent or passive socket promptly.
                    last_plan_check = time.monotonic()
                    if not await asyncio.to_thread(entitlement_check):
                        stop_reason = 'plan_changed'
                        await tell(websocket, {'t': 'end', 'why': stop_reason})
                        break
                peer = ROOMS.get(inst, {}).get(other)
                if peer is not None and not RELAY_PAUSED:  # asked again: the checks above wait
                    await tell(peer, {'t': 'x', 'd': message['d']})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            if receive_task is not None and not receive_task.done():
                receive_task.cancel()
                await asyncio.gather(receive_task, return_exceptions=True)
            if quota_session:
                finish_remote(quota_session, quota_owner, quota_period, quota_seconds, time.monotonic() - active_started)
            room = ROOMS.get(inst, {})
            if quota_session and time.monotonic() - active_started >= quota_seconds:
                await tell(room.get(other), {'t': 'end', 'why': 'plan_limit'})
            elif stop_reason == 'plan_changed':
                await tell(room.get(other), {'t': 'end', 'why': 'plan_changed'})
            if room.get(side) is websocket:
                room.pop(side, None)
                if room.get(other) is not None:
                    await tell(room[other], {'t': 'peer', 'on': False})
                if not room:
                    ROOMS.pop(inst, None)
            try:
                await websocket.close()
            except Exception:
                pass
            SOCKET_LOOPS.pop(id(websocket), None)

    async def refused(websocket: WebSocket, why: str) -> None:
        await tell(websocket, {'t': 'refused', 'why': why})
        await websocket.close(4001)

    @app.websocket('/api/v2/remote/pc')
    async def remote_pc(websocket: WebSocket):
        await websocket.accept()
        if RELAY_PAUSED:
            await first(websocket)  # not looked at: old apps show the answer only after they have sent something
            return await refused(websocket, PAUSED)
        try:
            await asyncio.to_thread(store.rate_limit, f'remote-pc-ip:{store.client_ip(websocket)}', 30, 600)
        except Exception:
            return await refused(websocket, 'Too many tries. Wait a few minutes.')
        token = await first(websocket)
        if len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
            return await refused(websocket, 'Not an AVARA computer.')
        entitled = await asyncio.to_thread(pc_plan, token)
        if not entitled:
            return await refused(websocket, 'Phone remote requires an active AVARA Free, Plus, or Pro plan.')
        plan, owner_key = entitled
        inst = store.licensing.installation_id(token)
        quota = None
        if ROOMS.get(inst, {}).get('phone') is not None:
            reservation, seconds, _, period, reason = await asyncio.to_thread(reserve_remote, owner_key, plan)
            if not reservation:
                return await refused(websocket, reservation_error(plan, reason))
            quota = (reservation, owner_key, seconds, period)
        # Meter only while the paired phone is connected, not while the PC is waiting idle.
        await relay(websocket, inst, 'pc', quota,
                    lambda: pc_plan(token) == (plan, owner_key))

    @app.websocket('/api/v2/remote/phone')
    async def remote_phone(websocket: WebSocket):
        await websocket.accept()
        if RELAY_PAUSED:
            await first(websocket)  # not looked at: old apps show the answer only after they have sent something
            return await refused(websocket, PAUSED)
        try:
            await asyncio.to_thread(store.rate_limit, f'remote-phone-ip:{store.client_ip(websocket)}', 30, 600)
        except Exception:
            return await refused(websocket, 'Too many tries. Wait a few minutes.')
        token = await first(websocket)
        inst = await asyncio.to_thread(phone_installation, token) if token else None
        if not inst:
            return await refused(websocket, 'This phone is no longer connected. Scan a new code in AVARA.')
        entitled = await asyncio.to_thread(plan_for_installation, inst)
        if not entitled:
            return await refused(websocket, 'Phone remote requires an active AVARA Free, Plus, or Pro plan.')
        plan, owner_key = entitled
        quota = None
        if ROOMS.get(inst, {}).get('pc') is not None:
            reservation, seconds, _, period, reason = await asyncio.to_thread(reserve_remote, owner_key, plan)
            if not reservation:
                error = reservation_error(plan, reason)
                await tell(ROOMS.get(inst, {}).get('pc'), {'t': 'refused', 'why': error})
                return await refused(websocket, error)
            if ROOMS.get(inst, {}).get('pc') is not None:
                quota = (reservation, owner_key, seconds, period)
            else:
                release_remote(reservation)
        # Re-check both the paired phone token and its entitlement while the
        # socket is alive. Removing/re-pairing the phone revokes existing relay
        # sessions at the next heartbeat instead of leaving a stale socket valid.
        await relay(websocket, inst, 'phone', quota,
                    lambda: phone_installation(token) == inst and plan_for_installation(inst) == (plan, owner_key))
