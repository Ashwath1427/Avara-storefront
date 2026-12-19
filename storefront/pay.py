"""AVARA Pay: merchant UPI QR, phone screenshot upload, and reviewed activation.

A screenshot never activates anything. A named reviewer checks the bank, types what the bank shows and confirms with a
fresh authenticator code; the plan, ledger entry, receipt, audit entry and emails are then written in one transaction.
Activation itself is the store's existing grant_license_order, so prices, terms and upgrades are unchanged.

Every write uses BEGIN IMMEDIATE (one global advisory lock on PostgreSQL), so check-then-write is safe.
"""
import base64
import csv
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import struct
import time
import uuid
import warnings
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
import urllib.request

from fastapi import BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

ROOT = Path(__file__).resolve().parent
logger = logging.getLogger('uvicorn.error')
IST = timezone(timedelta(hours=5, minutes=30))

DAY = 86400
TOKEN_SECONDS = 15 * 60
REVIEW_HOLD_SECONDS = 7 * DAY      # the order code is kept alive this long once evidence arrives or is sent back
LATE_WINDOW_SECONDS = 7 * DAY      # proof of a payment made around expiry can still be sent this long after it
EVIDENCE_KEEP_SECONDS = 30 * DAY   # after the decision
ORPHAN_SECONDS = 3600
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_CORRECTIONS = 5
REVIEW_HOURS = 24
REVIEWER_COOKIE = 'avara_pay_reviewer'
REVIEWER_SESSION_SECONDS = 30 * 60
OPEN_STATES = ('awaiting_upload', 'correction_requested')
LOCKED_STATES = ('under_review', 'correction_requested')  # money may have moved: nothing else may decide these
TABLES = ('pay_reviewers', 'pay_reviewer_sessions', 'pay_checkouts', 'pay_upload_tokens', 'pay_evidence',
          'pay_receipts', 'pay_refunds', 'pay_outbox', 'pay_settings', 'owner_payment_events', 'owner_account_segments')

