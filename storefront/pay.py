"""AVARA Pay: merchant UPI QR, phone screenshot upload, and reviewed activation.

A screenshot never activates anything. From the signed-in Owner dashboard or phone app, a named authorised person checks the
bank, types what the bank shows and confirms that exact decision with a passkey (or an approval password until they have
one); the plan, ledger entry, receipt, audit entry and emails are then written in one transaction.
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
import time
import uuid
import warnings
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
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
CONFIRM_SECONDS = 180
MAX_PASSKEYS = 10
RECOVERY_WAIT = 24 * 3600  # time for a device that still exists, or somebody reading the mailbox, to stop a recovery
RECOVERY_OPEN = 48 * 3600  # then it must be finished, or it lapses and the old devices carry on
RECOVERING = ('recovery', 'supervised')  # the two ways to finish one: the warning emails went out, or the hosting account's holder agreed
SETUP_SECONDS = 30 * 60
SETUP_KIND = 'pay_setup_code'  # the only queued email that carries a secret: its text is encrypted, and wiped once it is of no use
UNSENT = "SELECT COUNT(*) FROM pay_outbox WHERE status='failed' AND COALESCE(error,'') NOT IN ('Withdrawn','Replaced by a newer code')"
CODE_WIPED = 'A one-time setup code. The code itself is never kept.'
PAUSED = 'Changes are paused because a device recovery is open. Finish it or cancel it first.'
# What still works in the Owner pages during a recovery: signing in, setting up, the recovery itself and looking things up. Anything new is paused.
DURING_RECOVERY = re.compile(r'/api/owner/(login|logout|passkey/(start|finish)|pay/(setup/(code|start|finish)|recovery/(start|cancel)|customers|settings/check)'
                             r'|(early-access|payments|customers)/search|accounts/delete-preview|mobile/(login|logout|customers/search))')
VPA = r'[A-Za-z0-9._-]{2,64}@[A-Za-z0-9.-]{2,64}'
OPEN_STATES = ('awaiting_upload', 'correction_requested')
LOCKED_STATES = ('under_review', 'correction_requested')  # money may have moved: nothing else may decide these
TABLES = ('pay_reviewers', 'pay_passkeys', 'pay_challenges', 'pay_checkouts', 'pay_upload_tokens', 'pay_evidence',
          'pay_receipts', 'pay_refunds', 'pay_outbox', 'pay_settings', 'owner_payment_events', 'owner_account_segments')

SQLITE_SCHEMA = '''
CREATE TABLE IF NOT EXISTS pay_reviewers (
  email TEXT PRIMARY KEY, salt BLOB, password BLOB, state TEXT NOT NULL CHECK(state IN ('invited','active','revoked')),
  code_hash TEXT, code_expires INTEGER NOT NULL DEFAULT 0, code_tries INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pay_passkeys (
  credential_id TEXT PRIMARY KEY, email TEXT NOT NULL REFERENCES pay_reviewers(email), public_key BLOB NOT NULL,
  sign_count INTEGER NOT NULL, created INTEGER NOT NULL, last_used INTEGER);
CREATE TABLE IF NOT EXISTS pay_challenges (
  id TEXT PRIMARY KEY, session_hash TEXT NOT NULL, action_hash TEXT NOT NULL, challenge TEXT NOT NULL, expires INTEGER NOT NULL);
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


def cash_enabled() -> bool:
    """Cash the Owner records by hand. Its own switch: it never opens online payments, and they never open it."""
    return os.getenv('AVARA_PAY_CASH', '').strip() == '1'


def uploads_enabled() -> bool:
    return os.getenv('AVARA_PAY_UPLOADS', '1').strip() != '0'


def pilot_allows(email: str) -> bool:
    pilot = {item.strip().lower() for item in os.getenv('AVARA_PAY_PILOT', '').split(',') if item.strip()}
    return not pilot or email.strip().lower() in pilot


def reviewer_emails() -> set[str]:
    return {item.strip().lower() for item in os.getenv('AVARA_PAY_REVIEWERS', '').split(',') if item.strip()}


def recovery_hash(code: str) -> str:
    """A written recovery code is 130 random bits, so a plain hash cannot be guessed back. See owner_recovery_codes.py."""
    return hashlib.sha256(b'avara-owner-recovery-v1:' + re.sub(r'[^A-Z2-7]', '', code.upper()).encode()).hexdigest()


def supervisor_hash(request_number: str, code: str) -> str:
    """What the hosting account's holder saves in Render to agree to one recovery. It fits only that recovery and that code."""
    return hashlib.sha256(f'avara-owner-supervisor-v1:{request_number.strip().lower()}:{recovery_hash(code)}'.encode()).hexdigest()


def recovery_hashes() -> set[str]:
    return {item.strip() for item in os.getenv('AVARA_OWNER_RECOVERY_HASHES', '').split(',') if re.fullmatch(r'[0-9a-f]{64}', item.strip())}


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

def read_upi_qr(image: bytes) -> dict:
    """Who a merchant QR really pays. The picture is the only source, so a QR for somebody else cannot be saved by mistake.

    shortcut: only plain upi:// codes are read, not the older bank format; add it if the merchant's bank still prints those.
    """
    import zxingcpp
    from PIL import Image
    found = zxingcpp.read_barcodes(Image.open(io.BytesIO(image)).convert('L'), formats=zxingcpp.BarcodeFormat.QRCode)
    texts = {code.text for code in found}
    if len(texts) != 1:
        raise HTTPException(400, 'That picture shows more than one QR code. Crop it to your merchant QR.' if texts else
                            'No QR code was found in that picture. Choose a clear picture that shows only your QR.')
    link = urlsplit(texts.pop().strip())
    values = {k.lower(): v[0].strip() for k, v in parse_qs(link.query).items()}
    vpa = values.get('pa', '')
    if link.scheme.lower() != 'upi' or not re.fullmatch(VPA, vpa):
        raise HTTPException(400, 'That QR is not a UPI payment QR. Download the QR from your bank or UPI business app.')
    if values.get('am'):
        raise HTTPException(400, 'That QR has a fixed amount in it. Use the QR that lets the customer enter the amount.')
    return {'vpa': vpa, 'payee_name': values.get('pn', '')[:80]}


def enqueue(con, key: str, user_id, to_email: str, kind: str, subject: str, body: str) -> None:
    """Written in the same transaction as the event. The key makes a repeat of the event a no-op."""
    now = int(time.time())
    con.execute("INSERT INTO pay_outbox(id,user_id,to_email,kind,subject,body,status,next_attempt,created) "
                "VALUES (?,?,?,?,?,?,'pending',?,?) ON CONFLICT(id) DO NOTHING",
                (key[:160], user_id, to_email, kind, subject[:200], body[:20000], now, now))


def _wipe_setup_codes(con, why: str, created_by: int, email: str | None = None) -> None:
    """Codes that can no longer be used are not sent any more, and their text goes. The row stays as a record."""
    con.execute("UPDATE pay_outbox SET status='failed', error=?, body=? WHERE kind=? AND status IN ('pending','sending') AND created<=? "
                'AND to_email=COALESCE(?,to_email)', (why, CODE_WIPED, SETUP_KIND, created_by, email))


def tell(con, key: str, user_id: int, kind: str, subject: str, lines: list[str]) -> None:
    row = con.execute('SELECT name,email FROM users WHERE id=?', (user_id,)).fetchone()
    if row and not _store.deleted_placeholder(row[1]):
        body = '\n'.join([f'Hi {row[0]},', '', *lines, '', f'Questions? Write to {_store.OWNER_CONTACT_EMAIL}.', '', 'AVARA'])
        enqueue(con, key, user_id, row[1], kind, subject, body)


def tell_reviewers(con, key: str, subject: str, lines: list[str]) -> None:
    for email in sorted(reviewer_emails()):
        enqueue(con, f'{key}:{email}', None, email, 'pay_admin', subject, '\n'.join(lines))


def send_outbox(limit: int = 20) -> int:
    """Send what is due. A row is claimed before sending, so two workers never send it together. Nothing else reads the queued texts.

    shortcut: if the process dies between the provider accepting and the row being marked, that one email repeats.
    """
    sent = 0
    try:
        with _store.db() as con:
            if not ready(con):
                return 0
            now = int(time.time())
            _wipe_setup_codes(con, 'Expired', now - SETUP_SECONDS)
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
                _store._send_text_email(to_email, subject, unseal(body) if kind == SETUP_KIND else body, transport)
            except Exception as exc:  # any provider failure is retried, never raised into the loop
                error = type(exc).__name__
            now = int(time.time())
            with _store.db() as con:
                if error is None:
                    con.execute("UPDATE pay_outbox SET status='sent', sent_at=?, error=NULL WHERE id=?", (now, key))
                    sent += 1
                else:  # a code withdrawn meanwhile is already 'failed' and stays so
                    con.execute("UPDATE pay_outbox SET status=?, next_attempt=?, error=? WHERE id=? AND status='sending'",
                                ('failed' if attempts >= 7 else 'pending', now + min(6 * 3600, 60 * 2 ** attempts), error, key))
                if kind == SETUP_KIND and (error is None or attempts >= 7):
                    con.execute('UPDATE pay_outbox SET body=? WHERE id=?', (CODE_WIPED, key))
                if _store.licensing_ready(con):
                    con.execute('INSERT INTO email_log(at,user_id,to_email,kind,subject,status,error,ref,body) '
                                'VALUES (?,?,?,?,?,?,?,?,?)', (now, user_id, to_email, kind, subject,
                                                               'sent' if error is None else 'failed', error, key,
                                                               CODE_WIPED if kind == SETUP_KIND else _store.hide_codes(body)))
    except Exception as exc:  # database details may be private
        logger.warning('Payment email outbox failed (%s)', type(exc).__name__)
    return sent


# ------------------------------------------------------------------ retention

CLEANUP_DUE = ("SELECT id,object_path,state FROM pay_evidence WHERE deleted_at IS NULL AND disputed=0 AND "
               "((delete_after IS NOT NULL AND delete_after<=?) OR (state IN ('uploading','replaced') AND submitted_at<=?))")


def cleanup(apply: bool, now: int | None = None, reviewer: str | None = None) -> dict:
    """Delete screenshots past their date (never disputed ones) and uploads that were never finished.
    A person who asked for it must still be allowed to at every single deletion."""
    now = int(now or time.time())
    with _store.db() as con:
        if not ready(con):
            return {'expired_screenshots': 0, 'unfinished_uploads': 0}
        due = con.execute(CLEANUP_DUE, (now, now - ORPHAN_SECONDS)).fetchall()
    result = {'expired_screenshots': 0, 'unfinished_uploads': 0}
    for evidence_id, path, state in due:
        if apply:
            # Under the lock, so a dispute, a recovery or a removed passkey that came first still saves the picture.
            # shortcut: the lock is held for one storage call, at most 20 seconds; claim rows in a column of their own if hundreds are ever due.
            with _store.db() as con:
                con.execute('BEGIN IMMEDIATE')
                if reviewer:
                    authorise(con, reviewer)
                if not con.execute(CLEANUP_DUE + ' AND id=?', (now, now - ORPHAN_SECONDS, evidence_id)).fetchone():
                    continue
                try:
                    storage('DELETE', path)
                except HTTPException:
                    continue  # tried again tomorrow
                con.execute('UPDATE pay_evidence SET deleted_at=? WHERE id=?', (now, evidence_id))
                if reviewer:
                    _store.audit(con, f'reviewer:{reviewer}', 'pay_screenshot_deleted', f'evidence:{evidence_id}', None, None)
        result['expired_screenshots' if state in ('approved', 'rejected') else 'unfinished_uploads'] += 1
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


