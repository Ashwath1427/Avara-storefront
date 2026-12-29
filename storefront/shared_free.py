"""AVARA Free on shared computers (1.3.4): up to three accounts per computer share one allowance.

A computer is the scrambled machine ID the app already sends. Every use must fit both the account's own limit and
the computer's limit, so switching accounts or computers never adds allowance. Plus and Pro never come here.

Every caller already holds BEGIN IMMEDIATE (on PostgreSQL one global advisory lock), so "count then insert" is safe.
"""
import os
import sqlite3

from fastapi import HTTPException

MAX_ACCOUNTS = 3
HOLD_SECONDS = 7 * 86400    # a place given up stays taken this long, and an account moves at most this often
IDLE_SECONDS = 90 * 86400   # a place nobody used this long opens again
MONTH_SECONDS = 30 * 86400
FULL = ('This computer already has three AVARA Free accounts, which share one allowance. Sign in with one of them, '
        'or choose Plus (₹150/month) or Pro (₹200/month).')
NO_COMPUTER = 'AVARA could not identify this computer for AVARA Free. Update AVARA and try again.'
TABLES = ('free_devices', 'free_device_accounts', 'free_device_usage', 'free_usage_requests')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS free_devices (device_key TEXT PRIMARY KEY, started INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS free_device_accounts (
  device_key TEXT NOT NULL, user_id INTEGER NOT NULL, linked INTEGER NOT NULL, last_used INTEGER NOT NULL,
  moved INTEGER NOT NULL DEFAULT 0, released INTEGER, PRIMARY KEY(device_key, user_id));
CREATE UNIQUE INDEX IF NOT EXISTS free_device_one_computer ON free_device_accounts(user_id) WHERE released IS NULL;
CREATE TABLE IF NOT EXISTS free_device_usage (
  device_key TEXT NOT NULL, feature TEXT NOT NULL, period_start INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(device_key, feature, period_start));
CREATE TABLE IF NOT EXISTS free_usage_requests (
  user_id INTEGER NOT NULL, request_id TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(user_id, request_id));
'''


def enabled(con) -> bool:
    """Off (the 1.3.3 one-account-per-computer rule applies) until the migration is in, or with AVARA_SHARED_FREE=0."""
    if os.environ.get('AVARA_SHARED_FREE', '1') == '0':
        return False
    if isinstance(con, sqlite3.Connection):
        for statement in filter(str.strip, SCHEMA.split(';')):  # execute() keeps the caller's transaction
            con.execute(statement)
        return True
    row = con.execute('SELECT ' + ','.join(f"to_regclass('avara_store.{name}') IS NOT NULL" for name in TABLES)).fetchone()
    return all(row)


def linked_device(con, user_id: int) -> str | None:
    row = con.execute('SELECT device_key FROM free_device_accounts WHERE user_id=? AND released IS NULL',
                      (user_id,)).fetchone()
    return row[0] if row else None


def taken(con, device: str, now: int, user_id: int = 0) -> int:
    """Places on this computer held by accounts other than user_id."""
    con.execute('UPDATE free_device_accounts SET released=? WHERE device_key=? AND released IS NULL AND last_used<=?',
                (now - HOLD_SECONDS, device, now - IDLE_SECONDS))  # idle places open at once
    return con.execute('SELECT COUNT(*) FROM free_device_accounts WHERE device_key=? AND user_id<>? '
                       'AND (released IS NULL OR released>?)', (device, user_id, now - HOLD_SECONDS)).fetchone()[0]


def _attach(con, device: str, user_id: int, now: int, moved: int) -> None:
    con.execute('INSERT INTO free_device_accounts(device_key,user_id,linked,last_used,moved,released) '
                'VALUES (?,?,?,?,?,NULL) ON CONFLICT(device_key,user_id) DO UPDATE SET '
                'last_used=excluded.last_used, moved=excluded.moved, released=NULL', (device, user_id, now, now, moved))


def add(con, device: str, feature: str, period: int, units: int) -> None:
    con.execute('INSERT INTO free_device_usage(device_key,feature,period_start,count) VALUES (?,?,?,?) '
                'ON CONFLICT(device_key,feature,period_start) DO UPDATE SET count=free_device_usage.count+excluded.count',
                (device, feature, period, units))


def used(con, device: str, feature: str, period: int) -> int:
    row = con.execute('SELECT count FROM free_device_usage WHERE device_key=? AND feature=? AND period_start=?',
                      (device, feature, period)).fetchone()
    return int(row[0]) if row else 0


def month(con, device: str, now: int) -> int:
    started = con.execute('SELECT started FROM free_devices WHERE device_key=?', (device,)).fetchone()[0]
    return started + max(0, (now - started) // MONTH_SECONDS) * MONTH_SECONDS


def _open_device(con, device: str, now: int, seed) -> None:
    """First sight of a computer. An account that already had Free here becomes its first, with its usage copied."""
    if con.execute('SELECT 1 FROM free_devices WHERE device_key=?', (device,)).fetchone():
        return
    owner = con.execute('SELECT user_id,created FROM free_plan_claims WHERE machine_hash=?', (device,)).fetchone()
    if owner and linked_device(con, owner[0]):
        owner = None
    con.execute('INSERT INTO free_devices(device_key,started) VALUES (?,?) ON CONFLICT(device_key) DO NOTHING',
                (device, owner[1] if owner else now))
    if owner:
        _attach(con, device, owner[0], now, 0)
        seed(con, device, owner[0], now)


def link(con, user_id: int, device: str, now: int, seed) -> str:
    """Give the account a place on this computer, or move it here. Returns the computer it now counts against."""
    _open_device(con, device, now, seed)
    current = linked_device(con, user_id)
    if current == device:
        con.execute('UPDATE free_device_accounts SET last_used=? WHERE device_key=? AND user_id=?', (now, device, user_id))
        return device
    if taken(con, device, now, user_id) >= MAX_ACCOUNTS:
        raise HTTPException(409, FULL)
    previous = con.execute('SELECT device_key,moved FROM free_device_accounts WHERE user_id=? '
                           'ORDER BY CASE WHEN released IS NULL THEN 0 ELSE 1 END, last_used DESC LIMIT 1',
                           (user_id,)).fetchone()
    moving = bool(previous) and previous[0] != device
    if moving and previous[1] > now - HOLD_SECONDS:  # changed computers too recently
        if current:
            return current  # keep drawing from the old computer
        raise HTTPException(409, 'This account changed computers recently. It can change again 7 days after that.')
    if current:
        con.execute('UPDATE free_device_accounts SET released=? WHERE device_key=? AND user_id=?', (now, current, user_id))
    _attach(con, device, user_id, now, now if moving else 0)
    return device


def device_for_use(con, user_id: int, now: int, seed) -> str | None:
    """The computer this account's Free use counts against. None only for an old claim that never sent a computer ID."""
    device = linked_device(con, user_id)
    if device:
        con.execute('UPDATE free_device_accounts SET last_used=? WHERE device_key=? AND user_id=? AND last_used<?',
                    (now, device, user_id, now - 86400))
        return device
    last = con.execute('SELECT device_key FROM free_device_accounts WHERE user_id=? ORDER BY last_used DESC LIMIT 1',
                       (user_id,)).fetchone()
    if not last:
        last = con.execute('SELECT machine_hash FROM free_plan_claims WHERE user_id=? AND machine_hash IS NOT NULL',
                           (user_id,)).fetchone()
    return link(con, user_id, last[0], now, seed) if last else None


def release(con, user_id: int, now: int, *, hold: bool = True) -> bool:
    """Give up the account's place. Used allowance stays with the computer. hold=False: the Owner's override."""
    if hold:
        return bool(con.execute('UPDATE free_device_accounts SET released=? WHERE user_id=? AND released IS NULL',
                                (now, user_id)).rowcount)
    con.execute('UPDATE free_device_accounts SET moved=0 WHERE user_id=?', (user_id,))
    return bool(con.execute('UPDATE free_device_accounts SET released=? WHERE user_id=? AND released IS NULL',
                            (now - HOLD_SECONDS, user_id)).rowcount)