SQLITE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS pay_reviewers (
  email TEXT PRIMARY KEY, salt BLOB, password BLOB, totp_secret TEXT, state TEXT NOT NULL
  CHECK(state IN ('invited','enrolling','active','revoked')), code_hash TEXT, code_expires INTEGER NOT NULL DEFAULT 0,
  code_tries INTEGER NOT NULL DEFAULT 0, last_step INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pay_reviewer_sessions (token_hash TEXT PRIMARY KEY, email TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pay_checkouts (
  order_id INTEGER PRIMARY KEY REFERENCES license_orders(id), user_id INTEGER NOT NULL REFERENCES users(id),
  reference TEXT NOT NULL UNIQUE, amount_paise INTEGER NOT NULL CHECK(amount_paise>0),
  state TEXT NOT NULL CHECK(state IN ('awaiting_upload','under_review','correction_requested','approved','rejected','cancelled','expired')),
  reason TEXT, corrections INTEGER NOT NULL DEFAULT 0, late INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL,
  updated INTEGER NOT NULL, expires_at INTEGER NOT NULL, submitted_at INTEGER, decided_at INTEGER, decided_by TEXT);
CREATE INDEX IF NOT EXISTS pay_checkouts_user_idx ON pay_checkouts(user_id);
CREATE INDEX IF NOT EXISTS pay_checkouts_state_idx ON pay_checkouts(state, submitted_at);
CREATE TABLE IF NOT EXISTS pay_upload_tokens (
  token_hash TEXT PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES pay_checkouts(order_id), created INTEGER NOT NULL,
  expires_at INTEGER NOT NULL, used_at INTEGER, request_id TEXT);
CREATE TABLE IF NOT EXISTS pay_evidence (
  id TEXT PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES pay_checkouts(order_id), object_path TEXT NOT NULL,
  sha256 TEXT NOT NULL, utr_fingerprint TEXT NOT NULL, utr_cipher TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('uploading','pending','approved','rejected','replaced')),
  submitted_at INTEGER NOT NULL, resolved_at INTEGER, delete_after INTEGER, deleted_at INTEGER,
  disputed INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS pay_evidence_utr_idx ON pay_evidence(utr_fingerprint) WHERE state IN ('pending','approved');
CREATE INDEX IF NOT EXISTS pay_evidence_order_idx ON pay_evidence(order_id, submitted_at);
CREATE TABLE IF NOT EXISTS pay_receipts (
  number TEXT PRIMARY KEY, order_id INTEGER NOT NULL UNIQUE REFERENCES pay_checkouts(order_id),
  payment_event_id TEXT NOT NULL UNIQUE REFERENCES owner_payment_events(id), issued_at INTEGER NOT NULL,
  snapshot TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pay_refunds (
  id TEXT PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES pay_checkouts(order_id),
  reference_fingerprint TEXT NOT NULL UNIQUE, amount_paise INTEGER NOT NULL CHECK(amount_paise>0),
  reason TEXT NOT NULL, recorded_at INTEGER NOT NULL, recorded_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pay_outbox (
  id TEXT PRIMARY KEY, user_id INTEGER, to_email TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
  body TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','failed')),
  attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL, created INTEGER NOT NULL, sent_at INTEGER, error TEXT);
CREATE INDEX IF NOT EXISTS pay_outbox_due_idx ON pay_outbox(status, next_attempt);
CREATE TABLE IF NOT EXISTS pay_settings (
  version INTEGER PRIMARY KEY, payee_name TEXT NOT NULL, vpa TEXT NOT NULL, qr_object TEXT NOT NULL,
  qr_sha256 TEXT NOT NULL, created INTEGER NOT NULL, created_by TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS owner_payment_events_keep BEFORE DELETE ON owner_payment_events
BEGIN SELECT RAISE(ABORT, 'financial records are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS pay_receipts_keep BEFORE DELETE ON pay_receipts
BEGIN SELECT RAISE(ABORT, 'financial records are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS pay_refunds_keep BEFORE DELETE ON pay_refunds
BEGIN SELECT RAISE(ABORT, 'financial records are never deleted'); END;
'''

_store = None  # the server module, set by install()


# ------------------------------------------------------------------ configuration

def enabled() -> bool:
    return os.getenv('AVARA_PAY_ENABLED', '').strip() == '1'


def uploads_enabled() -> bool:
    return os.getenv('AVARA_PAY_UPLOADS', '1').strip() != '0'


def pilot_allows(email: str) -> bool:
    pilot = {item.strip().lower() for item in os.getenv('AVARA_PAY_PILOT', '').split(',') if item.strip()}
    return not pilot or email.strip().lower() in pilot


def reviewer_emails() -> set[str]:
    return {item.strip().lower() for item in os.getenv('AVARA_PAY_REVIEWERS', '').split(',') if item.strip()}


def secret() -> bytes:
    value = os.getenv('AVARA_PAY_SECRET', '').strip()
    if len(value) < 32:
        raise HTTPException(503, 'AVARA Pay is not configured.')
    return value.encode()


def fingerprint(purpose: str, value: str) -> str:
    return hmac.new(secret(), f'{purpose}:{value}'.encode(), hashlib.sha256).hexdigest()


def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hmac.new(secret(), b'avara-pay-field-v1', hashlib.sha256).digest()))


def seal(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def unseal(value: str) -> str:
    return _fernet().decrypt(value.encode()).decode()


def ready(con) -> bool:
    return _store.feature_tables_ready(con, TABLES)


def require_ready(con) -> None:
    if not ready(con):
        raise HTTPException(503, 'AVARA Pay is not installed yet.')


def require_open(email: str) -> None:
    """Customer side only. Review of orders already sent stays possible when Pay is switched off."""
    if not enabled() or not pilot_allows(email):
        raise HTTPException(404, 'AVARA Pay is not available.')


def customer(request: Request):
    user = _store.session(request)
    require_open(user[2])
    return user


def no_store(payload, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


def rupees(paise: int) -> str:
    return f'₹{paise / 100:,.2f}'.removesuffix('.00')


def when(ts: int) -> str:
    return datetime.fromtimestamp(ts, IST).strftime('%d %b %Y, %I:%M %p IST')


# ------------------------------------------------------------------ private storage

def _local_dir() -> Path | None:
    folder = os.getenv('AVARA_PAY_LOCAL_DIR', '').strip()
    return Path(folder) if folder and os.getenv('RENDER') != 'true' else None


def _storage_call(method: str, path: str, data: bytes | None = None, content_type: str | None = None) -> bytes:
    """One object in a private Supabase bucket, or a local folder in development. Never a public URL."""
    folder = _local_dir()
    if folder:
        target = folder / path
        if method == 'POST':
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return b''
        if method == 'DELETE':
            target.unlink(missing_ok=True)
            return b''
        return target.read_bytes()
    url = os.getenv('SUPABASE_URL', '').strip().rstrip('/')
    key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '').strip()
    bucket = os.getenv('AVARA_PAY_BUCKET', 'avara-pay-evidence').strip()
    if not url or not key or bucket == os.getenv('AVARA_RELEASE_BUCKET', 'avara-releases').strip():
        raise OSError('Private payment storage is not configured')
    headers = {'apikey': key, 'Cache-Control': 'no-store'}
    if not key.startswith('sb_secret_'):
        headers['Authorization'] = 'Bearer ' + key
    if content_type:
        headers['Content-Type'] = content_type
    route = 'object/authenticated' if method == 'GET' else 'object'
    request = urllib.request.Request(f'{url}/storage/v1/{route}/{quote(bucket, safe="")}/{quote(path)}',
                                     data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read(MAX_IMAGE_BYTES * 2)
    except HTTPError as exc:
        if method == 'DELETE' and exc.code in (400, 404):  # already gone
            return b''
        raise


def storage(method: str, path: str, data: bytes | None = None, content_type: str | None = None) -> bytes:
    try:
        return _storage_call(method, path, data, content_type)
    except (OSError, HTTPError) as exc:
        logger.warning('Payment storage %s failed (%s)', method, type(exc).__name__)
        raise HTTPException(503, 'Secure storage is unavailable right now. Nothing was lost; please try again.') from None


def clean_image(raw: bytes, keep_png: bool = False) -> bytes:
    """Decode a real JPG, PNG or WEBP and re-encode it, which drops metadata and anything hidden after the picture."""
    from PIL import Image, UnidentifiedImageError
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise HTTPException(413, 'Choose a screenshot under 5 MB.')
    bad = HTTPException(415, 'That file is not a readable JPG, PNG or WEBP picture. Take a screenshot and upload it.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP')) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    raise HTTPException(413, 'That picture is too large. Upload an ordinary screenshot.')
                image.load()
                pixels = image.convert('RGB')
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise bad from None
    out = io.BytesIO()
    if keep_png:  # the merchant QR must stay pixel-exact
        pixels.save(out, 'PNG', optimize=True)
    else:
        pixels.thumbnail((2400, 2400))
        pixels.save(out, 'JPEG', quality=85, optimize=True)
    return out.getvalue()


# ------------------------------------------------------------------ email outbox

def enqueue(con, key: str, user_id, to_email: str, kind: str, subject: str, body: str) -> None:
    """Written in the same transaction as the event. The key makes a repeat of the event a no-op."""
    now = int(time.time())
    con.execute("INSERT INTO pay_outbox(id,user_id,to_email,kind,subject,body,status,next_attempt,created) "
                "VALUES (?,?,?,?,?,?,'pending',?,?) ON CONFLICT(id) DO NOTHING",
                (key[:160], user_id, to_email, kind, subject[:200], body[:20000], now, now))


def tell(con, key: str, user_id: int, kind: str, subject: str, lines: list[str]) -> None:
    row = con.execute('SELECT name,email FROM users WHERE id=?', (user_id,)).fetchone()
    if row and not _store.deleted_placeholder(row[1]):
        body = '\n'.join([f'Hi {row[0]},', '', *lines, '', f'Questions? Write to {_store.OWNER_CONTACT_EMAIL}.', '', 'AVARA'])
        enqueue(con, key, user_id, row[1], kind, subject, body)


def tell_reviewers(con, key: str, subject: str, lines: list[str]) -> None:
    for email in sorted(reviewer_emails()):
        enqueue(con, f'{key}:{email}', None, email, 'pay_admin', subject, '\n'.join(lines))


def send_outbox(limit: int = 20) -> int:
    """Send what is due. A row is claimed before sending, so two workers never send it together.

    shortcut: if the process dies between the provider accepting and the row being marked, that one email repeats.
    """
    sent = 0
    try:
        with _store.db() as con:
            if not ready(con):
                return 0
            now = int(time.time())
            due = con.execute("SELECT id,user_id,to_email,kind,subject,body,attempts FROM pay_outbox WHERE "
                              "status IN ('pending','sending') AND next_attempt<=? ORDER BY created LIMIT ?",
                              (now, limit)).fetchall()
        for key, user_id, to_email, kind, subject, body, attempts in due:
            with _store.db() as con:
                claimed = con.execute("UPDATE pay_outbox SET status='sending', attempts=attempts+1, next_attempt=? "
                                      "WHERE id=? AND attempts=? AND status IN ('pending','sending')",
                                      (int(time.time()) + 300, key, attempts)).rowcount
            if not claimed:
                continue
            error = None
            transport = _store.email_transport()
            try:
                if not transport:
                    raise OSError('No email service is configured')
                _store._send_text_email(to_email, subject, body, transport)
            except Exception as exc:  # any provider failure is retried, never raised into the loop
                error = type(exc).__name__
            now = int(time.time())
            with _store.db() as con:
                if error is None:
                    con.execute("UPDATE pay_outbox SET status='sent', sent_at=?, error=NULL WHERE id=?", (now, key))
                    sent += 1
                else:
                    con.execute('UPDATE pay_outbox SET status=?, next_attempt=?, error=? WHERE id=?',
                                ('failed' if attempts >= 7 else 'pending', now + min(6 * 3600, 60 * 2 ** attempts), error, key))
                if _store.licensing_ready(con):
                    con.execute('INSERT INTO email_log(at,user_id,to_email,kind,subject,status,error,ref,body) '
                                'VALUES (?,?,?,?,?,?,?,?,?)', (now, user_id, to_email, kind, subject,
                                                               'sent' if error is None else 'failed', error, key, body))
    except Exception as exc:  # database details may be private
        logger.warning('Payment email outbox failed (%s)', type(exc).__name__)
    return sent


# ------------------------------------------------------------------ retention

def cleanup(apply: bool, now: int | None = None) -> dict:
    """Delete screenshots past their date (never disputed ones) and uploads that were never finished."""
    now = int(now or time.time())
    with _store.db() as con:
        if not ready(con):
            return {'expired_screenshots': 0, 'unfinished_uploads': 0}
        due = con.execute("SELECT id,object_path,state FROM pay_evidence WHERE deleted_at IS NULL AND disputed=0 AND "
                          "((delete_after IS NOT NULL AND delete_after<=?) OR (state IN ('uploading','replaced') AND submitted_at<=?))",
                          (now, now - ORPHAN_SECONDS)).fetchall()
    result = {'expired_screenshots': sum(r[2] in ('approved', 'rejected') for r in due),
              'unfinished_uploads': sum(r[2] not in ('approved', 'rejected') for r in due)}
    if apply:
        for evidence_id, path, _state in due:
            try:
                storage('DELETE', path)
            except HTTPException:
                continue  # tried again tomorrow
            with _store.db() as con:
                con.execute('UPDATE pay_evidence SET deleted_at=? WHERE id=?', (now, evidence_id))
    return result


# ------------------------------------------------------------------ guards used by the store

def blocking_state(con, order_id: int) -> str | None:
    if not ready(con):
        return None
    row = con.execute('SELECT state FROM pay_checkouts WHERE order_id=?', (order_id,)).fetchone()
    return row[0] if row and row[0] in LOCKED_STATES else None


def holds_computer(con, inst_id: str, user_id: int) -> bool:
    """True while another account's payment for this computer is being checked."""
    return ready(con) and bool(con.execute(
        'SELECT 1 FROM pay_checkouts x JOIN license_orders o ON o.id=x.order_id WHERE o.installation_id=? AND x.user_id<>? '
        f"AND x.state IN ({','.join('?' * len(LOCKED_STATES))})", (inst_id, user_id, *LOCKED_STATES)).fetchone())


def waiting_count(con) -> int | None:
    return con.execute("SELECT COUNT(*) FROM pay_checkouts WHERE state='under_review'").fetchone()[0] if ready(con) else None


def account_records(con, user_id: int) -> tuple[int, bool]:
    """(payment records, is money still waiting) for account deletion."""
    if not ready(con):
        return 0, False
    states = [r[0] for r in con.execute('SELECT state FROM pay_checkouts WHERE user_id=?', (user_id,)).fetchall()]
    return len(states), any(state in LOCKED_STATES for state in states)


def forget_account(con, user_id: int, now: int) -> None:
    """Personal data goes; the financial records stay."""
    if not ready(con):
        return
    con.execute('UPDATE pay_evidence SET delete_after=? WHERE deleted_at IS NULL AND disputed=0 AND order_id IN '
                '(SELECT order_id FROM pay_checkouts WHERE user_id=?)', (now, user_id))
    con.execute('DELETE FROM pay_outbox WHERE user_id=?', (user_id,))


# ------------------------------------------------------------------ checkout

def _order(con, order_id: int, user_id: int):
    """Once a checkout exists the order is its buyer's, even if someone else signs in on that computer later."""
    row = con.execute(
        'SELECT o.id,o.status,o.plan_id,o.price_inr,c.status,c.expires_at,p.name,p.term_days,o.code_hash '
        'FROM license_orders o JOIN activation_codes c ON c.code_hash=o.code_hash JOIN plans p ON p.id=o.plan_id '
        'JOIN app_installations i ON i.id=o.installation_id LEFT JOIN pay_checkouts x ON x.order_id=o.id '
        'WHERE o.id=? AND COALESCE(x.user_id,i.user_id)=?', (order_id, user_id)).fetchone()
    if not row:  # someone else's order looks exactly like a missing one
        raise HTTPException(404, 'Order not found.')
    return (*row[:6], _store.licensing.plan_label(row[6]), *row[7:])


def _checkout(con, order_id: int, now: int):
    """The checkout row, expiring it first if its time ran out."""
    con.execute("UPDATE pay_checkouts SET state='expired', updated=? WHERE order_id=? AND expires_at<=? AND "
                "state IN ('awaiting_upload','correction_requested')", (now, order_id, now))
    row = con.execute('SELECT order_id,user_id,reference,amount_paise,state,reason,corrections,late,created,expires_at,'
                      'submitted_at,decided_at FROM pay_checkouts WHERE order_id=?', (order_id,)).fetchone()
    if not row:
        return None
    return dict(zip(('order_id', 'user_id', 'reference', 'amount_paise', 'state', 'reason', 'corrections', 'late',
                     'created', 'expires_at', 'submitted_at', 'decided_at'), row))


def _can_upload(checkout: dict, order, now: int) -> bool:
    if order[1] != 'pending' or order[4] != 'pending':  # approved, rejected or replaced: nothing can activate it
        return False
    if checkout['state'] in OPEN_STATES:
        return True
    return checkout['state'] == 'expired' and now <= checkout['expires_at'] + LATE_WINDOW_SECONDS


def _view(con, checkout: dict, order, now: int) -> dict:
    receipt = con.execute('SELECT number FROM pay_receipts WHERE order_id=?', (checkout['order_id'],)).fetchone()
    message = {
        'awaiting_upload': 'Pay the exact amount, then send the screenshot from your phone.',
        'under_review': f'Screenshot received. We check the bank and usually answer within {REVIEW_HOURS} hours.',
        'correction_requested': 'We need a corrected screenshot or reference.',
        'approved': 'Payment confirmed. Your plan is active.',
        'rejected': 'This payment could not be verified. If money left your account, contact support.',
        'cancelled': 'This checkout was cancelled.',
        'expired': 'This checkout expired. If you already paid, send the screenshot now or contact support.',
    }[checkout['state']]
    return {'order_id': checkout['order_id'], 'reference': checkout['reference'], 'plan': order[6], 'term_days': order[7],
            'amount_paise': checkout['amount_paise'], 'amount': rupees(checkout['amount_paise']),
            'state': checkout['state'], 'message': message, 'reason': checkout['reason'], 'late': bool(checkout['late']),
            'created': checkout['created'], 'expires_at': checkout['expires_at'],
            'submitted_at': checkout['submitted_at'], 'decided_at': checkout['decided_at'],
            'receipt': receipt[0] if receipt else None, 'can_upload': uploads_enabled() and _can_upload(checkout, order, now)}


def merchant(con) -> dict | None:
    """The live merchant QR. On Render its hash must also be pinned in the environment, so nobody can swap it from
    the website alone."""
    row = con.execute('SELECT version,payee_name,vpa,qr_object,qr_sha256 FROM pay_settings ORDER BY version DESC LIMIT 1').fetchone()
    if not row:
        return None
    pin = os.getenv('AVARA_PAY_QR_SHA256', '').strip().lower()
    if (pin or os.getenv('RENDER') == 'true') and pin != row[4]:
        return None
    return {'version': row[0], 'payee_name': row[1], 'vpa': row[2], 'object': row[3], 'sha256': row[4]}


# ------------------------------------------------------------------ reviewers

def totp(secret_b32: str, step: int) -> str:
    key = base64.b32decode(secret_b32)
    digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f'{(struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}'


def _accept_totp(con, email: str, secret_cipher: str, last_step: int, code: str) -> bool:
    """Each code works once: the step it belongs to must be newer than the last one used."""
    secret_b32, step = unseal(secret_cipher), int(time.time()) // 30
    for candidate in (step - 1, step, step + 1):
        if candidate > last_step and hmac.compare_digest(totp(secret_b32, candidate), code.strip()):
            con.execute('UPDATE pay_reviewers SET last_step=? WHERE email=?', (candidate, email))
            return True
    return False


def _reviewer(request: Request) -> str:
    """Owner session AND a named reviewer's own session. The shared owner key alone decides nothing."""
    _store.owner_session(request)
    token = request.cookies.get(REVIEWER_COOKIE, '')
    if not token or len(token) > 128:
        raise HTTPException(401, 'Reviewer sign-in required.')
    with _store.db() as con:
        require_ready(con)
        row = con.execute("SELECT r.email FROM pay_reviewer_sessions s JOIN pay_reviewers r ON r.email=s.email "
                          "WHERE s.token_hash=? AND s.expires>? AND r.state='active'",
                          (hashlib.sha256(token.encode()).hexdigest(), int(time.time()))).fetchone()
    if not row or row[0] not in reviewer_emails():
        raise HTTPException(401, 'Reviewer sign-in required.')
    if request.method not in ('GET', 'HEAD'):
        supplied = request.headers.get('x-pay-csrf', '')
        if not hmac.compare_digest(supplied, _csrf(token)):
            raise HTTPException(403, 'Security check failed. Reload the page and try again.')
    return row[0]


def _csrf(token: str) -> str:
    return hmac.new(token.encode(), b'avara-pay-csrf-v1', hashlib.sha256).hexdigest()


def fresh(con, email: str, code: str) -> None:
    """Called inside the money transaction, so a code is spent only together with what it authorised."""
    row = con.execute("SELECT totp_secret,last_step FROM pay_reviewers WHERE email=? AND state='active'", (email,)).fetchone()
    if not row or not _accept_totp(con, email, row[0], row[1], code):
        raise HTTPException(401, 'That authenticator code is wrong or already used. Wait for the next one.')


class EnrollCode(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class Enroll(EnrollCode):
    code: str = Field(min_length=6, max_length=64)
    password: str = Field(min_length=12, max_length=200)


class Confirm(EnrollCode):
    totp: str = Field(pattern=r'^\d{6}$')


class ReviewerLogin(Confirm):
    password: str = Field(min_length=1, max_length=200)


class Decision(BaseModel):
    totp: str = Field(pattern=r'^\d{6}$')
    reason: str = Field(default='', max_length=500)


class Approval(Decision):
    utr: str = Field(pattern=r'^\d{12}$')
    amount_paise: int = Field(gt=0, le=10_000_000)
    account_type: str = Field(pattern=r'^(external|internal_founder|internal_test)$')
    bank_checked: bool


class Refund(Decision):
    amount_paise: int = Field(gt=0, le=10_000_000)
    bank_reference: str = Field(pattern=r'^[A-Za-z0-9]{6,35}$')


class Settings(Decision):
    payee_name: str = Field(min_length=2, max_length=80)
    vpa: str = Field(pattern=r'^[A-Za-z0-9._-]{2,64}@[A-Za-z0-9.-]{2,64}$')
    qr_base64: str = Field(min_length=100, max_length=7_000_000)


# ------------------------------------------------------------------ routes

def install(app, store) -> None:
    global _store
    _store = store

    def limited(bucket: str, limit: int, window: int):
        store.rate_limit(f'pay-{bucket}', limit, window)

    # ---- pages

    def page(name: str, media: str = 'text/html'):
        return FileResponse(ROOT / name, media_type=media,
                            headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})

    @app.get('/pay')
    def pay_page():
        return page('pay.html')

    @app.get('/pay/upload')
    def upload_page():
        return page('pay-upload.html')

    @app.get('/owner/pay.js')
    def owner_pay_script():
        return page('owner/pay.js', 'text/javascript')

    # ---- customer

    @app.get('/api/pay/me')
    def pay_me(request: Request):
        user_id, name, email = store.session(request)
        available, now = enabled() and pilot_allows(email), int(time.time())
        with store.db() as con:
            if not ready(con):
                return no_store({'available': False, 'name': name, 'orders': [], 'plans': []})
            con.execute('BEGIN IMMEDIATE')
            history = []
            for (order_id,) in con.execute('SELECT order_id FROM pay_checkouts WHERE user_id=? ORDER BY created DESC LIMIT 50',
                                           (user_id,)).fetchall():
                checkout = _checkout(con, order_id, now)
                history.append(_view(con, checkout, _order(con, order_id, user_id), now))
            waiting = [] if not available else [
                {'order_id': r[0], 'plan': store.licensing.plan_label(r[1]), 'amount': rupees(r[2] * 100)} for r in con.execute(
                    'SELECT o.id,p.name,o.price_inr FROM license_orders o JOIN activation_codes c ON c.code_hash=o.code_hash '
                    'JOIN plans p ON p.id=o.plan_id JOIN app_installations i ON i.id=o.installation_id WHERE i.user_id=? '
                    "AND o.status='pending' AND c.expires_at>? AND o.price_inr>0 AND NOT EXISTS "
                    '(SELECT 1 FROM pay_checkouts x WHERE x.order_id=o.id) ORDER BY o.id DESC', (user_id, now)).fetchall()]
            plans = []
            for r in con.execute('SELECT p.name,e.tier,e.six_month,e.state,e.expires_at,e.plan_id,e.starts_at,e.paused_at FROM entitlements e '
                                 'JOIN plans p ON p.id=e.plan_id JOIN app_installations i ON i.id=e.installation_id '
                                 'WHERE i.user_id=? ORDER BY e.expires_at DESC', (user_id,)).fetchall():
                plans.append({'name': store.licensing.plan_label(r[0]), 'state': 'expired' if r[3] == 'active' and r[4] <= now else r[3],
                              'expires_at': r[4], 'plan_id': r[5], 'starts_at': r[6], 'paused_at': r[7], 'limits': store.paid_limits(r[1], r[2]) if r[0] not in ('AVARA Free',) else {}})
        return no_store({'available': available, 'name': name, 'orders': history, 'waiting': waiting, 'plans': plans,
                         'support_email': store.OWNER_CONTACT_EMAIL, 'review_hours': REVIEW_HOURS, 'server_time': now})

    @app.post('/api/pay/orders/{order_id}/start')
    def start(order_id: int, request: Request):
        user_id, _name, _email = customer(request)
        limited(f'start:{user_id}', 30, 3600)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            order = _order(con, order_id, user_id)
            checkout = _checkout(con, order_id, now)
            if not checkout or checkout['state'] == 'cancelled':
                if not merchant(con):
                    raise HTTPException(503, 'Online payment is not set up yet. Use the usual payment route.')
                if order[1] != 'pending' or order[4] != 'pending' or order[5] <= now or order[3] <= 0:
                    raise HTTPException(409, 'This order can no longer be paid. Choose a plan again in AVARA.')
                # Approval refuses this, so never take the money. shortcut: the rule arrives with licensing 1.3.5; drop getattr then.
                inst_id = con.execute('SELECT installation_id FROM license_orders WHERE id=?', (order_id,)).fetchone()[0]
                elsewhere = getattr(store, 'paid_plan_elsewhere', lambda *_: None)(con, user_id, inst_id, now)
                if elsewhere:
                    what = ('It is paused: contact the AVARA team to resume it.' if elsewhere[2] == 'paused' else
                            'Sign in to AVARA with the same email on this computer and the plan moves here.')
                    raise HTTPException(409, f'Your account already has {store.licensing.plan_label(elsewhere[0])} on another '
                                             f'computer, so please do not pay. {what}')
                if checkout:
                    con.execute("UPDATE pay_checkouts SET state='awaiting_upload', expires_at=?, updated=? WHERE order_id=?",
                                (order[5], now, order_id))
                else:
                    reference = 'AVP-' + ''.join(secrets.choice('23456789ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(8))
                    con.execute('INSERT INTO pay_checkouts(order_id,user_id,reference,amount_paise,state,created,updated,expires_at) '
                                "VALUES (?,?,?,?,'awaiting_upload',?,?,?)",
                                (order_id, user_id, reference, order[3] * 100, now, now, order[5]))
                    store.audit(con, f'user:{user_id}', 'pay_checkout_created', f'license_order:{order_id}')
                checkout = _checkout(con, order_id, now)
            view = _view(con, checkout, order, now)
        return no_store(view)

    @app.get('/api/pay/orders/{order_id}')
    def status(order_id: int, request: Request):
        user_id, _name, _email = store.session(request)  # status stays readable when Pay is switched off
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            order = _order(con, order_id, user_id)
            checkout = _checkout(con, order_id, now)
            if not checkout:
                raise HTTPException(404, 'Order not found.')
            view = _view(con, checkout, order, now)
            shop = merchant(con)
        view['payee'] = {'name': shop['payee_name'], 'vpa': shop['vpa'], 'version': shop['version']} if shop else None
        return no_store(view)

    @app.get('/api/pay/merchant-qr')
    def merchant_qr(request: Request):
        customer(request)
        with store.db() as con:
            require_ready(con)
            shop = merchant(con)
        if not shop:
            raise HTTPException(503, 'Online payment is not set up yet.')
        data = storage('GET', shop['object'])
        if hashlib.sha256(data).hexdigest() != shop['sha256']:
            logger.error('Merchant QR in storage does not match its recorded hash; not serving it.')
            raise HTTPException(503, 'Online payment is paused. Please contact support.')
        return Response(data, media_type='image/png', headers={'Cache-Control': 'no-store'})

    @app.post('/api/pay/orders/{order_id}/upload-link')
    def upload_link(order_id: int, request: Request):
        user_id, _name, _email = customer(request)
        if not uploads_enabled():
            raise HTTPException(503, 'Uploads are paused. Your order is safe; try again later or contact support.')
        limited(f'link:{order_id}', 12, 3600)
        import qrcode
        token, now = secrets.token_urlsafe(32), int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            order = _order(con, order_id, user_id)
            checkout = _checkout(con, order_id, now)
            if not checkout or not _can_upload(checkout, order, now):
                raise HTTPException(409, 'This order is not waiting for a screenshot.')
            # A new QR replaces the old one.
            con.execute('UPDATE pay_upload_tokens SET expires_at=? WHERE order_id=? AND used_at IS NULL', (now, order_id))
            con.execute('INSERT INTO pay_upload_tokens(token_hash,order_id,created,expires_at) VALUES (?,?,?,?)',
                        (hashlib.sha256(token.encode()).hexdigest(), order_id, now, now + TOKEN_SECONDS))
        base = os.getenv('AVARA_STORE_PUBLIC_URL', '').strip().rstrip('/') or str(request.base_url).rstrip('/')
        url = f'{base}/pay/upload#{token}'  # after '#', so it never reaches server logs
        image = io.BytesIO()
        qrcode.make(url, box_size=6, border=3).save(image, 'PNG')
        return no_store({'url': url, 'expires_at': now + TOKEN_SECONDS,
                         'qr': 'data:image/png;base64,' + base64.b64encode(image.getvalue()).decode()})

    @app.post('/api/pay/orders/{order_id}/cancel')
    def cancel(order_id: int, request: Request):
        user_id, _name, _email = customer(request)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            _order(con, order_id, user_id)
            checkout = _checkout(con, order_id, now)
            if not checkout or checkout['state'] != 'awaiting_upload':
                raise HTTPException(409, 'Only a checkout with no screenshot sent can be cancelled.')
            con.execute("UPDATE pay_checkouts SET state='cancelled', updated=? WHERE order_id=?", (now, order_id))
            con.execute('UPDATE pay_upload_tokens SET expires_at=? WHERE order_id=? AND used_at IS NULL', (now, order_id))
            store.audit(con, f'user:{user_id}', 'pay_checkout_cancelled', f'license_order:{order_id}')
        return no_store({'message': 'Checkout cancelled. Do not send money for it.'})

    @app.get('/pay/receipt/{number}')
    def receipt(number: str, request: Request):
        user_id, _name, _email = store.session(request)
        with store.db() as con:
            require_ready(con)
            row = con.execute('SELECT r.snapshot,r.issued_at,r.order_id FROM pay_receipts r JOIN pay_checkouts c ON '
                              'c.order_id=r.order_id WHERE r.number=? AND c.user_id=?', (number, user_id)).fetchone()
            if not row:
                raise HTTPException(404, 'Receipt not found.')
            refunded = con.execute('SELECT COALESCE(SUM(amount_paise),0) FROM pay_refunds WHERE order_id=?', (row[2],)).fetchone()[0]
        data = json.loads(row[0])
        lines = [('Receipt', number), ('Date', when(row[1])), ('Customer', data['customer']), ('Plan', data['plan']),
                 ('Term', f"{data['term_days']} days"), ('Amount received', rupees(data['amount_paise'])), ('Method', 'UPI'),
                 ('Bank reference', 'ending ' + data['utr_last4']), ('Order', data['reference']),
                 ('Plan active until', when(data['expires']))]
        if refunded:
            lines.append(('Refunded', rupees(int(refunded))))
        rows = ''.join(f'<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>' for k, v in lines)
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>AVARA receipt {html.escape(number)}</title><style>body{{font:15px/1.5 system-ui,sans-serif;max-width:560px;'
            'margin:32px auto;padding:0 18px;color:#101a15}h1{letter-spacing:3px}h1 span{color:#1c8a4c}table{width:100%;'
            'border-collapse:collapse}th,td{text-align:left;padding:10px 0;border-bottom:1px solid #d5e2da}th{color:#566b5f;'
            'font-weight:600}p{color:#566b5f;font-size:13px}</style><h1>AVARA <span>PAY</span></h1><h2>Payment receipt</h2>'
            f'<table>{rows}</table><p>This is a payment receipt, not a tax invoice. Plans never renew or debit automatically.</p>',
            headers={'Cache-Control': 'no-store'})

    # ---- phone upload (no sign-in: the token is the only authority, and it can only attach a screenshot)

    def token_row(con, request: Request):
        token = request.headers.get('x-pay-token', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{40,64}', token):
            raise HTTPException(404, 'This upload link is not valid. Scan the new QR on your computer.')
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = con.execute('SELECT order_id,expires_at,used_at,request_id FROM pay_upload_tokens WHERE token_hash=?',
                          (digest,)).fetchone()
        if not row:
            raise HTTPException(404, 'This upload link is not valid. Scan the new QR on your computer.')
        return digest, row

    def open_upload(con, request: Request, now: int):
        digest, (order_id, expires, used, request_id) = token_row(con, request)
        if used:
            raise HTTPException(409, 'A screenshot was already sent with this link. Check the status on your computer.')
        if expires <= now:
            raise HTTPException(410, 'This upload link expired. Make a new QR on your computer.')
        checkout = _checkout(con, order_id, now)
        order = _order(con, order_id, checkout['user_id'])
        if not enabled() or not uploads_enabled():
            raise HTTPException(503, 'Uploads are paused. Your order is safe; try again later.')
        if not _can_upload(checkout, order, now):
            raise HTTPException(409, 'This order is no longer waiting for a screenshot. Check the status on your computer.')
        return digest, checkout, order

    @app.get('/api/pay/upload')
    def upload_info(request: Request):
        limited(f'info:{store.client_ip(request)}', 60, 600)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            _digest, checkout, order = open_upload(con, request, now)
        return no_store({'reference': checkout['reference'], 'plan': order[6], 'amount': rupees(checkout['amount_paise']),
                         'reason': checkout['reason']})

    def submit(request: Request, raw: bytes, utr: str, request_id: str) -> dict:
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            _digest, (order_id, _expires, used, used_by) = token_row(con, request)
            if used and used_by == request_id:  # the phone lost our answer and asked again
                return {'message': 'Screenshot already received.', 'state': 'under_review'}
            con.execute('BEGIN IMMEDIATE')
            digest, checkout, _order_row = open_upload(con, request, now)
        data = clean_image(raw)
        utr_print = fingerprint('utr', utr)
        evidence_id = uuid.uuid4().hex
        path = f'evidence/{order_id}/{evidence_id}.jpg'
        used_reference = HTTPException(409, 'That UPI reference was already submitted. Check it, or contact support.')
        with store.db() as con:  # recorded before the file is stored, so a failed upload is findable and removable
            if con.execute("SELECT 1 FROM pay_evidence WHERE utr_fingerprint=? AND state IN ('pending','approved') AND order_id<>?",
                           (utr_print, order_id)).fetchone():
                raise used_reference
            con.execute('INSERT INTO pay_evidence(id,order_id,object_path,sha256,utr_fingerprint,utr_cipher,state,submitted_at) '
                        "VALUES (?,?,?,?,?,?,'uploading',?)",
                        (evidence_id, order_id, path, hashlib.sha256(data).hexdigest(), utr_print, seal(utr), now))
        storage('POST', path, data, 'image/jpeg')
        with store.db() as con:
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            _d, (_o, _e, used, used_by) = token_row(con, request)
            if used:
                con.execute("UPDATE pay_evidence SET state='replaced' WHERE id=?", (evidence_id,))
                if used_by == request_id:
                    return {'message': 'Screenshot already received.', 'state': 'under_review'}
                raise HTTPException(409, 'A screenshot was already sent with this link.')
            checkout = _checkout(con, order_id, now)
            order = _order(con, order_id, checkout['user_id'])
            if not _can_upload(checkout, order, now):
                raise HTTPException(409, 'This order is no longer waiting for a screenshot.')
            con.execute("UPDATE pay_evidence SET state='replaced', delete_after=? WHERE order_id=? AND state='pending'",
                        (now + EVIDENCE_KEEP_SECONDS, order_id))
            if con.execute("SELECT 1 FROM pay_evidence WHERE utr_fingerprint=? AND state IN ('pending','approved')",
                           (utr_print,)).fetchone():
                raise used_reference
            late = int(bool(checkout['late']) or checkout['state'] == 'expired' or order[5] <= now)
            con.execute("UPDATE pay_evidence SET state='pending' WHERE id=?", (evidence_id,))
            con.execute('UPDATE pay_upload_tokens SET used_at=?, request_id=? WHERE token_hash=?', (now, request_id, digest))
            con.execute("UPDATE pay_checkouts SET state='under_review', reason=NULL, late=?, submitted_at=?, updated=? "
                        'WHERE order_id=?', (late, now, now, order_id))
            keep = max(order[5], now + REVIEW_HOLD_SECONDS)
            con.execute("UPDATE activation_codes SET expires_at=? WHERE code_hash=? AND status='pending'", (keep, order[8]))
            store.audit(con, f'user:{checkout["user_id"]}', 'pay_evidence_submitted', f'license_order:{order_id}',
                        {'late': bool(late)}, store.client_ip(request))
            tell(con, f'submitted:{evidence_id}', checkout['user_id'], 'pay_submitted',
                 f'We received your payment screenshot ({checkout["reference"]})',
                 [f'We received your screenshot for {order[6]}, {rupees(checkout["amount_paise"])}.',
                  f'Your plan starts after we confirm the money at the bank, usually within {REVIEW_HOURS} hours.'])
            tell_reviewers(con, f'review:{evidence_id}', f'AVARA Pay: {checkout["reference"]} is waiting for review',
                           [f'{order[6]}, {rupees(checkout["amount_paise"])}', 'Open the Owner command centre > AVARA Pay.'])
        return {'message': 'Screenshot received. You can close this page.', 'state': 'under_review'}

    @app.post('/api/pay/upload')
    async def upload(request: Request, background_tasks: BackgroundTasks):
        ip = store.client_ip(request)
        await run_in_threadpool(limited, f'upload:{ip}', 20, 3600)
        utr = request.headers.get('x-pay-utr', '').strip()
        request_id = request.headers.get('x-upload-id', '')
        if not re.fullmatch(r'\d{12}', utr):
            raise HTTPException(400, 'Enter the 12-digit UPI reference (UTR) shown in your UPI app.')
        if not re.fullmatch(r'[A-Za-z0-9-]{8,64}', request_id):
            raise HTTPException(400, 'Reload this page and try again.')
        result = await run_in_threadpool(submit, request, await request.body(), utr, request_id)
        background_tasks.add_task(send_outbox)
        return no_store(result)

    # ---- reviewer identity

    @app.post('/api/pay/reviewer/enroll-code')
    def enroll_code(data: EnrollCode, request: Request, background_tasks: BackgroundTasks):
        email, now = data.email.strip().lower(), int(time.time())
        limited(f'enroll-ip:{store.client_ip(request)}', 5, 3600)
        answer = {'message': 'If that address is an authorised reviewer, a code is on its way. It lasts 30 minutes.'}
        if email not in reviewer_emails():
            return no_store(answer)
        limited(f'enroll:{email}', 3, 3600)
        code = secrets.token_hex(5)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            con.execute("INSERT INTO pay_reviewers(email,state,code_hash,code_expires,updated) VALUES (?,'invited',?,?,?) "
                        'ON CONFLICT(email) DO UPDATE SET code_hash=excluded.code_hash, code_expires=excluded.code_expires, '
                        'code_tries=0, updated=excluded.updated', (email, fingerprint('enroll', code), now + 1800, now))
            enqueue(con, f'enroll:{email}:{now}', None, email, 'pay_admin', 'Your AVARA Pay reviewer code',
                    f'Enrolment code: {code}\nIt lasts 30 minutes. If you did not ask for it, tell the owner.')
            store.audit(con, 'pay', 'pay_reviewer_code_sent', f'reviewer:{email}', None, store.client_ip(request))
        if os.getenv('RENDER') != 'true' and os.getenv('AVARA_PAY_PRINT_CODES') == '1':  # local preview only
            logger.warning('AVARA Pay local enrolment code for %s: %s', email, code)
        background_tasks.add_task(send_outbox)
        return no_store(answer)

    @app.post('/api/pay/reviewer/enroll')
    def enroll(data: Enroll, request: Request):
        email, now = data.email.strip().lower(), int(time.time())
        limited(f'enroll-try:{store.client_ip(request)}', 10, 900)
        refused = HTTPException(401, 'That code is wrong or expired.')
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            row = con.execute('SELECT code_hash,code_expires,code_tries FROM pay_reviewers WHERE email=?', (email,)).fetchone()
            if email not in reviewer_emails() or not row or not row[0] or row[1] <= now or row[2] >= 5:
                raise refused
            if not hmac.compare_digest(row[0], fingerprint('enroll', data.code.strip().lower())):
                con.execute('UPDATE pay_reviewers SET code_tries=code_tries+1 WHERE email=?', (email,))
                con.commit()
                raise refused
            salt = secrets.token_bytes(16)
            secret_b32 = base64.b32encode(secrets.token_bytes(20)).decode()
            con.execute("UPDATE pay_reviewers SET salt=?, password=?, totp_secret=?, state='enrolling', code_tries=0, "
                        'last_step=0, updated=? WHERE email=?',
                        (salt, store._hash_password(data.password, salt), seal(secret_b32), now, email))
            con.execute('DELETE FROM pay_reviewer_sessions WHERE email=?', (email,))
        return no_store({'secret': secret_b32,
                         'uri': f'otpauth://totp/AVARA%20Pay:{quote(email)}?secret={secret_b32}&issuer=AVARA%20Pay'})

    @app.post('/api/pay/reviewer/confirm')
    def confirm(data: Confirm, request: Request):
        email, now = data.email.strip().lower(), int(time.time())
        limited(f'confirm:{store.client_ip(request)}', 10, 900)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            row = con.execute("SELECT totp_secret,last_step,code_expires FROM pay_reviewers WHERE email=? AND state='enrolling'",
                              (email,)).fetchone()
            if email not in reviewer_emails() or not row or row[2] <= now or not _accept_totp(con, email, row[0], row[1], data.totp):
                raise HTTPException(401, 'That authenticator code is wrong or enrolment timed out.')
            con.execute("UPDATE pay_reviewers SET state='active', code_hash=NULL, code_expires=0, updated=? WHERE email=?",
                        (now, email))
            store.audit(con, f'reviewer:{email}', 'pay_reviewer_enrolled', f'reviewer:{email}', None, store.client_ip(request))
            tell_reviewers(con, f'enrolled:{email}:{now}', 'AVARA Pay: a reviewer was enrolled', [f'{email} at {when(now)}'])
        return no_store({'message': 'Enrolled. Sign in with your password and the next authenticator code.'})

    @app.post('/api/pay/reviewer/login')
    def reviewer_login(data: ReviewerLogin, request: Request):
        email, now = data.email.strip().lower(), int(time.time())
        store.owner_session(request)
        limited(f'login-ip:{store.client_ip(request)}', 10, 900)
        limited(f'login:{email[:80]}', 8, 900)
        token = secrets.token_urlsafe(32)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            row = con.execute("SELECT salt,password,totp_secret,last_step FROM pay_reviewers WHERE email=? AND state='active'",
                              (email,)).fetchone()
            ok = bool(row and email in reviewer_emails()
                      and hmac.compare_digest(bytes(row[1]), store._hash_password(data.password, bytes(row[0]))))
            if not ok or not _accept_totp(con, email, row[2], row[3], data.totp):
                raise HTTPException(401, 'Sign-in failed. Check the password and use a new authenticator code.')
            con.execute('DELETE FROM pay_reviewer_sessions WHERE expires<?', (now,))
            con.execute('INSERT INTO pay_reviewer_sessions(token_hash,email,expires) VALUES (?,?,?)',
                        (hashlib.sha256(token.encode()).hexdigest(), email, now + REVIEWER_SESSION_SECONDS))
            store.audit(con, f'reviewer:{email}', 'pay_reviewer_login', None, None, store.client_ip(request))
        response = no_store({'email': email, 'csrf': _csrf(token), 'expires': now + REVIEWER_SESSION_SECONDS})
        response.set_cookie(REVIEWER_COOKIE, token, httponly=True, secure=store.cookie_secure(), samesite='strict',
                            max_age=REVIEWER_SESSION_SECONDS, path='/api')
        return response

    @app.post('/api/pay/reviewer/logout')
    def reviewer_logout(request: Request):
        token = request.cookies.get(REVIEWER_COOKIE, '')
        with store.db() as con:
            if ready(con):
                con.execute('DELETE FROM pay_reviewer_sessions WHERE token_hash=?', (hashlib.sha256(token.encode()).hexdigest(),))
        response = no_store({'message': 'Signed out.'})
        response.delete_cookie(REVIEWER_COOKIE, path='/api', secure=store.cookie_secure(), httponly=True, samesite='strict')
        return response

    @app.get('/api/owner/pay/reviewer')
    def reviewer_whoami(request: Request):
        email = _reviewer(request)
        return no_store({'email': email, 'csrf': _csrf(request.cookies[REVIEWER_COOKIE])})

    @app.post('/api/owner/pay/reviewers/revoke')
    def revoke(data: EnrollCode, request: Request):
        """Taking access away only needs the owner session; giving it needs the Render allow list and the mailbox."""
        actor = store.owner_session(request)
        email = data.email.strip().lower()
        with store.db() as con:
            require_ready(con)
            con.execute("UPDATE pay_reviewers SET state='revoked', code_hash=NULL, totp_secret=NULL, password=NULL, updated=? "
                        'WHERE email=?', (int(time.time()), email))
            con.execute('DELETE FROM pay_reviewer_sessions WHERE email=?', (email,))
            store.audit(con, actor, 'pay_reviewer_revoked', f'reviewer:{email}', None, store.client_ip(request))
        return no_store({'message': f'{email} can no longer review payments.'})

    # ---- owner views

    @app.get('/api/owner/pay/summary')
    def summary(request: Request):
        store.owner_session(request)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            money = dict(con.execute(
                "SELECT p.event_type,SUM(p.amount_paise) FROM owner_payment_events p JOIN owner_account_segments s ON "
                "s.user_id=p.account_id WHERE p.verification_status='verified' AND s.segment='external' AND p.id LIKE 'pay%' "
                'GROUP BY p.event_type').fetchall())
            external = ("SELECT c.order_id,c.user_id FROM pay_checkouts c JOIN pay_receipts r ON r.order_id=c.order_id "
                        "JOIN owner_account_segments s ON s.user_id=c.user_id AND s.segment='external' WHERE "
                        'c.amount_paise>(SELECT COALESCE(SUM(f.amount_paise),0) FROM pay_refunds f WHERE f.order_id=c.order_id)')
            paying = con.execute(f'SELECT COUNT(DISTINCT x.user_id) FROM ({external}) x').fetchone()[0]
            active = con.execute(f"SELECT COUNT(*) FROM entitlements e WHERE e.state='active' AND e.expires_at>? AND "
                                 f'e.source_order_id IN (SELECT x.order_id FROM ({external}) x)', (now,)).fetchone()[0]
            states = {r[0]: (r[1], r[2]) for r in con.execute(
                'SELECT state,COUNT(*),SUM(amount_paise) FROM pay_checkouts GROUP BY state').fetchall()}
            stuck = con.execute("SELECT COUNT(*) FROM pay_outbox WHERE status='failed'").fetchone()[0]
            shop = merchant(con)
        gross, refunds = int(money.get('receipt') or 0), int(money.get('refund') or 0)
        return no_store({'gross_paise': gross, 'refund_paise': refunds, 'net_paise': gross - refunds,
                         'paying_customers': paying, 'active_paid': active,
                         'pending': states.get('under_review', (0, 0))[0], 'pending_paise': int(states.get('under_review', (0, 0))[1] or 0),
                         'approved': states.get('approved', (0, 0))[0], 'rejected': states.get('rejected', (0, 0))[0],
                         'failed_emails': stuck, 'enabled': enabled(), 'uploads': uploads_enabled(),
                         'merchant': {'name': shop['payee_name'], 'vpa': shop['vpa']} if shop else None,
                         'scope': 'External customers only, AVARA Pay payments only.'})

    def on_buyers_computer(con, order_id: int) -> bool:
        return bool(con.execute('SELECT 1 FROM pay_checkouts x JOIN license_orders o ON o.id=x.order_id JOIN app_installations i '
                                'ON i.id=o.installation_id WHERE x.order_id=? AND i.user_id=x.user_id', (order_id,)).fetchone())

    def records(con, state: str = '', q: str = '', limit: int = 100) -> list[dict]:
        clauses, args = ['1=1'], []
        if state:
            clauses.append('c.state=?')
            args.append(state)
        if q:
            clauses.append('(lower(c.reference) LIKE ? OR lower(u.email) LIKE ? OR lower(u.name) LIKE ?)')
            args.extend([f'%{q.lower()[:80]}%'] * 3)
        rows = con.execute(
            'SELECT c.order_id,c.reference,u.name,u.email,p.name,c.amount_paise,c.state,c.submitted_at,c.decided_at,'
            'c.decided_by,c.reason,c.late,o.status,c.created,s.segment,'
            '(SELECT COALESCE(SUM(f.amount_paise),0) FROM pay_refunds f WHERE f.order_id=c.order_id),'
            '(SELECT r.number FROM pay_receipts r WHERE r.order_id=c.order_id) '
            'FROM pay_checkouts c JOIN users u ON u.id=c.user_id JOIN license_orders o ON o.id=c.order_id '
            'JOIN plans p ON p.id=o.plan_id LEFT JOIN owner_account_segments s ON s.user_id=c.user_id '
            f'WHERE {" AND ".join(clauses)} ORDER BY COALESCE(c.submitted_at,c.created) DESC LIMIT ?', (*args, limit)).fetchall()
        keys = ('order_id', 'reference', 'customer_name', 'customer_email', 'plan', 'amount_paise', 'state', 'submitted_at',
                'decided_at', 'decided_by', 'reason', 'late', 'order_status', 'created', 'account_type', 'refunded_paise',
                'receipt')
        items = [dict(zip(keys, row)) for row in rows]
        for item in items:
            item['plan'] = store.licensing.plan_label(item['plan'])
            item['refunded_paise'] = int(item['refunded_paise'])  # PostgreSQL sums are Decimal
        return items

    @app.get('/api/owner/pay/queue')
    def queue(request: Request, state: str = '', q: str = ''):
        _reviewer(request)
        with store.db() as con:
            require_ready(con)
            items = records(con, state, q.strip())
            for item in items:
                item['account_changed'] = not on_buyers_computer(con, item['order_id'])
                item['evidence'] = []
                for e in con.execute('SELECT id,state,submitted_at,sha256,deleted_at,disputed,utr_cipher FROM pay_evidence '
                                     "WHERE order_id=? AND state<>'uploading' ORDER BY submitted_at DESC", (item['order_id'],)).fetchall():
                    twin = con.execute('SELECT 1 FROM pay_evidence WHERE sha256=? AND order_id<>?', (e[3], item['order_id'])).fetchone()
                    item['evidence'].append({'id': e[0], 'state': e[1], 'submitted_at': e[2], 'deleted': bool(e[4]),
                                             'disputed': bool(e[5]), 'duplicate_image': bool(twin), 'utr': unseal(e[6])})
        return no_store({'items': items})

    @app.get('/api/owner/pay/evidence/{evidence_id}')
    def evidence(evidence_id: str, request: Request):
        email = _reviewer(request)
        with store.db() as con:
            row = con.execute('SELECT object_path,order_id FROM pay_evidence WHERE id=? AND deleted_at IS NULL '
                              "AND state<>'uploading'", (evidence_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'Screenshot not found. It may have been deleted on schedule.')
            store.audit(con, f'reviewer:{email}', 'pay_evidence_viewed', f'license_order:{row[1]}', None, store.client_ip(request))
        return Response(storage('GET', row[0]), media_type='image/jpeg',
                        headers={'Cache-Control': 'no-store', 'Content-Disposition': 'inline', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/api/owner/pay/export.csv')
    def export(request: Request):
        email = _reviewer(request)
        with store.db() as con:
            require_ready(con)
            items = records(con, limit=5000)
            store.audit(con, f'reviewer:{email}', 'pay_export', None, {'rows': len(items)}, store.client_ip(request))

        def cell(value):
            text = '' if value is None else str(value)
            return "'" + text if text[:1] in ('=', '+', '-', '@', '\t', '\r') else text  # no spreadsheet formulas

        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(['reference', 'order', 'customer', 'email', 'plan', 'amount_inr', 'state', 'account_type',
                         'submitted', 'decided', 'reviewer', 'refunded_inr', 'receipt'])
        for i in items:
            writer.writerow([cell(v) for v in (
                i['reference'], i['order_id'], i['customer_name'], i['customer_email'], i['plan'], i['amount_paise'] / 100,
                i['state'], i['account_type'], when(i['submitted_at']) if i['submitted_at'] else '',
                when(i['decided_at']) if i['decided_at'] else '', i['decided_by'], i['refunded_paise'] / 100, i['receipt'])])
        return Response(out.getvalue(), media_type='text/csv', headers={
            'Cache-Control': 'no-store', 'Content-Disposition': 'attachment; filename="avara-pay.csv"'})

    # ---- money actions: reviewer session plus a fresh authenticator code

    def action_start(request: Request) -> str:
        email = _reviewer(request)
        limited(f'action:{email}', 30, 900)
        return email

    def under_review(con, order_id: int, now: int) -> dict:
        checkout = _checkout(con, order_id, now)
        if not checkout:
            raise HTTPException(404, 'Payment not found.')
        if checkout['state'] != 'under_review':
            raise HTTPException(409, f"This payment is already {checkout['state'].replace('_', ' ')}.")
        return checkout

    @app.post('/api/owner/pay/orders/{order_id}/approve')
    def approve(order_id: int, data: Approval, request: Request, background_tasks: BackgroundTasks):
        email = action_start(request)
        if not data.bank_checked:
            raise HTTPException(400, 'Check the money arrived in the merchant account first.')
        actor, ip = f'reviewer:{email}', store.client_ip(request)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            done = con.execute('SELECT r.number FROM pay_receipts r WHERE r.order_id=?', (order_id,)).fetchone()
            if done:  # asked twice: same answer, nothing changes
                return no_store({'message': 'Already approved.', 'receipt': done[0]})
            checkout = under_review(con, order_id, now)
            fresh(con, email, data.totp)
            proof = con.execute("SELECT id,utr_fingerprint,utr_cipher FROM pay_evidence WHERE order_id=? AND state='pending'",
                                (order_id,)).fetchone()
            if not proof:
                raise HTTPException(409, 'There is no screenshot waiting for this order.')
            if not hmac.compare_digest(proof[1], fingerprint('utr', data.utr)):
                raise HTTPException(409, 'The bank reference differs from the one submitted. Request a correction instead.')
            if data.amount_paise != checkout['amount_paise']:
                raise HTTPException(409, f"The amount must be exactly {rupees(checkout['amount_paise'])}. "
                                         'Request a correction or reject and refund.')
            order = _order(con, order_id, checkout['user_id'])
            if not on_buyers_computer(con, order_id):  # the plan would go to whoever signed in there since
                raise HTTPException(409, 'The computer in this order is not signed in to the buyer\'s account any more, so nothing '
                                         'was activated. Ask the buyer to sign in to AVARA on that computer, then approve; or '
                                         'reject and refund.')
            # A reviewed payment must not fail because the 48-hour code ran out while it waited.
            con.execute("UPDATE activation_codes SET expires_at=? WHERE code_hash=? AND status='pending' AND expires_at<=?",
                        (now + DAY, order[8], now))
            try:
                granted = store.grant_license_order(con, order_id, actor, 'upi_qr', f'UPI ending {data.utr[-4:]}', now)
            except store.LicenseError as exc:
                raise HTTPException(exc.status, f'{exc.message} If money was received, reject and refund it.') from None
            granted['plan_name'] = order[6]  # the sold name (Plus), as on the order
            account = con.execute('SELECT name,email FROM users WHERE id=?', (checkout['user_id'],)).fetchone()
            known = con.execute('SELECT segment FROM owner_account_segments WHERE user_id=?', (checkout['user_id'],)).fetchone()
            segment = 'internal_founder' if account[1].lower() in store.OWNER_EMAILS else data.account_type
            if segment == 'external' and known and str(known[0]).startswith('internal_'):
                segment = known[0]  # an approval never turns a founder or test account into a customer
            con.execute('INSERT INTO owner_account_segments(user_id,segment,reason,updated_at,updated_by) VALUES (?,?,?,?,?) '
                        'ON CONFLICT(user_id) DO UPDATE SET segment=excluded.segment, reason=excluded.reason, '
                        'updated_at=excluded.updated_at, updated_by=excluded.updated_by',
                        (checkout['user_id'], segment, 'Classified at payment approval', now, actor))
            event_id = f'pay_{order_id}'
            con.execute('INSERT INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,'
                        'occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reason,'
                        "recorded_at,recorded_by,verified_at,verified_by) VALUES (?,'app_order',?,?,'receipt',?,'INR',?,'verified',"
                        '?,?,?,?,?,?,?,?)',
                        (event_id, str(order_id), checkout['user_id'], checkout['amount_paise'], now,
                         seal(json.dumps({'utr': data.utr, 'evidence': proof[0]})), proof[1], f'pay:receipt:{order_id}',
                         'UPI credit confirmed in the merchant account', now, actor, now, actor))
            number = f"AVR-R-{datetime.fromtimestamp(now, IST):%Y%m%d}-{order_id}"
            snapshot = {'customer': account[0], 'plan': granted['plan_name'], 'term_days': order[7],
                        'amount_paise': checkout['amount_paise'], 'utr_last4': data.utr[-4:],
                        'reference': checkout['reference'], 'expires': granted['expires']}
            con.execute('INSERT INTO pay_receipts(number,order_id,payment_event_id,issued_at,snapshot) VALUES (?,?,?,?,?)',
                        (number, order_id, event_id, now, json.dumps(snapshot)))
            con.execute("UPDATE pay_checkouts SET state='approved', reason=NULL, updated=?, decided_at=?, decided_by=? "
                        'WHERE order_id=?', (now, now, email, order_id))
            con.execute("UPDATE pay_evidence SET state='approved', resolved_at=?, delete_after=? WHERE id=?",
                        (now, now + EVIDENCE_KEEP_SECONDS, proof[0]))
            store.audit(con, actor, 'pay_approved', f'license_order:{order_id}',
                        {'amount_paise': checkout['amount_paise'], 'receipt': number, 'account_type': segment}, ip)
            tell(con, f'approved:{order_id}', checkout['user_id'], 'pay_approved', f'Payment confirmed: {granted["plan_name"]}',
                 [f'We received {rupees(checkout["amount_paise"])}. {granted["plan_name"]} is active until '
                  f'{when(granted["expires"])}.', f'Receipt {number} is on your AVARA Pay page.',
                  'AVARA unlocks by itself the next time it checks.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': f"Approved. {granted['plan_name']} active until {when(granted['expires'])}.",
                         'receipt': number})

    def decide(order_id: int, data: Decision, request: Request, state: str) -> str:
        email = action_start(request)
        reason = data.reason.strip()
        if len(reason) < 5:
            raise HTTPException(400, 'Tell the customer why, in at least five characters.')
        actor = f'reviewer:{email}'
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            checkout = under_review(con, order_id, now)
            fresh(con, email, data.totp)
            order = _order(con, order_id, checkout['user_id'])
            if state == 'correction_requested' and checkout['corrections'] >= MAX_CORRECTIONS:
                raise HTTPException(409, 'This order has had too many corrections. Reject it and help by email.')
            con.execute("UPDATE pay_evidence SET state=?, resolved_at=?, delete_after=? WHERE order_id=? AND state='pending'",
                        ('rejected' if state == 'rejected' else 'replaced', now, now + EVIDENCE_KEEP_SECONDS, order_id))
            expires = now + REVIEW_HOLD_SECONDS
            con.execute('UPDATE pay_checkouts SET state=?, reason=?, corrections=corrections+?, updated=?, decided_at=?, '
                        'decided_by=?, expires_at=? WHERE order_id=?',
                        (state, reason, int(state == 'correction_requested'), now, now, email, expires, order_id))
            if state == 'rejected':
                con.execute("UPDATE license_orders SET status='rejected', decided_at=?, decided_by=?, note=? "
                            "WHERE id=? AND status='pending'", (now, actor[:80], reason, order_id))
                con.execute("UPDATE activation_codes SET status='rejected', used_at=? WHERE code_hash=? AND status='pending'",
                            (now, order[8]))
                title, first = 'Payment not verified', 'We could not verify your payment.'
                last = 'If money left your account, reply with your bank reference and we will check or refund it.'
            else:
                con.execute("UPDATE activation_codes SET expires_at=? WHERE code_hash=? AND status='pending'", (expires, order[8]))
                title, first = 'Please send your payment proof again', 'We need a corrected screenshot or reference.'
                last = 'Open your AVARA Pay page on a computer and scan the new upload QR within 7 days. Do not pay again.'
            store.audit(con, actor, 'pay_' + state, f'license_order:{order_id}', {'reason': reason}, store.client_ip(request))
            tell(con, f'{state}:{order_id}:{checkout["corrections"]}', checkout['user_id'], f'pay_{state}',
                 f'{title} ({checkout["reference"]})', [first, f'Reason: {reason}', last])
        return 'Rejected.' if state == 'rejected' else 'Correction requested.'

    @app.post('/api/owner/pay/orders/{order_id}/reject')
    def reject(order_id: int, data: Decision, request: Request, background_tasks: BackgroundTasks):
        message = decide(order_id, data, request, 'rejected')
        background_tasks.add_task(send_outbox)
        return no_store({'message': message})

    @app.post('/api/owner/pay/orders/{order_id}/request-correction')
    def request_correction(order_id: int, data: Decision, request: Request, background_tasks: BackgroundTasks):
        message = decide(order_id, data, request, 'correction_requested')
        background_tasks.add_task(send_outbox)
        return no_store({'message': message})

    @app.post('/api/owner/pay/orders/{order_id}/refund')
    def refund(order_id: int, data: Refund, request: Request, background_tasks: BackgroundTasks):
        """Records a refund already made at the bank. The plan is changed separately, on purpose."""
        email = action_start(request)
        reason = data.reason.strip()
        if len(reason) < 5:
            raise HTTPException(400, 'Give the reason for the refund.')
        actor, reference = f'reviewer:{email}', fingerprint('refund', data.bank_reference.upper())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            if con.execute('SELECT 1 FROM pay_refunds WHERE reference_fingerprint=?', (reference,)).fetchone():
                raise HTTPException(409, 'That bank reference is already recorded.')
            checkout = _checkout(con, order_id, now)
            if not checkout or checkout['state'] not in ('approved', 'rejected'):
                raise HTTPException(409, 'Refunds are recorded on approved or rejected payments.')
            already = int(con.execute('SELECT COALESCE(SUM(amount_paise),0) FROM pay_refunds WHERE order_id=?', (order_id,)).fetchone()[0])
            if already + data.amount_paise > checkout['amount_paise']:
                raise HTTPException(409, f"Only {rupees(checkout['amount_paise'] - already)} is left to refund.")
            fresh(con, email, data.totp)
            refund_id = 'payrefund_' + uuid.uuid4().hex
            con.execute('INSERT INTO pay_refunds(id,order_id,reference_fingerprint,amount_paise,reason,recorded_at,recorded_by) '
                        'VALUES (?,?,?,?,?,?,?)', (refund_id, order_id, reference, data.amount_paise, reason, now, actor))
            receipt_row = con.execute('SELECT payment_event_id FROM pay_receipts WHERE order_id=?', (order_id,)).fetchone()
            if receipt_row:  # money that was counted as revenue comes off it; a rejected payment never was
                con.execute('INSERT INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,'
                            'occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,'
                            "reverses_event_id,reason,recorded_at,recorded_by,verified_at,verified_by) VALUES (?,'app_order',?,?,"
                            "'refund',?,'INR',?,'verified',?,?,?,?,?,?,?,?,?)",
                            (refund_id, str(order_id), checkout['user_id'], data.amount_paise, now,
                             seal(json.dumps({'bank_reference': data.bank_reference})), reference, 'pay:refund:' + reference,
                             receipt_row[0], reason, now, actor, now, actor))
            store.audit(con, actor, 'pay_refund_recorded', f'license_order:{order_id}',
                        {'amount_paise': data.amount_paise, 'reason': reason}, store.client_ip(request))
            tell(con, refund_id, checkout['user_id'], 'pay_refund', f'Refund recorded ({checkout["reference"]})',
                 [f'A refund of {rupees(data.amount_paise)} was sent to you.', f'Reason: {reason}'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': 'Refund recorded. Change the plan separately if it should end.'})

    @app.post('/api/owner/pay/orders/{order_id}/dispute')
    def dispute(order_id: int, data: Decision, request: Request, disputed: bool = True):
        email = action_start(request)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            fresh(con, email, data.totp)
            changed = con.execute('UPDATE pay_evidence SET disputed=? WHERE order_id=? AND deleted_at IS NULL',
                                  (int(disputed), order_id)).rowcount
            store.audit(con, f'reviewer:{email}', 'pay_dispute_on' if disputed else 'pay_dispute_off',
                        f'license_order:{order_id}', {'reason': data.reason}, store.client_ip(request))
        return no_store({'message': f'{changed} screenshot(s) ' + ('held.' if disputed else 'released.')})

    @app.post('/api/owner/pay/settings')
    def settings(data: Settings, request: Request, background_tasks: BackgroundTasks):
        email = action_start(request)
        try:
            raw = base64.b64decode(data.qr_base64, validate=True)
        except ValueError:
            raise HTTPException(400, 'Choose the QR picture again.') from None
        image = clean_image(raw, keep_png=True)
        digest = hashlib.sha256(image).hexdigest()
        path = f'merchant/{digest}.png'
        if not _stored(path):  # the same picture uploaded again is already there
            storage('POST', path, image, 'image/png')
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            fresh(con, email, data.totp)
            version = con.execute('SELECT COALESCE(MAX(version),0)+1 FROM pay_settings').fetchone()[0]
            con.execute('INSERT INTO pay_settings(version,payee_name,vpa,qr_object,qr_sha256,created,created_by) VALUES (?,?,?,?,?,?,?)',
                        (version, data.payee_name.strip(), data.vpa.strip(), path, digest, now, email))
            store.audit(con, f'reviewer:{email}', 'pay_merchant_qr_changed', f'version:{version}',
                        {'vpa': data.vpa, 'sha256': digest}, store.client_ip(request))
            tell_reviewers(con, f'merchant:{version}', 'AVARA Pay: the merchant QR was changed',
                           [f'By {email} at {when(now)}.', f'UPI ID: {data.vpa}', 'If this was not you, switch AVARA Pay off now.'])
            live = merchant(con)
        background_tasks.add_task(send_outbox)
        return no_store({'sha256': digest, 'live': bool(live),
                         'message': 'Merchant QR is live.' if live else
                         f'Saved but not live. Set AVARA_PAY_QR_SHA256={digest} in Render to activate it.'})

    def _stored(path: str) -> bool:
        try:
            return bool(_storage_call('GET', path))
        except (OSError, HTTPError):
            return False

    @app.post('/api/owner/pay/cleanup')
    def run_cleanup(request: Request, apply: bool = False):
        """Dry run unless apply=true."""
        actor = store.owner_session(request)
        if apply:
            actor = f'reviewer:{_reviewer(request)}'
        result = cleanup(apply)
        if apply:
            store.record(actor, 'pay_cleanup', None, result, store.client_ip(request))
        return no_store({'applied': apply, **result})


def daily_cleanup() -> dict:
    """Deletes by default: the 30-day promise must not depend on another feature's retention switch."""
    return cleanup(os.getenv('AVARA_PAY_CLEANUP', '').strip().lower() != 'dry-run')


def outbox_loop() -> None:
    """Retries after restarts and provider outages, and runs the screenshot deletion once a day."""
    due = time.time() + 120
    while True:
        time.sleep(60)
        send_outbox()
        if time.time() >= due:
            due = time.time() + DAY
            try:
                logger.info('pay retention: %s', daily_cleanup())
            except Exception as exc:  # database details may be private
                logger.warning('pay retention failed (%s)', type(exc).__name__)