# A customer who chose cash: nothing is paid or active until the Owner records the money. One value to bind: now.
CASH_DUE = "(c.state='awaiting_upload' AND o.payment_method='cash' AND o.status='pending' AND c.expires_at>?)"


def waiting_count(con) -> int | None:
    return con.execute('SELECT COUNT(*) FROM pay_checkouts c JOIN license_orders o ON o.id=c.order_id '
                       f"WHERE c.state='under_review' OR {CASH_DUE}", (int(time.time()),)).fetchone()[0] if ready(con) else None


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
                      "submitted_at,decided_at,(SELECT o.payment_method='cash' FROM license_orders o WHERE o.id=order_id) "
                      'FROM pay_checkouts WHERE order_id=?', (order_id,)).fetchone()
    if not row:
        return None
    return dict(zip(('order_id', 'user_id', 'reference', 'amount_paise', 'state', 'reason', 'corrections', 'late',
                     'created', 'expires_at', 'submitted_at', 'decided_at', 'cash'), row))


def _can_upload(checkout: dict, order, now: int) -> bool:
    if order[1] != 'pending' or order[4] != 'pending':  # approved, rejected or replaced: nothing can activate it
        return False
    if checkout['cash'] and checkout['state'] == 'awaiting_upload':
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
    if checkout['cash'] and checkout['state'] == 'awaiting_upload':
        message = 'Give the exact amount in cash to the AVARA team and tell them this order number. Your plan starts when they confirm it.'
    return {'order_id': checkout['order_id'], 'reference': checkout['reference'], 'plan': order[6], 'term_days': order[7],
            'amount_paise': checkout['amount_paise'], 'amount': rupees(checkout['amount_paise']),
            'state': checkout['state'], 'cash': bool(checkout['cash']), 'message': message, 'reason': checkout['reason'], 'late': bool(checkout['late']),
            'created': checkout['created'], 'expires_at': checkout['expires_at'],
            'submitted_at': checkout['submitted_at'], 'decided_at': checkout['decided_at'],
            'receipt': receipt[0] if receipt else None, 'can_upload': uploads_enabled() and _can_upload(checkout, order, now)}


def new_reference() -> str:
    return 'AVP-' + ''.join(secrets.choice('23456789ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(8))


def customer_computers(con, user_ids: list[int], now: int) -> dict[int, list[dict]]:
    """Each customer's computers: the one with a working paid plan first, then the most recently used."""
    found = {user_id: [] for user_id in user_ids}
    for r in con.execute('SELECT i.id,i.platform,i.last_seen,p.name,p.price_inr,e.state,e.expires_at,e.plan_id,e.starts_at,e.paused_at,i.user_id '
                         'FROM app_installations i LEFT JOIN entitlements e ON e.installation_id=i.id LEFT JOIN plans p ON p.id=e.plan_id '
                         f"WHERE i.user_id IN ({','.join('?' * len(user_ids)) or 'NULL'}) ORDER BY i.last_seen DESC", tuple(user_ids)).fetchall():
        found[r[10]].append({'id': r[0], 'platform': r[1], 'last_seen': r[2], 'plan': None if not r[3] else {
            'name': _store.licensing.plan_label(r[3]), 'paid': r[4] > 0, 'state': 'expired' if r[5] == 'active' and r[6] <= now else r[5],
            'expires_at': r[6], 'plan_id': r[7], 'starts_at': r[8], 'paused_at': r[9]}})
    for computers in found.values():
        computers.sort(key=lambda c: not (c['plan'] and c['plan']['paid'] and c['plan']['state'] in ('active', 'paused')))
    return found


def saved_merchant(con) -> dict | None:
    """The newest saved merchant QR. `live`: customers may see it. On Render its hash must also be pinned in the
    environment for that, so nobody can swap the QR from the website alone."""
    row = con.execute('SELECT version,payee_name,vpa,qr_object,qr_sha256,created FROM pay_settings ORDER BY version DESC LIMIT 1').fetchone()
    if not row:
        return None
    pin = os.getenv('AVARA_PAY_QR_SHA256', '').strip().lower()
    return {'version': row[0], 'payee_name': row[1], 'vpa': row[2], 'object': row[3], 'sha256': row[4], 'created': row[5],
            'live': pin == row[4] or not pin and os.getenv('RENDER') != 'true'}


def merchant(con) -> dict | None:
    """The QR customers pay to: nothing until it is live."""
    shop = saved_merchant(con)
    return shop if shop and shop['live'] else None


# ------------------------------------------------------------------ who may see and decide

def _owner(request: Request, phone: bool = False) -> str:
    """The signed-in Owner. The phone app's own session is accepted only on the routes that say so."""
    if phone:
        token = request.cookies.get(_store.OWNER_COOKIE, '')
        if token and len(token) <= 128 and _store.owner_role(request, token) == 'mobile':
            if request.method not in ('GET', 'HEAD') and not hmac.compare_digest(
                    request.headers.get('x-csrf-token', ''), _store.owner_csrf(token)):
                raise HTTPException(403, 'Security check failed. Reload the Owner app and try again.')
            return 'owner:mobile'
    return _store.owner_session(request)


def _signed_in_owner(request: Request, phone: bool = True) -> str:
    """Passkeys are managed only from a signed-in page. The Owner key sent as a header is for scripts and is refused here."""
    if request.headers.get('authorization'):
        raise HTTPException(403, 'Sign in on the Owner page to manage passkeys.')
    return _owner(request, phone)


class Confirm(BaseModel):
    email: str = Field(default='', max_length=200)
    password: str = Field(default='', max_length=200)
    challenge_id: str = Field(default='', max_length=64)
    credential: dict | None = None


class Signed(BaseModel):
    confirm: Confirm | None = None


class ConfirmNeeded(Exception):
    """The decision is valid but nobody has confirmed it yet. Answered with 428 and a challenge for exactly this request."""


def passkey_site() -> tuple[str, str] | None:
    """(relying party, origin) where browsers allow passkeys: an HTTPS name, or localhost while testing."""
    site = urlsplit(os.getenv('AVARA_STORE_PUBLIC_URL', '').strip())
    host = site.hostname or ''
    named = site.scheme == 'https' and not re.fullmatch(r'[\d.]+|.*:.*', host)
    return (host, f'{site.scheme}://{site.netloc}') if host and (named or host == 'localhost') else None


def _webauthn():
    try:
        import webauthn
        from webauthn.helpers import structs
    except ImportError:
        raise HTTPException(503, 'Passkey support is not installed on this server.') from None
    return webauthn, structs


def _session_hash(request: Request) -> str:
    return hashlib.sha256((request.cookies.get(_store.OWNER_COOKIE) or request.headers.get('authorization', '')).encode()).hexdigest()


def _action_hash(request: Request, data: Signed) -> str:
    """Ties a confirmation to one route, one order and the exact values in the form."""
    return hashlib.sha256(f'{request.url.path}?{request.url.query}\n{data.model_dump_json(exclude={"confirm"})}'.encode()).hexdigest()


def _new_challenge(request: Request, action_hash: str, challenge: bytes) -> str:
    now, challenge_id = int(time.time()), secrets.token_urlsafe(24)
    with _store.db() as con:
        con.execute('DELETE FROM pay_challenges WHERE expires<=?', (now,))
        con.execute('INSERT INTO pay_challenges(id,session_hash,action_hash,challenge,expires) VALUES (?,?,?,?,?)',
                    (challenge_id, _session_hash(request), action_hash, base64.b64encode(challenge).decode(), now + CONFIRM_SECONDS))
    return challenge_id


def _take_challenge(request: Request, challenge_id: str, action_hash: str) -> bytes | None:
    """Gone once read, so one confirmation can never be used twice."""
    with _store.db() as con:
        row = con.execute('DELETE FROM pay_challenges WHERE id=? AND session_hash=? AND action_hash=? AND expires>? RETURNING challenge',
                          (challenge_id, _session_hash(request), action_hash, int(time.time()))).fetchone()
    return base64.b64decode(row[0]) if row else None


def approvers(con) -> list[dict]:
    return [{'email': r[0], 'passkeys': r[1]} for r in con.execute(
        "SELECT r.email,(SELECT COUNT(*) FROM pay_passkeys k WHERE k.email=r.email) FROM pay_reviewers r WHERE r.state='active' "
        'ORDER BY r.email').fetchall() if r[0] in reviewer_emails()]


def device_id(credential_id: str) -> str:
    return hashlib.sha256(credential_id.encode()).hexdigest()[:16]


def devices(con) -> dict[str, list[dict]]:
    """Each person's passkeys. The device's name is in the permanent audit entry written when it was set up."""
    names = {}
    for (detail,) in con.execute("SELECT detail FROM audit_log WHERE action='pay_reviewer_enrolled' AND detail IS NOT NULL").fetchall():
        detail = json.loads(detail)
        names[detail.get('id')] = detail.get('device')
    found = {}
    for credential_id, email, created, last_used in con.execute(
            'SELECT credential_id,email,created,last_used FROM pay_passkeys ORDER BY created').fetchall():
        key = device_id(credential_id)
        found.setdefault(email, []).append({'id': key, 'name': names.get(key) or 'Device', 'created': created, 'last_used': last_used})
    return found


def recovery(con) -> dict | None:
    """The one open recovery. It lives among the challenges, so it ends by itself; no session can answer it as a challenge."""
    row = con.execute("SELECT session_hash,challenge,expires FROM pay_challenges WHERE id='recovery' AND expires>?",
                      (int(time.time()),)).fetchone()
    if not row:
        return None
    found = {**json.loads(row[1]), 'code': row[0], 'expires': row[2]}
    # The day of waiting protects nobody who was not warned: it counts from the moment the mail service took the last warning.
    # shortcut: "took" is all the server learns; an address that bounces later is not seen. Read the provider's delivery events if that matters.
    warned = con.execute('SELECT status,sent_at FROM pay_outbox WHERE id LIKE ?', (f"recovery-started:{found['code'][:32]}:%",)).fetchall()
    states = {r[0] for r in warned}
    found['notices'] = 'sent' if states == {'sent'} else 'waiting' if states and 'failed' not in states else 'failed'
    found['ready_at'] = max(r[1] for r in warned) + RECOVERY_WAIT if found['notices'] == 'sent' else None
    found['supervised_at'] = found['started'] + RECOVERY_WAIT
    found['request'] = fingerprint('recovery-request', f"{found['code']}:{found['started']}")[:12]
    return found


def paused_by_recovery(con) -> None:
    if ready(con) and recovery(con):
        raise HTTPException(409, PAUSED)


def owner_change(request: Request, data: Signed | None = None) -> tuple[str | None, str]:
    """How every Owner change to plans, orders, accounts, commissions or what customers receive starts: who confirmed it, and the name for
    the audit log. A stolen Owner sign-in or key alone gets only as far as the question for a passkey."""
    reviewer = start_decision(request, data or Signed())
    return reviewer, f'reviewer:{reviewer}'


def begin_change(con, reviewer: str | None) -> None:
    """The second half of owner_change(): under the lock that a recovery and an approval also take, and before anything is read or written."""
    con.execute('BEGIN IMMEDIATE')
    authorise(con, reviewer)


def pause_owner_changes(request) -> None:
    """For every signed-in Owner request, so a route nobody thought of is paused too. begin_change() repeats it under the lock."""
    path = getattr(getattr(request, 'url', None), 'path', '')
    if str(getattr(request, 'method', 'GET')).upper() not in ('GET', 'HEAD', 'OPTIONS') and not DURING_RECOVERY.fullmatch(path):
        with _store.db() as con:
            paused_by_recovery(con)


def _trusted_state(con) -> str:
    """Differs after a passkey is added or removed, and after somebody gains or loses the right to approve."""
    keys = sorted(list(r) for r in con.execute('SELECT credential_id,email FROM pay_passkeys').fetchall())
    return fingerprint('trusted', json.dumps([keys, [p['email'] for p in approvers(con)]]))[:32]


def _grant_mac(email: str, by: str, state: str, expires: int, code: str) -> str:
    return fingerprint('enroll', '|'.join((email, by, state, str(expires), code)))


def _grant_holds(con, email: str, by: str, state: str) -> bool:
    """Whether whatever allowed this setup code still stands: nobody has a passkey, a recovery, or one trusted passkey."""
    if state != _trusted_state(con):
        return False
    open_recovery = recovery(con)
    if by == 'recovery':
        return bool(open_recovery and open_recovery['email'] == email and open_recovery['ready_at'] and open_recovery['ready_at'] <= time.time())
    rows = con.execute('SELECT credential_id,email FROM pay_passkeys').fetchall()
    if by == 'first':
        return not rows
    return not open_recovery and any(device_id(r[0]) == by and r[1] in {p['email'] for p in approvers(con)} for r in rows)


def _withdraw(con, request: Request) -> None:
    """After a passkey was removed or a recovery moved: no code, question or other sign-in from before stays usable."""
    con.execute('UPDATE pay_reviewers SET code_hash=NULL, code_expires=0')
    _wipe_setup_codes(con, 'Withdrawn', int(time.time()))
    con.execute("DELETE FROM pay_challenges WHERE id<>'recovery'")
    con.execute('DELETE FROM owner_sessions WHERE token_hash<>?', (_session_hash(request),))


def confirm_options(request: Request, action_hash: str) -> dict:
    with _store.db() as con:
        people = approvers(con)
        keys = [r[0] for r in con.execute('SELECT credential_id,email FROM pay_passkeys').fetchall()
                if r[1] in {p['email'] for p in people}]
    site, found = passkey_site(), {'people': people}
    if site and keys:
        webauthn, structs = _webauthn()
        options = webauthn.generate_authentication_options(
            rp_id=site[0], timeout=60_000, user_verification=structs.UserVerificationRequirement.REQUIRED,
            allow_credentials=[structs.PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(k)) for k in keys])
        found.update(origin=site[1], challenge_id=_new_challenge(request, action_hash, options.challenge),
                     publicKey=json.loads(webauthn.options_to_json(options)))
    return found


class Reviewer(str):
    """The email of whoever confirmed, with the passkey and the sign-in that did it: when either ends, so does what it just confirmed."""
    credential = session = None


def device_limit(bucket: str, limit: int, window: int) -> bool:
    """A limit that never stands between a device that still works and Cancel recovery: a passkey's answer cannot be guessed, and a used-up
    limit must not help whoever started the recovery. Returns whether the limit still had room."""
    try:
        _store.rate_limit(bucket, limit, window)
    except HTTPException:
        with _store.db() as con:
            if not (ready(con) and recovery(con)):
                raise
        return False
    return True


def confirmed(request: Request, data: Signed) -> str | None:
    """Who confirmed exactly this request, or None when nobody has yet. Runs before the money transaction, so a wrong or
    reused confirmation is spent and counted even though nothing else is written."""
    limit = device_limit if request.url.path == '/api/owner/pay/recovery/cancel' else _store.rate_limit
    limit(f'pay-action:{_session_hash(request)[:16]}', 60, 900)  # a decision is two calls
    proof = data.confirm
    if proof is None:
        return None
    limit(f'pay-confirm-ip:{_store.client_ip(request)}', 30, 900)
    if proof.credential is None:
        person = _password_confirmed(proof)
    else:
        person = _passkey_owner(proof.credential, _take_challenge(request, proof.challenge_id, _action_hash(request, data)))
    person.session = None if request.headers.get('authorization') else _session_hash(request)
    return person


def start_decision(request: Request, data: Signed, phone: bool = False) -> str | None:
    """Every approval begins here and ends with authorise(), on every Owner screen."""
    _owner(request, phone)
    with _store.db() as con:
        require_ready(con)
    request.state.pay_action = _action_hash(request, data)
    return confirmed(request, data)


def _passkey_owner(credential: dict, challenge: bytes | None) -> str:
    """Whose passkey answered this challenge, with Face ID, a fingerprint or a PIN really used."""
    refused = HTTPException(403, 'The passkey was not accepted or took too long. Try again.')
    site, credential_id = passkey_site(), credential.get('id')
    if not challenge or not site or not isinstance(credential_id, str):
        raise refused
    with _store.db() as con:
        row = con.execute('SELECT email,public_key,sign_count FROM pay_passkeys WHERE credential_id=?', (credential_id,)).fetchone()
    if not row:
        raise refused
    webauthn, _structs = _webauthn()
    try:
        checked = webauthn.verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=site[0], expected_origin=site[1],
            credential_public_key=bytes(row[1]), credential_current_sign_count=row[2], require_user_verification=True)
    except Exception:  # the library raises many types; none may reveal or allow anything
        raise refused from None
    with _store.db() as con:
        con.execute('UPDATE pay_passkeys SET sign_count=?, last_used=? WHERE credential_id=?',
                    (checked.new_sign_count, int(time.time()), credential_id))
    person = Reviewer(row[0])
    person.credential = credential_id
    return person


