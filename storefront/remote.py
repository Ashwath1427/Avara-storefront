"""Phone remote control (1.3.2 Part E): the website passes messages between one PC and its own paired phone.

Both sides dial out to the website over a WebSocket. Everything they send each other is encrypted end to end with a
key the PC made and gave the phone in the QR code's #fragment, which browsers never send to a server: this relay only
sees noise, keeps nothing, and only joins a phone to the PC it was paired with (call_phones)."""
import asyncio
import hashlib
import json
import logging
import time

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger('avara.remote')

PC_MAX = 600_000       # one encrypted screen picture
PHONE_MAX = 8_000      # one command
PER_SECOND = {'pc': 12, 'phone': 25}
SESSION_SECONDS = 3600  # a phone may watch for an hour at a time
PHONE_QUIET = 900       # a phone that sends nothing for 15 minutes is dropped (the PC ends a session after 10)

# installation id -> {'pc': WebSocket, 'phone': WebSocket}. shortcut: in memory, so it needs the single Render
# instance AVARA runs on; with several instances, move this to Redis/Key Value.
ROOMS: dict[str, dict] = {}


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

    def pc_has_remote_access(token: str) -> bool:
        """Require a live non-Free entitlement before opening the PC side of the relay."""
        try:
            inst = store.licensing.installation_id(token)
            with store.db() as con:
                if not store.licensing_ready(con):
                    return False
                row = con.execute("SELECT plan_id FROM entitlements WHERE installation_id=? AND state='active' AND expires_at>?",
                                  (inst, int(time.time()))).fetchone()
            return bool(row and row[0] not in ('free', 'free_week'))
        except Exception:
            logger.warning('remote: plan check failed')
            return False

    async def tell(websocket, message: dict) -> None:
        try:
            await websocket.send_text(json.dumps(message))
        except Exception:
            pass

    async def relay(websocket: WebSocket, inst: str, side: str) -> None:
        other = 'phone' if side == 'pc' else 'pc'
        room = ROOMS.setdefault(inst, {})
        old = room.get(side)
        room[side] = websocket
        if old is not None:  # the same PC or phone again (one watcher per PC): the newest connection wins
            await tell(old, {'t': 'replaced'})
            try:
                await old.close(4000)
            except Exception:
                pass
        await tell(websocket, {'t': 'ready', 'peer': room.get(other) is not None})
        if room.get(other) is not None:
            await tell(room[other], {'t': 'peer', 'on': True})
        started = time.monotonic()
        second, count = 0, 0
        limit = PC_MAX if side == 'pc' else PHONE_MAX
        try:
            while True:
                timeout = max(1, min(PHONE_QUIET, SESSION_SECONDS - (time.monotonic() - started))) if side == 'phone' else None
                try:
                    text = await asyncio.wait_for(websocket.receive_text(), timeout)
                except asyncio.TimeoutError:
                    await tell(websocket, {'t': 'end', 'why': 'time'})
                    break
                now = int(time.monotonic())
                second, count = (now, 1) if now != second else (second, count + 1)
                if len(text) > limit or count > PER_SECOND[side]:
                    await tell(websocket, {'t': 'end', 'why': 'too much'})
                    break
                try:
                    message = json.loads(text)
                except ValueError:
                    break
                if not isinstance(message, dict) or message.get('t') != 'x' or not isinstance(message.get('d'), str):
                    continue  # only sealed messages are passed on
                peer = ROOMS.get(inst, {}).get(other)
                if peer is not None:
                    await tell(peer, {'t': 'x', 'd': message['d']})
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            room = ROOMS.get(inst, {})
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

    async def refused(websocket: WebSocket, why: str) -> None:
        await tell(websocket, {'t': 'refused', 'why': why})
        await websocket.close(4001)

    @app.websocket('/api/v2/remote/pc')
    async def remote_pc(websocket: WebSocket):
        await websocket.accept()
        try:
            await asyncio.to_thread(store.rate_limit, f'remote-pc-ip:{store.client_ip(websocket)}', 30, 600)
        except Exception:
            return await refused(websocket, 'Too many tries. Wait a few minutes.')
        token = await first(websocket)
        if len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
            return await refused(websocket, 'Not an AVARA computer.')
        if not await asyncio.to_thread(pc_has_remote_access, token):
            return await refused(websocket, 'Phone remote control requires an active Basic or Pro plan.')
        await relay(websocket, store.licensing.installation_id(token), 'pc')

    @app.websocket('/api/v2/remote/phone')
    async def remote_phone(websocket: WebSocket):
        await websocket.accept()
        try:
            await asyncio.to_thread(store.rate_limit, f'remote-phone-ip:{store.client_ip(websocket)}', 30, 600)
        except Exception:
            return await refused(websocket, 'Too many tries. Wait a few minutes.')
        token = await first(websocket)
        inst = await asyncio.to_thread(phone_installation, token) if token else None
        if not inst:
            return await refused(websocket, 'This phone is no longer connected. Scan a new code in AVARA.')
        await relay(websocket, inst, 'phone')
