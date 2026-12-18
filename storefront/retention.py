"""Deletes quota and abuse-prevention records once their approved retention period is over. See RETENTION.md.

Only counters, retry IDs, computer places and Free/trial claims are ever deleted. Accounts, orders, paid plans,
entitlement history, referral ledgers and the audit log are never touched. The caller holds BEGIN IMMEDIATE.
"""
from datetime import datetime, timedelta, timezone

DAY = 86400
REQUEST_SECONDS = 30 * DAY
RELEASED_SECONDS = 90 * DAY
USAGE_SECONDS = 396 * DAY       # 13 months
RECORD_SECONDS = 730 * DAY      # 24 months
IST = timezone(timedelta(hours=5, minutes=30))


def run(con, now: int, ready, *, apply: bool, held: frozenset = frozenset()) -> dict:
    """Returns how many rows are (apply=True) or would be (apply=False) removed. ready(table) -> it exists.

    held: user IDs the owner froze for a dispute. Accounts with a waiting order are frozen too.
    """
    counts: dict[str, int] = {}

    def rows(table: str, sql: str, params=()):
        return con.execute(sql, params).fetchall() if ready(table) else []

    def remove(table: str, where: str, params=()):
        if not ready(table):
            return
        if apply:
            n = con.execute(f'DELETE FROM {table} WHERE {where}', params).rowcount
        else:
            n = con.execute(f'SELECT COUNT(*) FROM {table} WHERE {where}', params).fetchone()[0]
        if n:
            counts[table] = counts.get(table, 0) + n

    # ---- accounts that must not be touched
    frozen = set(held)
    frozen |= {r[0] for r in rows('license_orders', "SELECT i.user_id FROM license_orders o JOIN app_installations i "
                                  "ON i.id=o.installation_id WHERE o.status='pending'") if r[0]}
    frozen |= {r[0] for r in rows('orders', "SELECT user_id FROM orders WHERE status='pending'")}
    keep_ids = sorted(int(u) for u in frozen)
    not_frozen = f' AND user_id NOT IN ({",".join("?" * len(keep_ids))})' if keep_ids else ''

    # ---- retry IDs: 30 days
    remove('free_usage_requests', 'created<?' + not_frozen, (now - REQUEST_SECONDS, *keep_ids))

    # ---- usage counts: 13 months (every quota window is a month or shorter, so none of these still counts)
    old = now - USAGE_SECONDS
    day = datetime.fromtimestamp(old, IST)
    iso = day.isocalendar()
    month_number = day.year * 100 + day.month
    remove('account_free_usage', 'period_start<?' + not_frozen, (old, *keep_ids))
    remove('free_usage', 'period_start<?', (old,))
    remove('free_usage_imports', 'period_start<?', (old,))
    remove('ai_turns', 'week<?' + not_frozen, (old, *keep_ids))
    remove('free_device_usage', 'period_start<?', (old,))
    remove('remote_month_usage', 'period<?', (month_number,))
    remove('remote_month_sessions', 'period<?', (month_number,))
    # plan_feature_usage mixes three period formats: YYYYMMDD (days), YYYYWW (weeks), year*12+month (months)
    remove('plan_feature_usage', '(period>=10000000 AND period<?) OR (period BETWEEN 100000 AND 9999999 AND period<?) '
           'OR (period<100000 AND period<?)',
           (day.year * 10000 + day.month * 100 + day.day, iso[0] * 100 + iso[1], day.year * 12 + day.month))

    # ---- computer and trial records: 24 months after last use
    seen: dict[int, int] = {}

    def saw(user, when):
        if user is not None and when:
            seen[user] = max(seen.get(user, 0), int(when))

    for table, sql in (
            ('app_installations', 'SELECT user_id,MAX(last_seen) FROM app_installations GROUP BY user_id'),
            ('sessions', 'SELECT user_id,MAX(expires) FROM sessions GROUP BY user_id'),
            ('entitlements', 'SELECT i.user_id,MAX(e.expires_at) FROM entitlements e JOIN app_installations i '
                             'ON i.id=e.installation_id GROUP BY i.user_id'),
            ('license_orders', 'SELECT i.user_id,MAX(o.created) FROM license_orders o JOIN app_installations i '
                               'ON i.id=o.installation_id GROUP BY i.user_id'),
            ('orders', 'SELECT user_id,MAX(created) FROM orders GROUP BY user_id'),
            ('free_device_accounts', 'SELECT user_id,MAX(last_used) FROM free_device_accounts GROUP BY user_id')):
        for user, when in rows(table, sql):
            saw(user, when)
    for user, in rows('entitlements', "SELECT i.user_id FROM entitlements e JOIN app_installations i "
                      "ON i.id=e.installation_id WHERE e.state='paused'"):
        saw(user, now)  # a paused plan can still be resumed

    claims = []  # (table, user, installation, computer)
    used_at: dict[str, int] = {}
    users_of: dict[str, set] = {}
    computers_of: dict[int, set] = {}

    def place(computer, user, when):
        if not computer:
            return
        used_at[computer] = max(used_at.get(computer, 0), int(when or 0))
        if user is not None:
            users_of.setdefault(computer, set()).add(user)
            computers_of.setdefault(user, set()).add(computer)

    for table in ('free_plan_claims', 'pro_trial_claims'):
        for user, inst, computer, created, last_seen in rows(
                table, f'SELECT c.user_id,c.installation_id,c.machine_hash,c.created,i.last_seen FROM {table} c '
                       'LEFT JOIN app_installations i ON i.id=c.installation_id'):
            claims.append((table, user, inst, computer))
            saw(user, created)
            saw(user, last_seen)
            place(computer, user, max(created, last_seen or 0))
    for computer, user, last_used in rows('free_device_accounts',
                                          'SELECT device_key,user_id,last_used FROM free_device_accounts'):
        place(computer, user, last_used)
    for computer, started in rows('free_devices', 'SELECT device_key,started FROM free_devices'):
        place(computer, None, started)

    cutoff = now - RECORD_SECONDS
    active = lambda user: user in frozen or seen.get(user, 0) >= cutoff  # noqa: E731
    stale = {c for c, when in used_at.items() if when < cutoff and not any(map(active, users_of.get(c, ())))}
    gone = [claim for claim in claims if not active(claim[1])
            and all(c in stale for c in computers_of.get(claim[1], set()) | ({claim[3]} if claim[3] else set()))]

    # A long-expired Free/trial plan must not outlive its claim: the next start creates both afresh.
    if apply and gone and ready('entitlements'):
        for _, user, inst, _ in gone:
            con.execute("UPDATE entitlements SET state='cancelled',updated_at=? WHERE plan_id IN ('free','pro_trial') "
                        "AND state='active' AND expires_at<? AND (installation_id=? OR installation_id IN "
                        '(SELECT id FROM app_installations WHERE user_id=?))', (now, cutoff, inst, user))
    for table, user, _, _ in gone:
        remove(table, 'user_id=?', (user,))
    for computer in sorted(stale):
        for table in ('free_device_usage', 'free_device_accounts', 'free_devices'):
            if apply or table != 'free_device_usage':  # its old counts are already in the 13 month figure
                remove(table, 'device_key=?', (computer,))

    # ---- released places: 90 days. Kept while the account still has Free and no other computer, or the next use
    # would escape the computer's shared limit.
    needed = {r[0] for r in rows('entitlements', "SELECT i.user_id FROM entitlements e JOIN app_installations i "
                                 "ON i.id=e.installation_id WHERE e.plan_id='free' AND e.state='active'")}
    needed -= {r[0] for r in rows('free_device_accounts', 'SELECT user_id FROM free_device_accounts '
                                  'WHERE released IS NULL')}
    for computer, user in rows('free_device_accounts', 'SELECT device_key,user_id FROM free_device_accounts '
                               'WHERE released IS NOT NULL AND released<?', (now - RELEASED_SECONDS,)):
        if user not in needed and user not in frozen and computer not in stale:
            remove('free_device_accounts', 'device_key=? AND user_id=?', (computer, user))
    return counts