def _password_confirmed(proof: Confirm) -> Reviewer:
    email = proof.email.strip().lower()
    failures = f'pay-confirm-fail:{email[:80]}'
    if _store.rate_limit_hits(failures, 900) >= 5:
        raise HTTPException(429, 'Too many wrong passwords. Wait 15 minutes and try again.')
    with _store.db() as con:
        row = con.execute("SELECT salt,password FROM pay_reviewers WHERE email=? AND state='active'", (email,)).fetchone()
        has_passkey = con.execute('SELECT 1 FROM pay_passkeys WHERE email=?', (email,)).fetchone()
    if has_passkey or os.getenv('RENDER') == 'true':  # the password exists for local practice without HTTPS
        raise HTTPException(403, 'Use your passkey. A password cannot approve here.')
    if not (row and row[1] and email in reviewer_emails()
            and hmac.compare_digest(bytes(row[1]), _store._hash_password(proof.password, bytes(row[0])))):
        _store.rate_limit(failures, 5, 900)
        raise HTTPException(403, 'Wrong approval password.')
    return Reviewer(email)


def still_signed_in(con, session: str) -> None:
    """Under the lock: a sign-in that ended while the request was on its way changes nothing any more."""
    if not con.execute('SELECT 1 FROM owner_sessions WHERE token_hash=? AND expires>?', (session, int(time.time()))).fetchone():
        raise HTTPException(401, 'You were signed out meanwhile. Nothing was changed. Sign in and try again.')


def authorise(con, email: str | None, recovering: bool = False) -> None:
    """Last step before the first write, inside the money transaction and after its BEGIN IMMEDIATE: somebody confirmed and is still authorised.
    An open recovery stops everything except signing in and cancelling it."""
    if not recovering and recovery(con):
        raise HTTPException(409, PAUSED)
    if email is None:
        raise ConfirmNeeded
    if email not in reviewer_emails() or not con.execute(
            "SELECT 1 FROM pay_reviewers WHERE email=? AND state='active'", (email,)).fetchone():
        raise HTTPException(403, 'This person may not decide payments any more.')
    used = getattr(email, 'credential', None)
    if used and not con.execute('SELECT 1 FROM pay_passkeys WHERE credential_id=? AND email=?', (used, str(email))).fetchone():
        raise HTTPException(403, 'This passkey was removed. Nothing was changed.')
    if getattr(email, 'session', None):
        still_signed_in(con, email.session)


class PasskeySignIn(BaseModel):
    role: str = Field(pattern=r'^(full|mobile)$')


class PasskeyAnswer(PasskeySignIn):
    challenge_id: str = Field(max_length=64)
    credential: dict


