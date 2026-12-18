# Data retention (approved 18 December 2026)

Code: `retention.py`. It only deletes quota and abuse-prevention records.

| Record (tables) | Deleted |
|---|---|
| Retry IDs (`free_usage_requests`) | 30 days after the request |
| Usage counts (`account_free_usage`, `free_usage`, `free_usage_imports`, `free_device_usage`, `plan_feature_usage`, `remote_month_usage`, `remote_month_sessions`, `ai_turns`) | 13 months after the period started |
| Released places (`free_device_accounts`) | 90 days after release |
| Computer and trial records (`free_devices`, `free_device_accounts`, `free_plan_claims`, `pro_trial_claims`) | 24 months after last use |

**Never deleted:** accounts, orders and payments, entitlements and their history, referral ledgers, audit log.

## Last use
The latest of: the app checking in, website sign-in expiry, plan expiry, an order, a Free claim or a use on the computer.
A claim goes only when both the account and every computer it is tied to have been unused for 24 months, so one active
person on a computer keeps every trial record for it. When a claim goes, its long-expired Free or trial plan is marked
cancelled; the next start creates both again. After that the computer and account are eligible as new ones.

## Exceptions
- A **paused** plan counts as in use.
- An account with a **waiting order** (including on hold) is not touched, nor are computers it used.
- **Disputes:** list the account numbers in `AVARA_RETENTION_HOLD` (for example `12,57`) until resolved.
- A released place is kept past 90 days while the account still has Free and no other computer, so it cannot escape the
  computer's shared limit.
- Usage counts that are only keyed to a computer or installation are removed by age even when an account is held. They
  are over 13 months old and limit nothing.

## Account deletion
Removed at once: sessions, reviews, rewards, logged emails, email confirmation, AI verification, marketing choice, early
access registration, and the Supabase copy. An account that used Free or a trial becomes "Deleted user"; its claim stays
until it expires as above. The audit entry names the customer only when there are orders or a paid plan.

## Running it
`AVARA_RETENTION` on Render:
- unset: **dry run**. Once a day it logs what it would delete. Nothing is deleted.
- `on`: deletes, and writes one audit entry (`retention_cleanup`, counts only) when something was removed.
- `off`: no schedule.

The schedule is one thread inside the existing web service (first run 2 minutes after start, then daily). No cron job and
no extra cost. Passes run inside the store's global lock, so overlapping instances cannot double-delete.

Preview any time, signed in as Owner: `GET /api/owner/retention` (counts only, never deletes).

**Before switching to `on`:** review the preview, and take a database backup. Deletion cannot be undone except from a backup.

## Limits
- Entries written by earlier versions of the audit log are not rewritten.
- Database backups keep deleted rows until the backups themselves expire.
- No database migration is needed.
