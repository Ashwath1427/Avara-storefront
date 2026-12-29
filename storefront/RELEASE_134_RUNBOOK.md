# AVARA 1.3.4: release and rollback

Nothing here runs by itself. Each production step needs the owner's OK.

## Before
1. Back up the Supabase `avara_store` schema (dashboard backup or `pg_dump --schema=avara_store`) and check the file opens.
2. Note the live commit (`git rev-parse origin/main`).

## Release, in this order
1. Apply migrations 19, 20, 21, 22, 23. All only add tables.
2. Verify: the nine new tables exist, row level security is on, and `users`, `asp_referrals` counts are unchanged.
3. Deploy the server (push to main). Apps older than 1.3.4 keep their current limits.
4. Give each ASP partner a password with `provision_asp_partner.py` (the ASP portal cannot sign in before this).
5. Check `/`, `/classic`, `/ASP`, `/owner`, sign-in, one download redirect, and the Render log.
6. Only then publish installers. A 1.3.4 app needs the new server.

## Rollback
Redeploy the noted commit (`git revert`, push). The new tables can stay; the old server ignores them.
`migrations/rollback/20261217_134_down.sql` removes them, losing 1.3.4 counts, partner logins and consent records.

## Reset times
India time (Asia/Kolkata, UTC+5:30 all year). Daily screen actions: midnight. Weekly: Monday midnight.
Free website and presentation months follow each licence's own month. Times are stored as UTC epoch seconds.

## Legacy cut-off (proposed 15 January 2027, NOT active)
Set `AVARA_LEGACY_CUTOFF=2027-01-15` on Render only after the owner approves the notice and confirms existing
subscriptions are honoured. From that midnight, apps older than 1.3.4 get the 1.3.4 limits. A 1.3.3 app rejects
the new counts, so its website, presentation and screen features stop until it is updated. Remove the variable to undo.
Note: paid subscriptions bought as "no usage cap" (six-month plans can run to mid-2027) may still be running then.

## Draft customer notice (not sent; needs approval)
Subject: AVARA 1.3.4 and your plan
AVARA 1.3.4 introduces usage limits: Plus 5 websites and 5 presentations a week and 5 screen actions a day;
Pro 10, 10 and 10. Six-month plans double these: Plus 10, 10 and 10; Pro 20 websites and 20 presentations a week and 20 screen actions a day. Free gets
3 websites and 3 presentations a month and 3 screen actions a week. Your current version keeps working as it
does today until 15 January 2027; after that, please update to 1.3.4. Questions: reply to this email.

## Known limits
- The server trusts the version the app reports, so 1.3.3 terms last until the cut-off.
- Watch mode counts as one screen action per session.