class ApproverEmail(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class RecoveryCode(ApproverEmail):
    recovery_code: str = Field(min_length=26, max_length=64)


class SetupRequest(ApproverEmail, Signed):
    recovery_code: str = Field(default='', max_length=64)


class SetupCode(ApproverEmail):
    code: str = Field(min_length=6, max_length=64)


class SetupFinish(SetupCode):
    device: str = Field(default='', pattern=r'^[A-Za-z0-9 ,]{0,40}$')  # "Mac, Safari": only a label for the device list
    password: str = Field(default='', max_length=200)
    challenge_id: str = Field(default='', max_length=64)
    credential: dict | None = None


class DeviceRemoval(Signed):
    device: str = Field(pattern=r'^[0-9a-f]{16}$')


class AccessRemoval(ApproverEmail, Signed):
    pass


class Decision(Signed):
    reason: str = Field(default='', max_length=500)


class Approval(Decision):
    utr: str = Field(pattern=r'^\d{12}$')
    amount_paise: int = Field(gt=0, le=10_000_000)
    account_type: str = Field(pattern=r'^(external|internal_founder|internal_test)$')
    bank_checked: bool


class Cash(Signed):
    user_id: int = Field(gt=0)
    plan_id: str = Field(pattern=r'^[a-z_]{2,40}$')
    amount_paise: int = Field(gt=0, le=10_000_000)
    installation_id: str = Field(min_length=1, max_length=80)
    account_type: str = Field(default='external', pattern=r'^(external|internal_founder|internal_test)$')
    cash_received: bool
    again: bool = False  # a second cash payment for the same plan on the same day
    seen_version: str = Field(pattern=r'^(none|[0-9a-f]{20})$')  # the whole plan record the page showed; the passkey signs it too
    request_id: str = Field(pattern=r'^[A-Za-z0-9-]{16,64}$')


class CustomerSearch(BaseModel):
    q: str = Field(default='', max_length=120)
    page: int = Field(default=1, ge=1, le=10000)


class QrPicture(BaseModel):
    qr_base64: str = Field(min_length=100, max_length=7_000_000)


class Refund(Decision):
    amount_paise: int = Field(gt=0, le=10_000_000)
    bank_reference: str = Field(pattern=r'^[A-Za-z0-9]{6,35}$')


class Settings(Decision):
    payee_name: str = Field(min_length=2, max_length=80)
    vpa: str = Field(pattern=f'^{VPA}$')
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

    @app.get('/owner/pay.css')
    def owner_pay_style():
        return page('owner/pay.css', 'text/css')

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
                    reference = new_reference()
                    con.execute('INSERT INTO pay_checkouts(order_id,user_id,reference,amount_paise,state,created,updated,expires_at) '
                                "VALUES (?,?,?,?,'awaiting_upload',?,?,?)",
                                (order_id, user_id, reference, order[3] * 100, now, now, order[5]))
                    store.audit(con, f'user:{user_id}', 'pay_checkout_created', f'license_order:{order_id}')
                checkout = _checkout(con, order_id, now)
            view = _view(con, checkout, order, now)
        return no_store(view)

    @app.get('/api/pay/orders/{order_id}')
    def status(order_id: int, request: Request):
        user_id, _name, email = store.session(request)  # status stays readable when Pay is switched off
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            order = _order(con, order_id, user_id)
            checkout = _checkout(con, order_id, now)
            if not checkout:
                raise HTTPException(404, 'Order not found.')
            view = _view(con, checkout, order, now)
            shop = merchant(con) if enabled() and pilot_allows(email) else None  # off: show nowhere to send money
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

    @app.post('/api/pay/orders/{order_id}/pay-by/{method}')
    def pay_by(order_id: int, method: Literal['cash', 'upi'], request: Request):
        """Choosing cash only tells the Owner to expect it. It records no money and activates nothing."""
        user_id, name, _email = customer(request)
        limited(f'pay-by:{user_id}', 30, 3600)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            order = _order(con, order_id, user_id)
            checkout = _checkout(con, order_id, now)
            if not checkout or checkout['state'] != 'awaiting_upload' or order[1] != 'pending' or order[4] != 'pending':
                raise HTTPException(409, 'This order is not waiting to be paid.')
            if bool(checkout['cash']) != (method == 'cash'):
                con.execute("UPDATE license_orders SET payment_method=? WHERE id=? AND status='pending'",
                            ('cash' if method == 'cash' else 'manual', order_id))
                con.execute('UPDATE pay_upload_tokens SET expires_at=? WHERE order_id=? AND used_at IS NULL', (now, order_id))
                store.audit(con, f'user:{user_id}', f'pay_{method}_chosen', f'license_order:{order_id}')
                if method == 'cash':
                    tell_reviewers(con, f'cash-due:{order_id}', f'AVARA Pay: {checkout["reference"]} will be paid in cash',
                                   [f'{name}: {order[6]}, {rupees(checkout["amount_paise"])}',
                                    'After you receive the money, record it in the Owner app.'])
            view = _view(con, _checkout(con, order_id, now), order, now)
        return no_store(view)

    def receipt_page(number: str, user_id: int | None = None) -> HTMLResponse:
        with store.db() as con:
            require_ready(con)
            row = con.execute('SELECT r.snapshot,r.issued_at,r.order_id,c.user_id FROM pay_receipts r JOIN pay_checkouts c ON '
                              'c.order_id=r.order_id WHERE r.number=?', (number,)).fetchone()
            if not row or user_id not in (None, row[3]):
                raise HTTPException(404, 'Receipt not found.')
            refunded = con.execute('SELECT COALESCE(SUM(amount_paise),0) FROM pay_refunds WHERE order_id=?', (row[2],)).fetchone()[0]
        data = json.loads(row[0])
        # Local screenshot storage is ignored on Render, so it means a practice system.
        test = data.get('account_type') == 'internal_test' or _local_dir() is not None
        mark = '<p class="test" role="note">TEST — NOT A REAL PAYMENT</p>' if test else ''
        cash = data.get('method') == 'cash'
        lines = [('Receipt', number), ('Date', when(row[1])), ('Customer', data['customer']), ('Plan', data['plan']),
                 ('Term', f"{data['term_days']} days"),
                 ('Test amount' if test else 'Amount received', rupees(data['amount_paise'])), ('Method', 'Cash' if cash else 'UPI'),
                 *([] if cash else [('Bank reference', 'ending ' + data['utr_last4'])]), ('Order', data['reference']),
                 ('Plan active until', when(data['expires']))]
        if refunded:
            lines.append(('Refunded', rupees(int(refunded))))
        rows = ''.join(f'<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>' for k, v in lines)
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{"TEST " if test else ""}AVARA receipt {html.escape(number)}</title><style>body{{font:15px/1.5 system-ui,sans-serif;max-width:560px;'
            'margin:32px auto;padding:0 18px;color:#101a15}h1{letter-spacing:3px}h1 span{color:#1c8a4c}table{width:100%;'
            'border-collapse:collapse}th,td{text-align:left;padding:10px 0;border-bottom:1px solid #d5e2da}th{color:#566b5f;'
            'font-weight:600}p{color:#566b5f;font-size:13px}.test{border:3px solid #b00020;color:#b00020;font-size:20px;font-weight:700;'
            f'text-align:center;padding:12px}}</style><h1>AVARA <span>PAY</span></h1>{mark}<h2>Payment receipt</h2>'
            f'<table>{rows}</table>{mark}<p>This is a payment receipt, not a tax invoice. Plans never renew or debit automatically.</p>',
            headers={'Cache-Control': 'no-store'})

    @app.get('/pay/receipt/{number}')
    def receipt(number: str, request: Request):
        return receipt_page(number, store.session(request)[0])

    @app.get('/api/owner/pay/receipt/{number}')
    def owner_receipt(number: str, request: Request):
        _owner(request, phone=True)
        return receipt_page(number)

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
            con.execute("UPDATE license_orders SET payment_method='manual' WHERE id=? AND payment_method='cash'", (order_id,))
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

    # ---- signing in to the Owner page or phone app with a saved passkey instead of the key

    def sign_in_hash(role: str) -> str:  # never matches a payment decision or a device setup
        return hashlib.sha256(f'sign-in:{role}'.encode()).hexdigest()

    @app.post('/api/owner/passkey/start')
    def passkey_start(data: PasskeySignIn, request: Request):
        device_limit(f'pay-sign-in-start:{store.client_ip(request)}', 30, 900)
        site = passkey_site()
        with store.db() as con:
            if not site or not ready(con) or not any(p['passkeys'] for p in approvers(con)):
                raise HTTPException(404, 'This is not set up yet. Sign in with your key, then set up this device.')
        webauthn, structs = _webauthn()  # no list of passkeys: a stranger learns nothing, the device finds its own
        options = webauthn.generate_authentication_options(
            rp_id=site[0], timeout=60_000, user_verification=structs.UserVerificationRequirement.REQUIRED)
        return no_store({'origin': site[1], 'challenge_id': _new_challenge(request, sign_in_hash(data.role), options.challenge),
                         'publicKey': json.loads(webauthn.options_to_json(options))})

    @app.post('/api/owner/passkey/finish')
    def passkey_finish(data: PasskeyAnswer, request: Request):
        ip = store.client_ip(request)
        within = device_limit(f'pay-sign-in:{ip}', 10, 900)
        try:
            email = _passkey_owner(data.credential, _take_challenge(request, data.challenge_id, sign_in_hash(data.role)))
            return store.start_owner_session(request, data.role, 'owner_passkey_login', f'reviewer:{email}',
                                             lambda con: authorise(con, email, recovering=True))
        except HTTPException:
            if within:  # the audit log is never emptied: past the limit a wrong answer is refused without another line
                store.record('anonymous', 'owner_passkey_login_failed', None, None, ip)
            raise

    # ---- reviewer identity

    # ---- one-time setup of an authorised person's device

    def setup_code(con, email: str, code: str) -> str:
        """Proves the mailbox of somebody on the hosting allow list. Wrong tries are counted. Returns what allowed the code:
        'first', 'recovery', 'supervised' or the trusted device, and only while that still stands."""
        open_recovery, agreed = recovery(con), os.getenv('AVARA_OWNER_RECOVERY_SUPERVISOR', '').strip().lower()
        if (open_recovery and email == open_recovery['email'] and email in reviewer_emails() and re.fullmatch('[0-9a-f]{64}', agreed)
                and hmac.compare_digest(agreed, supervisor_hash(open_recovery['request'], code))):  # 130 random bits, for this one recovery: needs no mailbox
            if open_recovery['supervised_at'] > time.time():
                raise HTTPException(409, f"This recovery can be finished from {when(open_recovery['supervised_at'])}.")
            return 'supervised'
        row = con.execute('SELECT code_hash,code_expires,code_tries FROM pay_reviewers WHERE email=?', (email,)).fetchone()
        if email in reviewer_emails() and row and row[0] and row[1] > time.time() and row[2] < 5:
            by, _, rest = row[0].partition('.')
            state, _, mac = rest.partition('.')
            if hmac.compare_digest(mac, _grant_mac(email, by, state, row[1], code.strip().lower())):
                if _grant_holds(con, email, by, state):
                    return by
                raise HTTPException(403, 'Your devices changed after this code was sent. Ask for a new code.')
            con.execute('UPDATE pay_reviewers SET code_tries=code_tries+1 WHERE email=?', (email,))
            con.commit()
        raise HTTPException(403, 'That code is wrong or expired.')

    @app.post('/api/owner/pay/setup/code')
    def setup_send_code(data: SetupRequest, request: Request, background_tasks: BackgroundTasks):
        """The very first passkey needs the Owner sign-in and the mailbox. Every later one also needs a trusted passkey or,
        after its waiting time, an open recovery."""
        actor = _signed_in_owner(request)
        email, now, code = data.email.strip().lower(), int(time.time()), secrets.token_hex(5)
        confirmed_by = None if data.recovery_code else action_start(request, data, phone=True)
        with store.db() as con:  # only decides whether to ask for the passkey; the check that counts is under the lock below
            if not data.recovery_code and con.execute('SELECT 1 FROM pay_passkeys').fetchone():
                authorise(con, confirmed_by)
        limited(f'enroll-ip:{store.client_ip(request)}', 5, 3600)
        answer = {'message': 'If that address may approve payments, a code is on its way. It lasts 30 minutes.'}
        if email not in reviewer_emails():
            return no_store(answer)
        limited(f'enroll:{email}', 3, 3600)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            still_signed_in(con, _session_hash(request))
            if data.recovery_code:
                found = recovery(con)
                if not found or found['email'] != email or not hmac.compare_digest(found['code'], recovery_hash(data.recovery_code)):
                    raise HTTPException(403, 'No open recovery matches this email and recovery code.')
                if not found['ready_at']:
                    raise HTTPException(409, 'The warning about this recovery could not be emailed to everybody, so an emailed code cannot finish it. '
                                             'Ask the holder of the hosting account to supervise it.')
                if found['ready_at'] > now:
                    raise HTTPException(409, f"This recovery can be finished from {when(found['ready_at'])}.")
                by = 'recovery'
            elif con.execute('SELECT 1 FROM pay_passkeys').fetchone():
                authorise(con, confirmed_by)
                if not getattr(confirmed_by, 'credential', None):
                    raise HTTPException(403, 'Use a passkey that is already set up.')
                by, actor = device_id(confirmed_by.credential), f'reviewer:{confirmed_by}'
            else:
                by = 'first'
            state = _trusted_state(con)
            grant = f'{by}.{state}.{_grant_mac(email, by, state, now + SETUP_SECONDS, code)}'
            con.execute("INSERT INTO pay_reviewers(email,state,code_hash,code_expires,updated) VALUES (?,'invited',?,?,?) "
                        'ON CONFLICT(email) DO UPDATE SET code_hash=excluded.code_hash, code_expires=excluded.code_expires, '
                        'code_tries=0, updated=excluded.updated', (email, grant, now + SETUP_SECONDS, now))
            _wipe_setup_codes(con, 'Replaced by a newer code', now, email)
            enqueue(con, f'enroll:{email}:{secrets.token_hex(8)}', None, email, SETUP_KIND, 'Your AVARA payment approval code',
                    seal(f'Setup code: {code}\nIt lasts 30 minutes. If you did not ask for it, somebody is signed in to your Owner '
                         'page: change the Owner key.'))
            store.audit(con, actor, 'pay_reviewer_code_sent', f'reviewer:{email}', {'allowed_by': by}, store.client_ip(request))
        background_tasks.add_task(send_outbox)
        return no_store(answer)

    def setup_hash(email: str) -> str:
        return hashlib.sha256(f'setup:{email}'.encode()).hexdigest()

    @app.post('/api/owner/pay/setup/start')
    def setup_start(data: SetupCode, request: Request):
        """Checks the emailed code and, where passkeys can work, returns the options for creating one."""
        _signed_in_owner(request)
        email, site = data.email.strip().lower(), passkey_site()
        limited(f'enroll-try:{store.client_ip(request)}', 20, 900)
        with store.db() as con:
            require_ready(con)
            by = setup_code(con, email, data.code)
            keys = [] if by in RECOVERING else [r[0] for r in con.execute('SELECT credential_id FROM pay_passkeys WHERE email=?', (email,)).fetchall()]
        if not site:
            return no_store({'has_passkey': bool(keys)})
        if len(keys) >= MAX_PASSKEYS:
            raise HTTPException(409, 'This person already has the most passkeys allowed. Remove one first.')
        webauthn, structs = _webauthn()
        options = webauthn.generate_registration_options(
            rp_id=site[0], rp_name='AVARA Owner', user_id=hashlib.sha256(f'avara-pay:{email}'.encode()).digest(), user_name=email,
            timeout=60_000, attestation=structs.AttestationConveyancePreference.NONE,
            authenticator_selection=structs.AuthenticatorSelectionCriteria(
                resident_key=structs.ResidentKeyRequirement.REQUIRED,  # signing in needs the device to find it by itself
                user_verification=structs.UserVerificationRequirement.REQUIRED),
            exclude_credentials=[structs.PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(k)) for k in keys])
        return no_store({'has_passkey': bool(keys), 'origin': site[1],
                         'challenge_id': _new_challenge(request, setup_hash(email), options.challenge),
                         'publicKey': json.loads(webauthn.options_to_json(options))})

    @app.post('/api/owner/pay/setup/finish')
    def setup_finish(data: SetupFinish, request: Request, background_tasks: BackgroundTasks):
        actor = _signed_in_owner(request)
        email, now, checked = data.email.strip().lower(), int(time.time()), None
        limited(f'enroll-try:{store.client_ip(request)}', 20, 900)
        if data.credential is not None:
            challenge, site = _take_challenge(request, data.challenge_id, setup_hash(email)), passkey_site()
            try:
                if not challenge or not site:
                    raise ValueError
                webauthn, _structs = _webauthn()
                checked = webauthn.verify_registration_response(
                    credential=data.credential, expected_challenge=challenge, expected_rp_id=site[0], expected_origin=site[1],
                    require_user_verification=True)
            except HTTPException:
                raise
            except Exception:  # the library raises many types; none may reveal or allow anything
                raise HTTPException(400, 'The passkey was not saved. Try again.') from None
        elif os.getenv('RENDER') == 'true':
            raise HTTPException(400, 'Use Face ID, a fingerprint or Windows Hello. A password cannot approve here.')
        elif len(data.password) < 12:
            raise HTTPException(400, 'Use at least 12 characters.')
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            still_signed_in(con, _session_hash(request))
            by = setup_code(con, email, data.code)
            if by in RECOVERING and not checked:
                raise HTTPException(400, 'Finish the recovery with a passkey.')
            if by == 'supervised':  # needs no emailed code, so there may be no entry for this person yet
                con.execute("INSERT INTO pay_reviewers(email,state,updated) VALUES (?,'invited',?) ON CONFLICT(email) DO NOTHING", (email, now))
            if checked:
                credential_id = base64.urlsafe_b64encode(checked.credential_id).rstrip(b'=').decode()
                if con.execute('SELECT 1 FROM pay_passkeys WHERE credential_id=?', (credential_id,)).fetchone():
                    raise HTTPException(409, 'This passkey is already saved.')
                if by in RECOVERING:  # the lost devices end in the same step in which the new one begins
                    con.execute('DELETE FROM pay_passkeys WHERE email=?', (email,))
                    con.execute("DELETE FROM pay_challenges WHERE id='recovery'")
                elif con.execute('SELECT COUNT(*) FROM pay_passkeys WHERE email=?', (email,)).fetchone()[0] >= MAX_PASSKEYS:
                    raise HTTPException(409, 'This person already has the most passkeys allowed. Remove one first.')
                salt = password = None  # a passkey replaces the password, it does not sit beside it
                con.execute('INSERT INTO pay_passkeys(credential_id,email,public_key,sign_count,created) VALUES (?,?,?,?,?)',
                            (credential_id, email, checked.credential_public_key, checked.sign_count, now))
            else:
                if con.execute('SELECT 1 FROM pay_passkeys').fetchone():
                    raise HTTPException(409, 'Passkeys are already in use. Add this device as another passkey instead.')
                salt = secrets.token_bytes(16)
                password = store._hash_password(data.password, salt)
            con.execute("UPDATE pay_reviewers SET state='active', salt=?, password=?, code_hash=NULL, code_expires=0, updated=? "
                        'WHERE email=?', (salt, password, now, email))
            con.execute('UPDATE pay_reviewers SET code_hash=NULL, code_expires=0')  # every other open code was for the devices as they were
            _wipe_setup_codes(con, 'Withdrawn', now)
            if by in RECOVERING:
                _withdraw(con, request)
            how = 'a passkey' if checked else 'an approval password'
            store.audit(con, actor, 'pay_reviewer_enrolled', f'reviewer:{email}',
                        {'with': how, 'allowed_by': by, **({'id': device_id(credential_id), 'device': data.device} if checked else {})}, store.client_ip(request))
            tell_reviewers(con, f'enrolled:{email}:{secrets.token_hex(8)}', 'AVARA Pay: somebody can now approve payments',
                           [f'{email} saved {how} at {when(now)}.' + (' Their earlier devices were removed by the recovery.' if by in RECOVERING else '')
                            + (' The holder of the hosting account agreed to it.' if by == 'supervised' else ''),
                            'If this was not you, change the Owner key and remove that device now.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': f'Done. {email} can now approve payments with {how}.'})

    @app.post('/api/owner/pay/devices/revoke')
    def remove_device(data: DeviceRemoval, request: Request, background_tasks: BackgroundTasks):
        """One lost or sold device. Confirmed with a passkey, because it signs out every other device."""
        _signed_in_owner(request, phone=False)
        confirmed_by = action_start(request, data)
        with store.db() as con:
            con.execute('BEGIN IMMEDIATE')
            rows = con.execute('SELECT credential_id,email FROM pay_passkeys').fetchall()
            found = next((r for r in rows if device_id(r[0]) == data.device), None)
            if not found:
                raise HTTPException(404, 'This device was already removed.')
            if sum(r[1] == found[1] for r in rows) == 1:
                raise HTTPException(409, 'This is the last device. Set up another one first.')
            authorise(con, confirmed_by)
            con.execute('DELETE FROM pay_passkeys WHERE credential_id=?', (found[0],))
            _withdraw(con, request)
            store.audit(con, f'reviewer:{confirmed_by}', 'pay_device_removed', f'reviewer:{found[1]}', {'id': data.device}, store.client_ip(request))
            tell_reviewers(con, f'device-removed:{data.device}', 'AVARA Pay: a device was removed',
                           [f'By {confirmed_by} at {when(int(time.time()))}.', 'If this was not you, change the Owner key now.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': 'Device removed. Every other device was signed out.'})

    @app.post('/api/owner/pay/reviewers/revoke')
    def revoke(data: AccessRemoval, request: Request, background_tasks: BackgroundTasks):
        """Only a trusted passkey can do this, and somebody must keep one: with none left, the next would need no trusted device."""
        email, ip, now = data.email.strip().lower(), store.client_ip(request), int(time.time())
        _signed_in_owner(request, phone=False)
        confirmed_by = action_start(request, data)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            authorise(con, confirmed_by)
            if not {p['email'] for p in approvers(con) if p['passkeys']} - {email}:  # passkeys of people off the allow list approve nothing
                raise HTTPException(409, 'Nobody else has a passkey. Set up another person first, or remove single devices.')
            con.execute("UPDATE pay_reviewers SET state='revoked', code_hash=NULL, salt=NULL, password=NULL, updated=? "
                        'WHERE email=?', (now, email))
            con.execute('DELETE FROM pay_passkeys WHERE email=?', (email,))
            _withdraw(con, request)
            store.audit(con, f'reviewer:{confirmed_by}', 'pay_reviewer_revoked', f'reviewer:{email}', None, ip)
            tell_reviewers(con, f'revoked:{email}:{secrets.token_hex(8)}', 'AVARA Pay: approval access was removed',
                           [f'{email} and all their devices were removed at {when(now)} by {confirmed_by}.',
                            'If this was not you, change the Owner key now.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': f'{email} can no longer sign in with a passkey or approve payments. Every other device was signed out.'})

    # ---- every device lost: a written code, a day of waiting, then one new passkey

    @app.post('/api/owner/pay/recovery/start')
    def recovery_start(data: RecoveryCode, request: Request, background_tasks: BackgroundTasks):
        """The Owner sign-in, a mailbox and one unused written code. Nothing is removed yet; approvals stop until it is finished or cancelled."""
        actor = _signed_in_owner(request, phone=False)
        email, ip, now, code = data.email.strip().lower(), store.client_ip(request), int(time.time()), recovery_hash(data.recovery_code)
        limited(f'recover-ip:{ip}', 5, 3600)
        limited('recover-all', 20, 86400)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            still_signed_in(con, _session_hash(request))
            if recovery(con):
                raise HTTPException(409, 'A recovery is already open.')
            usable = {p['email'] for p in approvers(con) if p['passkeys']}
            if not usable and con.execute('SELECT 1 FROM pay_passkeys').fetchone():  # every passkey belongs to somebody taken off the
                usable = reviewer_emails()                                           # allow list: nobody could approve, cancel or set up again
            known = any(hmac.compare_digest(code, h) for h in recovery_hashes()) and email in usable
            # the audit log cannot be changed or emptied, so a code stays used even after a cancelled recovery
            if not known or con.execute("SELECT 1 FROM audit_log WHERE action='pay_recovery_started' AND target=?", (f'recovery:{code}',)).fetchone():
                store.audit(con, actor, 'pay_recovery_refused', f'reviewer:{email[:80]}', None, ip)
                tell_reviewers(con, f'recovery-refused:{now // DAY}', 'AVARA Pay: a wrong recovery code was entered',
                               [f'At {when(now)}. Nothing was changed.', 'If this was not you, change the Owner key now.'])
                con.commit()
                background_tasks.add_task(send_outbox)
                return JSONResponse({'detail': 'This email and recovery code cannot start a recovery.'}, 403, background=background_tasks)
            con.execute("DELETE FROM pay_challenges WHERE id='recovery'")
            con.execute("INSERT INTO pay_challenges(id,session_hash,action_hash,challenge,expires) VALUES ('recovery',?,'recovery',?,?)",
                        (code, json.dumps({'email': email, 'started': now}), now + RECOVERY_WAIT + RECOVERY_OPEN))
            _withdraw(con, request)
            store.audit(con, actor, 'pay_recovery_started', f'recovery:{code}', {'for': email}, ip)
            tell_reviewers(con, f'recovery-started:{code[:32]}', 'AVARA Pay: device recovery started',
                           [f'For {email} at {when(now)}. Nothing can be approved until it is finished or cancelled.',
                            f'It can be finished about 24 hours after this email. That removes every earlier device of {email}.',
                            'If this was not you, open the Owner page on a device that is set up, choose Cancel recovery, and change the Owner key.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': 'Recovery started. The warning emails are on their way; 24 hours after they are sent you can finish it.'})

    @app.post('/api/owner/pay/recovery/cancel')
    def recovery_cancel(data: Signed, request: Request, background_tasks: BackgroundTasks):
        _signed_in_owner(request)
        confirmed_by, now = action_start(request, data, phone=True), int(time.time())
        with store.db() as con:
            con.execute('BEGIN IMMEDIATE')
            found = recovery(con)
            if not found:
                raise HTTPException(409, 'No recovery is open.')
            authorise(con, confirmed_by, recovering=True)
            con.execute("DELETE FROM pay_challenges WHERE id='recovery'")
            _withdraw(con, request)
            store.audit(con, f'reviewer:{confirmed_by}', 'pay_recovery_cancelled', f"reviewer:{found['email']}", None, store.client_ip(request))
            tell_reviewers(con, f"recovery-cancelled:{found['code'][:32]}", 'AVARA Pay: device recovery cancelled',
                           [f'By {confirmed_by} at {when(now)}. Every device works as before, and that recovery code is used up.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': 'Recovery cancelled. Your devices work as before. Every other device was signed out.'})

    # ---- owner views

    @app.get('/api/owner/pay/home')
    def home(request: Request):
        """The first screen of both Owner apps. Money counts only verified payments of real customers."""
        _owner(request, phone=True)
        now = int(time.time())
        real = ("FROM owner_payment_events p JOIN owner_account_segments s ON s.user_id=p.account_id AND s.segment='external' "
                "WHERE p.verification_status='verified'")
        net = "COALESCE(SUM(CASE WHEN p.event_type='receipt' THEN p.amount_paise ELSE -p.amount_paise END),0)"
        with store.db() as con:
            require_ready(con)
            active = "SELECT COUNT(*) FROM entitlements e JOIN plans p ON p.id=e.plan_id WHERE e.state='active' AND e.expires_at>? AND p.price_inr"
            total, month, paying, paid, other, failed = store.single_values(con, (f'SELECT {net} {real}',),
                (f'SELECT {net} {real} AND p.occurred_at>?', now - 30 * DAY),
                (f'SELECT COUNT(*) FROM (SELECT p.account_id {real} GROUP BY p.account_id HAVING {net}>0) x',),
                (active + '>0', now), (active + '<=0', now), (UNSENT,))
            items = records(con, 'under_review')
            trusted, open_recovery = con.execute('SELECT 1 FROM pay_passkeys').fetchone(), recovery(con)
            people, waiting = approvers(con), waiting_count(con) if len(items) == 100 else len(items)  # the list stops at 100
            plans = [{k: p[k] for k in ('id', 'name', 'price_inr', 'term_days')} for p in store.plan_catalog(con) if p['price_inr'] > 0]
        site = passkey_site()
        return no_store({'revenue_paise': int(total), 'revenue_30d_paise': int(month), 'paying_customers': paying,
                         'active_paid': int(paid), 'active_other': int(other), 'waiting': waiting, 'items': items[:3],
                         'failed_emails': failed, 'enabled': enabled(), 'cash_enabled': cash_enabled(), 'plans': plans, 'server_time': now,
                         'practice': _local_dir() is not None, 'approvers': len(people), 'first_device': not trusted,
                         'recovery': open_recovery and {k: open_recovery[k] for k in ('email', 'ready_at', 'expires', 'notices', 'supervised_at', 'request')},
                         'passkey_origin': site[1] if site and any(p['passkeys'] for p in people) else None})

    def customer_views(con, rows, now: int) -> list[dict]:
        """rows: id, name, email, account type."""
        computers = customer_computers(con, [r[0] for r in rows], now)
        return [{'id': r[0], 'name': r[1], 'email': r[2], 'computers': computers[r[0]], 'account_type': r[3],
                 'plan': next((c['plan'] for c in computers[r[0]] if c['plan']), None)} for r in rows]

    @app.post('/api/owner/pay/customers')
    def customers(data: CustomerSearch, request: Request):
        """A search, sent as POST so that names and emails stay out of address logs."""
        _owner(request, phone=True)
        q, now, size = data.q.strip().lower(), int(time.time()), 25
        where, args = 'u.email NOT LIKE ?', ['%@' + store.DELETED_EMAIL_DOMAIN]
        if q:
            where += ' AND (lower(u.name) LIKE ? OR lower(u.email) LIKE ?)'
            args += [f'%{q}%'] * 2
        with store.db() as con:
            require_ready(con)
            total = con.execute(f'SELECT COUNT(*) FROM users u WHERE {where}', tuple(args)).fetchone()[0]
            rows = con.execute('SELECT u.id,u.name,u.email,s.segment FROM users u LEFT JOIN owner_account_segments s ON s.user_id=u.id '
                               f'WHERE {where} ORDER BY u.id DESC LIMIT ? OFFSET ?', (*args, size, (data.page - 1) * size)).fetchall()
            found = customer_views(con, rows, now)
        return no_store({'customers': found, 'total': total, 'page': data.page, 'per_page': size, 'server_time': now})

    @app.get('/api/owner/pay/customers/{user_id}')
    def customer_detail(user_id: int, request: Request):
        _owner(request, phone=True)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            row = con.execute('SELECT u.id,u.name,u.email,s.segment FROM users u LEFT JOIN owner_account_segments s ON s.user_id=u.id '
                              'WHERE u.id=?', (user_id,)).fetchone()
            if not row or store.deleted_placeholder(row[2]):
                raise HTTPException(404, 'Customer not found.')
            found = {**customer_views(con, [row], now)[0], 'payments': records(con, user_id=user_id), 'server_time': now}
        return no_store(found)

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
            stuck = con.execute(UNSENT).fetchone()[0]
            shop, owned = saved_merchant(con), devices(con)
            people = [{**p, 'devices': owned.get(p['email'], [])} for p in approvers(con)]
        gross, refunds = int(money.get('receipt') or 0), int(money.get('refund') or 0)
        return no_store({'gross_paise': gross, 'refund_paise': refunds, 'net_paise': gross - refunds,
                         'paying_customers': paying, 'active_paid': active,
                         'pending': states.get('under_review', (0, 0))[0], 'pending_paise': int(states.get('under_review', (0, 0))[1] or 0),
                         'approved': states.get('approved', (0, 0))[0], 'rejected': states.get('rejected', (0, 0))[0],
                         'failed_emails': stuck, 'enabled': enabled(), 'uploads': uploads_enabled(), 'approvers': people,
                         'merchant': {'name': shop['payee_name'], **{k: shop[k] for k in ('vpa', 'sha256', 'created', 'live')}} if shop else None,
                         'scope': 'External customers only, AVARA Pay payments only.'})

    ON_BUYERS_COMPUTER = ('SELECT x.order_id FROM pay_checkouts x JOIN license_orders o ON o.id=x.order_id JOIN app_installations i '
                          'ON i.id=o.installation_id AND i.user_id=x.user_id WHERE ')

    def on_buyers_computer(con, order_id: int) -> bool:
        return bool(con.execute(ON_BUYERS_COMPUTER + 'x.order_id=?', (order_id,)).fetchone())

    def records(con, state: str = '', q: str = '', limit: int = 100, user_id: int | None = None) -> list[dict]:
        clauses, args = ['1=1'], []
        if user_id is not None:
            clauses.append('c.user_id=?')
            args.append(user_id)
        if state == 'under_review':  # everything waiting for the Owner
            clauses.append(f"(c.state='under_review' OR {CASH_DUE})")
            args.append(int(time.time()))
        elif state:
            clauses.append('c.state=?')
            args.append(state)
        if q:
            clauses.append('(lower(c.reference) LIKE ? OR lower(u.email) LIKE ? OR lower(u.name) LIKE ?)')
            args.extend([f'%{q.lower()[:80]}%'] * 3)
        rows = con.execute(
            'SELECT c.order_id,c.reference,u.name,u.email,p.name,c.amount_paise,c.state,c.submitted_at,c.decided_at,'
            'c.decided_by,c.reason,c.late,o.status,c.created,s.segment,'
            '(SELECT COALESCE(SUM(f.amount_paise),0) FROM pay_refunds f WHERE f.order_id=c.order_id),'
            '(SELECT r.number FROM pay_receipts r WHERE r.order_id=c.order_id),'
            "CASE WHEN o.payment_method='cash' THEN 'cash' ELSE 'upi' END,p.term_days,c.user_id,o.plan_id,o.installation_id,CASE WHEN "
            f'{CASH_DUE} THEN 1 ELSE 0 END '
            'FROM pay_checkouts c JOIN users u ON u.id=c.user_id JOIN license_orders o ON o.id=c.order_id '
            'JOIN plans p ON p.id=o.plan_id LEFT JOIN owner_account_segments s ON s.user_id=c.user_id '
            f'WHERE {" AND ".join(clauses)} ORDER BY COALESCE(c.submitted_at,c.created) DESC LIMIT ?',
            (int(time.time()), *args, limit)).fetchall()
        keys = ('order_id', 'reference', 'customer_name', 'customer_email', 'plan', 'amount_paise', 'state', 'submitted_at',
                'decided_at', 'decided_by', 'reason', 'late', 'order_status', 'created', 'account_type', 'refunded_paise',
                'receipt', 'method', 'term_days', 'user_id', 'plan_id', 'installation_id', 'cash_due')
        items = [dict(zip(keys, row)) for row in rows]
        for item in items:
            item['plan'] = store.licensing.plan_label(item['plan'])
            item['refunded_paise'] = int(item['refunded_paise'])  # PostgreSQL sums are Decimal
        return items

    @app.get('/api/owner/pay/queue')
    def queue(request: Request, state: str = '', q: str = ''):
        _owner(request, phone=True)
        with store.db() as con:
            require_ready(con)
            items = records(con, state, q.strip())
            by_order = {item['order_id']: item for item in items}
            marks = ','.join('?' * len(by_order)) or 'NULL'
            for item in items:
                item.update(account_changed=True, evidence=[])
            for (order_id,) in con.execute(ON_BUYERS_COMPUTER + f'x.order_id IN ({marks})', tuple(by_order)).fetchall():
                by_order[order_id]['account_changed'] = False
            for e in con.execute('SELECT e.id,e.state,e.submitted_at,e.deleted_at,e.disputed,e.utr_cipher,e.order_id,'
                                 '(SELECT COUNT(*) FROM pay_evidence t WHERE t.sha256=e.sha256 AND t.order_id<>e.order_id) FROM pay_evidence e '
                                 f"WHERE e.order_id IN ({marks}) AND e.state<>'uploading' ORDER BY e.submitted_at DESC", tuple(by_order)).fetchall():
                by_order[e[6]]['evidence'].append({'id': e[0], 'state': e[1], 'submitted_at': e[2], 'deleted': bool(e[3]),
                                                   'disputed': bool(e[4]), 'duplicate_image': bool(e[7]), 'utr': unseal(e[5])})
        return no_store({'items': items})

    @app.get('/api/owner/pay/evidence/{evidence_id}')
    def evidence(evidence_id: str, request: Request):
        actor = _owner(request, phone=True)
        with store.db() as con:
            row = con.execute('SELECT object_path,order_id FROM pay_evidence WHERE id=? AND deleted_at IS NULL '
                              "AND state<>'uploading'", (evidence_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'Screenshot not found. It may have been deleted on schedule.')
            store.audit(con, actor, 'pay_evidence_viewed', f'license_order:{row[1]}', None, store.client_ip(request))
        return Response(storage('GET', row[0]), media_type='image/jpeg',
                        headers={'Cache-Control': 'no-store', 'Content-Disposition': 'inline', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/api/owner/pay/export.csv')
    def export(request: Request):
        actor = store.owner_session(request)
        with store.db() as con:
            require_ready(con)
            items = records(con, limit=5000)
            store.audit(con, actor, 'pay_export', None, {'rows': len(items)}, store.client_ip(request))

        def cell(value):
            text = '' if value is None else str(value)
            return "'" + text if text[:1] in ('=', '+', '-', '@', '\t', '\r') else text  # no spreadsheet formulas

        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(['reference', 'order', 'customer', 'email', 'plan', 'amount_inr', 'state', 'account_type',
                         'submitted', 'decided', 'reviewer', 'refunded_inr', 'receipt', 'method'])
        for i in items:
            writer.writerow([cell(v) for v in (
                i['reference'], i['order_id'], i['customer_name'], i['customer_email'], i['plan'], i['amount_paise'] / 100,
                i['state'], i['account_type'], when(i['submitted_at']) if i['submitted_at'] else '',
                when(i['decided_at']) if i['decided_at'] else '', i['decided_by'], i['refunded_paise'] / 100, i['receipt'],
                i['method'])])
        return Response(out.getvalue(), media_type='text/csv', headers={
            'Cache-Control': 'no-store', 'Content-Disposition': 'attachment; filename="avara-pay.csv"'})

    # ---- money actions: an Owner session, then a passkey or password given for this decision

    @app.exception_handler(ConfirmNeeded)
    async def ask_to_confirm(request: Request, _exc: ConfirmNeeded):
        found = await run_in_threadpool(confirm_options, request, request.state.pay_action)
        return JSONResponse({'detail': 'Confirm it is you.', 'confirm': found}, 428, headers={'Cache-Control': 'no-store'})

    action_start = start_decision

    def under_review(con, order_id: int, now: int) -> dict:
        checkout = _checkout(con, order_id, now)
        if not checkout:
            raise HTTPException(404, 'Payment not found.')
        if checkout['state'] != 'under_review':
            raise HTTPException(409, f"This payment is already {checkout['state'].replace('_', ' ')}.")
        return checkout

    def book(con, checkout: dict, account, granted: dict, term_days: int, account_type: str, actor: str, now: int, method: str,
             proof: str, evidence: dict, once: str, utr_last4: str | None = None) -> tuple[str, str]:
        """The ledger entry and receipt of received money, in the caller's transaction. Returns (receipt number, account type)."""
        order_id, user_id = checkout['order_id'], checkout['user_id']
        known = con.execute('SELECT segment FROM owner_account_segments WHERE user_id=?', (user_id,)).fetchone()
        segment = 'internal_founder' if account[1].lower() in store.OWNER_EMAILS else account_type
        if segment == 'external' and known and str(known[0]).startswith('internal_'):
            segment = known[0]  # an approval never turns a founder or test account into a customer
        con.execute('INSERT INTO owner_account_segments(user_id,segment,reason,updated_at,updated_by) VALUES (?,?,?,?,?) '
                    'ON CONFLICT(user_id) DO UPDATE SET segment=excluded.segment, reason=excluded.reason, '
                    'updated_at=excluded.updated_at, updated_by=excluded.updated_by',
                    (user_id, segment, 'Classified at payment approval', now, actor))
        event_id = f'pay_{order_id}'
        con.execute('INSERT INTO owner_payment_events(id,source_type,source_id,account_id,event_type,amount_paise,currency,'
                    'occurred_at,verification_status,evidence_ciphertext,evidence_fingerprint,idempotency_key,reason,'
                    "recorded_at,recorded_by,verified_at,verified_by) VALUES (?,'app_order',?,?,'receipt',?,'INR',?,'verified',"
                    '?,?,?,?,?,?,?,?)',
                    (event_id, str(order_id), user_id, checkout['amount_paise'], now, seal(json.dumps(evidence)), proof, once,
                     'Cash received by the Owner' if method == 'cash' else 'UPI credit confirmed in the merchant account',
                     now, actor, now, actor))
        number = f"AVR-R-{datetime.fromtimestamp(now, IST):%Y%m%d}-{order_id}"
        snapshot = {'customer': account[0], 'plan': granted['plan_name'], 'term_days': term_days, 'method': method,
                    'amount_paise': checkout['amount_paise'], 'utr_last4': utr_last4, 'reference': checkout['reference'],
                    'expires': granted['expires'], 'account_type': segment}
        con.execute('INSERT INTO pay_receipts(number,order_id,payment_event_id,issued_at,snapshot) VALUES (?,?,?,?,?)',
                    (number, order_id, event_id, now, json.dumps(snapshot)))
        return number, segment

    @app.post('/api/owner/pay/orders/{order_id}/approve')
    def approve(order_id: int, data: Approval, request: Request, background_tasks: BackgroundTasks):
        email = action_start(request, data, phone=True)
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
            authorise(con, email)
            # A reviewed payment must not fail because the 48-hour code ran out while it waited.
            con.execute("UPDATE activation_codes SET expires_at=? WHERE code_hash=? AND status='pending' AND expires_at<=?",
                        (now + DAY, order[8], now))
            try:
                granted = store.grant_license_order(con, order_id, actor, 'upi_qr', f'UPI ending {data.utr[-4:]}', now)
            except store.LicenseError as exc:
                raise HTTPException(exc.status, f'{exc.message} If money was received, reject and refund it.') from None
            granted['plan_name'] = order[6]  # the sold name (Plus), as on the order
            account = con.execute('SELECT name,email FROM users WHERE id=?', (checkout['user_id'],)).fetchone()
            number, segment = book(con, checkout, account, granted, order[7], data.account_type, actor, now, 'upi', proof[1],
                                   {'utr': data.utr, 'evidence': proof[0]}, f'pay:receipt:{order_id}', data.utr[-4:])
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
                         'receipt': number, 'plan': granted['plan_name'], 'expires': granted['expires']})

    def check_computer(con, user_id: int, wanted: str, now: int) -> None:
        computers = customer_computers(con, [user_id], now)[user_id]
        if not computers:
            raise HTTPException(409, 'This customer has not signed in to AVARA on a computer yet, so there is nothing to activate. '
                                     'Ask them to sign in to AVARA first.')
        if wanted not in {c['id'] for c in computers}:
            raise HTTPException(409, "That computer is not on this customer's account any more. Choose again.")

    def plan_now(con, inst_id: str, now: int) -> tuple[str, tuple | None]:
        """(version of the complete plan record, the plan that runs on this computer or None). The version changes with the plan,
        state, end, pause or any other update. The plan: id, state, end, paused at, plan id, updated, name."""
        row = con.execute('SELECT e.id,e.state,e.expires_at,e.paused_at,e.plan_id,e.updated_at,p.name FROM entitlements e '
                          'JOIN plans p ON p.id=e.plan_id WHERE e.installation_id=?', (inst_id,)).fetchone()
        if not row:
            return 'none', None
        running = row[1] == 'paused' or row[1] == 'active' and row[2] > now
        return store.entitlement_version(row[0], row[4], row[1], row[2], row[3], row[5]), row if running else None

    @app.get('/api/owner/pay/cash/preview')
    def cash_preview(request: Request, user_id: int = 0, plan_id: str = '', installation_id: str = ''):
        """What recording this cash would do. Changes nothing."""
        _owner(request, phone=True)
        now = int(time.time())
        with store.db() as con:
            require_ready(con)
            plan = store.plan_row(con, plan_id)
            if not plan or plan['price_inr'] <= 0:
                raise HTTPException(400, 'Choose one of the paid plans.')
            check_computer(con, user_id, installation_id, now)
            version, current = plan_now(con, installation_id, now)
        return no_store({'plan': plan['name'], 'expires': store.paid_until(current, plan['term_days'], now)[0],
                         'seen_version': version,
                         'current': {'name': store.licensing.plan_label(current[6]), 'state': current[1], 'expires': current[2]} if current else None})

    @app.post('/api/owner/pay/cash')
    def cash(data: Cash, request: Request, background_tasks: BackgroundTasks):
        """Cash handed to the Owner: the order, plan, ledger entry and receipt are made together, or not at all."""
        email = action_start(request, data, phone=True)
        if not cash_enabled():
            raise HTTPException(503, 'Recording cash is switched off, so nothing was recorded.')
        if not data.cash_received:
            raise HTTPException(400, 'Confirm that you have received the cash.')
        actor, ip, once = f'reviewer:{email}', store.client_ip(request), f'pay:cash:{data.request_id}'
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            store.lock_computer(con, data.installation_id)  # everything checked below stays true until the last write
            now = int(time.time())
            done = con.execute('SELECT r.number FROM pay_receipts r JOIN owner_payment_events e ON e.id=r.payment_event_id '
                               'WHERE e.idempotency_key=?', (once,)).fetchone()
            if done:  # a second tap or a lost answer: same receipt, nothing changes
                return no_store({'message': 'Already recorded.', 'receipt': done[0]})
            account = con.execute('SELECT name,email FROM users WHERE id=?', (data.user_id,)).fetchone()
            if not account or store.deleted_placeholder(account[1]):
                raise HTTPException(404, 'Customer not found.')
            plan = store.plan_row(con, data.plan_id)
            if not plan or plan['price_inr'] <= 0:
                raise HTTPException(400, 'Choose one of the paid plans.')
            if data.amount_paise != plan['price_inr'] * 100:
                raise HTTPException(409, f"{plan['name']} costs {rupees(plan['price_inr'] * 100)} now. Reload and try again.")
            inst_id = data.installation_id
            check_computer(con, data.user_id, inst_id, now)
            if con.execute('SELECT 1 FROM pay_checkouts x JOIN license_orders o ON o.id=x.order_id WHERE o.installation_id=? AND '
                           f"x.state IN ({','.join('?' * len(LOCKED_STATES))})", (inst_id, *LOCKED_STATES)).fetchone():
                raise HTTPException(409, 'A UPI payment for this computer is waiting. Approve or reject it first.')
            before = con.execute('SELECT r.number,r.issued_at FROM pay_receipts r JOIN license_orders o ON o.id=r.order_id JOIN '
                                 "pay_checkouts c ON c.order_id=r.order_id WHERE c.user_id=? AND o.plan_id=? AND o.payment_method='cash' "
                                 'AND r.issued_at>? ORDER BY r.issued_at DESC LIMIT 1', (data.user_id, plan['id'], now - DAY)).fetchone()
            if before and not data.again:
                return no_store({'repeat': True, 'detail': f'Cash for {plan["name"]} was already recorded for this customer at '
                                 f'{when(before[1])} ({before[0]}). Continue only if they paid a second time.'}, 409)
            if data.seen_version != plan_now(con, inst_id, now)[0]:  # changed, paused or approved another way in the meantime
                return no_store({'stale': True, 'detail': 'The plan on this computer changed after this page showed it. Nothing was recorded. '
                                 'Check the plan and the new end date, then confirm again.'}, 409)
            authorise(con, email)
            # The customer may have chosen cash for exactly this: then their own order is the one that gets paid.
            due = con.execute('SELECT c.order_id,c.reference FROM pay_checkouts c JOIN license_orders o ON o.id=c.order_id JOIN '
                              f"activation_codes a ON a.code_hash=o.code_hash WHERE {CASH_DUE} AND a.status='pending' AND a.expires_at>? "
                              'AND c.user_id=? AND o.installation_id=? AND o.plan_id=? AND c.amount_paise=? ORDER BY o.id DESC LIMIT 1',
                              (now, now, data.user_id, inst_id, plan['id'], data.amount_paise)).fetchone()
            if due:
                order_id = due[0]
            else:
                # An order still waiting on that computer is replaced, exactly as when the customer picks another plan.
                con.execute("UPDATE pay_checkouts SET state='cancelled', updated=? WHERE state='awaiting_upload' AND order_id IN "
                            "(SELECT id FROM license_orders WHERE installation_id=? AND status='pending')", (now, inst_id))
                con.execute("UPDATE activation_codes SET status='superseded' WHERE installation_id=? AND status='pending'", (inst_id,))
                con.execute("UPDATE license_orders SET status='superseded', decided_at=? WHERE installation_id=? AND status='pending'",
                            (now, inst_id))
                digest = secrets.token_hex(32)  # no code is ever shown for cash; the row only keeps the approval path the same
                con.execute('INSERT INTO activation_codes(code_hash,installation_id,nonce,hint,status,created,expires_at) '
                            "VALUES (?,?,?,'Cash','pending',?,?)", (digest, inst_id, secrets.token_hex(16), now, now + DAY))
                order_id = con.execute('INSERT INTO license_orders(installation_id,plan_id,price_inr,status,code_hash,created) '
                                       "VALUES (?,?,?,'pending',?,?) RETURNING id",
                                       (inst_id, plan['id'], plan['price_inr'], digest, now)).fetchone()[0]
            try:
                granted = store.grant_license_order(con, order_id, actor, 'cash', 'Cash', now)
            except store.LicenseError as exc:
                raise HTTPException(exc.status, exc.message) from None
            granted['plan_name'] = plan['name']
            checkout = {'order_id': order_id, 'user_id': data.user_id, 'reference': due[1] if due else new_reference(), 'amount_paise': data.amount_paise}
            con.execute('INSERT INTO pay_checkouts(order_id,user_id,reference,amount_paise,state,created,updated,expires_at,submitted_at,'
                        "decided_at,decided_by) VALUES (?,?,?,?,'approved',?,?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET "
                        "state='approved',updated=excluded.updated,submitted_at=excluded.submitted_at,decided_at=excluded.decided_at,"
                        'decided_by=excluded.decided_by',
                        (order_id, data.user_id, checkout['reference'], data.amount_paise, now, now, now, now, now, email))
            number, segment = book(con, checkout, account, granted, plan['term_days'], data.account_type, actor, now, 'cash',
                                   fingerprint('cash', data.request_id), {'cash': True}, once)
            store.audit(con, actor, 'pay_cash_recorded', f'license_order:{order_id}',
                        {'amount_paise': data.amount_paise, 'receipt': number, 'account_type': segment}, ip)
            tell(con, f'approved:{order_id}', data.user_id, 'pay_approved', f'Payment confirmed: {plan["name"]}',
                 [f'We received {rupees(data.amount_paise)} in cash. {plan["name"]} is active until {when(granted["expires"])}.',
                  f'Receipt {number} is on your AVARA Pay page.', 'AVARA unlocks by itself the next time it checks.'])
        background_tasks.add_task(send_outbox)
        return no_store({'message': f"Cash recorded. {plan['name']} active until {when(granted['expires'])}.", 'receipt': number,
                         'plan': plan['name'], 'expires': granted['expires']})

    def decide(order_id: int, data: Decision, request: Request, state: str) -> str:
        email = action_start(request, data, phone=True)
        reason = data.reason.strip()
        if len(reason) < 5:
            raise HTTPException(400, 'Tell the customer why, in at least five characters.')
        actor = f'reviewer:{email}'
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            checkout = under_review(con, order_id, now)
            order = _order(con, order_id, checkout['user_id'])
            if state == 'correction_requested' and checkout['corrections'] >= MAX_CORRECTIONS:
                raise HTTPException(409, 'This order has had too many corrections. Reject it and help by email.')
            authorise(con, email)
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
        email = action_start(request, data)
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
            authorise(con, email)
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
        email = action_start(request, data)
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            authorise(con, email)
            changed = con.execute('UPDATE pay_evidence SET disputed=? WHERE order_id=? AND deleted_at IS NULL',
                                  (int(disputed), order_id)).rowcount
            store.audit(con, f'reviewer:{email}', 'pay_dispute_on' if disputed else 'pay_dispute_off',
                        f'license_order:{order_id}', {'reason': data.reason}, store.client_ip(request))
        return no_store({'message': f'{changed} screenshot(s) ' + ('held.' if disputed else 'released.')})

    def qr_image(text: str) -> bytes:
        try:
            raw = base64.b64decode(text, validate=True)
        except ValueError:
            raise HTTPException(400, 'Choose the QR picture again.') from None
        return clean_image(raw, keep_png=True)

    @app.post('/api/owner/pay/settings/check')
    def settings_check(data: QrPicture, request: Request):
        """Who the chosen QR pays, before anything is saved."""
        store.owner_session(request)
        limited(f'qr-check:{store.client_ip(request)}', 30, 900)
        return no_store(read_upi_qr(qr_image(data.qr_base64)))

    @app.post('/api/owner/pay/settings')
    def settings(data: Settings, request: Request, background_tasks: BackgroundTasks):
        email = action_start(request, data)
        image = qr_image(data.qr_base64)
        if read_upi_qr(image)['vpa'].lower() != data.vpa.strip().lower():
            raise HTTPException(409, 'This QR pays a different UPI ID. Choose the picture again and check the recipient.')
        digest = hashlib.sha256(image).hexdigest()
        if email is None:  # nothing is stored for somebody who has not confirmed
            raise ConfirmNeeded
        path = f'merchant/{digest}.png'
        if not _stored(path):  # the same picture uploaded again is already there
            storage('POST', path, image, 'image/png')
        with store.db() as con:
            require_ready(con)
            con.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            authorise(con, email)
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
                         'message': 'Saved. Customers now see this QR.' if live else
                         f'Saved, but customers do not see it yet. To switch it on, set AVARA_PAY_QR_SHA256={digest} in Render.'})

    def _stored(path: str) -> bool:
        try:
            return bool(_storage_call('GET', path))
        except (OSError, HTTPError):
            return False

    @app.post('/api/owner/pay/cleanup')
    def run_cleanup(request: Request, data: Signed | None = None, apply: bool = False):
        """Dry run unless apply=true."""
        actor, email = store.owner_session(request), None
        if apply:
            email = action_start(request, data or Signed())
            with store.db() as con:
                require_ready(con)
                con.execute('BEGIN IMMEDIATE')
                authorise(con, email)
            actor = f'reviewer:{email}'
        result = cleanup(apply, reviewer=email)
        if apply:
            store.record(actor, 'pay_cleanup', None, result, store.client_ip(request))
        return no_store({'applied': apply, **result})


def daily_cleanup() -> dict:
    """Deletes by default: the 30-day promise must not depend on another feature's retention switch."""
    return cleanup(os.getenv('AVARA_PAY_CLEANUP', '').strip().lower() != 'dry-run')


def outbox_loop() -> None:
    """Retries after restarts and provider outages. Once a day, first after two minutes: the screenshot deletion, and codes in old email records."""
    due = time.time() + 120
    while True:
        time.sleep(60)
        send_outbox()
        if time.time() >= due:
            due = time.time() + DAY
            _store.hide_stored_codes()
            try:
                logger.info('pay retention: %s', daily_cleanup())
            except Exception as exc:  # database details may be private
                logger.warning('pay retention failed (%s)', type(exc).__name__)
