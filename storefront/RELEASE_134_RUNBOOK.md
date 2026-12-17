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

## Reset times (proposed, for the owner's approval)
All resets use UTC. Daily: 00:00 UTC (5:30 AM India). Weekly: Monday 00:00 UTC (5:30 AM Monday).
Free website and presentation months follow each licence's own month. To use India time instead, one function
on the server and one in the app change.

## Known limits
- The server trusts the version the app reports, so 1.3.3 terms last as long as 1.3.3 is allowed. Pick a sunset date.
- Watch mode counts as one screen action per session.
