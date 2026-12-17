# ASP isolation and CSP rollout

## Findings and scope

* **High — shared ASP identity and unscoped records.** The previous login
  compared one environment password and returned the fixed identity
  `asp:lavith`. Dashboard queries and email lookups had no partner predicate.
  Anyone holding that password could see all referrals and email consenting
  contacts across the entire list. The new ownership join and per-account
  sessions enforce isolation on the server.
* **Medium — incomplete CSP.** The previous policy only restricted framing.
  It did not restrict script execution or resource origins. The new policy is
  report-only, so it provides visibility and does not yet block injection.
* **Additional hardening.** Cookie-authenticated mutations reject foreign
  origins, Render cookies require Secure, and ASP audit entries omit passwords,
  tokens, email bodies and subjects. Partner-specific duplicate checks avoid
  disclosing another partner's referral through a global duplicate response.
  Existing parameterized ASP queries and escaped partner-rendered fields were
  reviewed. Owner review uses text nodes.

Local synthetic tests cover two partners, direct cross-partner email requests,
Owner separation, CSRF, session expiry/logout/deactivation, rate limiting,
legacy data preservation, password hashing, and CSP script hashes. Storefront
and licensing regression tests exercise order approval and download gates.
The dependency audit resolved the declared requirements against the public
advisory database and found no known vulnerabilities at the time of testing.

## Remaining limitations

No production database or Render settings were accessed or changed. The
PostgreSQL migration and rollback have not been rehearsed on a PostgreSQL
staging instance. Exact deployed dependency versions were not available for
audit. Browser compatibility with the report-only policy, particularly Google
Picker, remains unverified. Payment confirmation was tested with synthetic
data and mocked integrations, without real payments. A report-only CSP does
not prevent XSS. Further review and penetration testing remain appropriate.

## Local changes

ASP accounts now have unique IDs and salted PBKDF2-SHA256 password hashes.
Sessions are separate from Owner sessions, expire after 12 hours, and are
revoked on logout or account deactivation. Partner data is scoped by the
server-side referral ownership mapping. Only Owners can review referrals or
set targets. The previous shared password and sessions are no longer accepted.

The CSP report-only header uses SHA-256 hashes for static inline scripts.
Inline styles remain permitted because the current UI uses inline styles and
runtime style updates. Google sign-in/Picker uses explicit Google origins.
The policy excludes unsafe-eval and wildcard sources. Browser testing of
Google Picker, embedded media and authenticated flows is still required
before enforcement. Reports record only the effective directive.

## Before rollout

1. Back up the private database and verify a restore in staging. Review the
   attribution of all existing referrals to Lavith. If any belong elsewhere,
   prepare an explicit reviewed ownership mapping before running the migration.
2. Pause ASP writes and Owner ASP edits during migration and deployment.
   Apply migration 21 after migrations 18–20. It preserves original tables
   and copies existing targets and referral ownership to the Lavith identity.
3. Provision each partner with a unique password. The offline command
   `python -m storefront.provision_asp_partner` prompts without echoing and
   prints SQL for authorized review. Protect the output as credential material.
   Apply it through an approved database change. Lavith starts inactive until
   provisioned. The command never connects to a database.
4. Deploy the matching application only with explicit approval. Verify two
   synthetic accounts cannot read or email each other's referrals, Owner
   review works, old cookies fail, and logout revokes sessions. Remove synthetic
   test data only under an approved cleanup procedure.
5. Observe report-only CSP violations and test real browser sign-in,
   downloads, order/payment confirmation, Owner, ASP and optional Google
   Picker. Adjust only documented required origins. After compatibility
   approval, change the header to Content-Security-Policy and retain the
   framing protection. No enforced policy change is included here.

## Rollback

Pause ASP writes first. Keep the new tables and ownership data intact.
Disable ASP routes at the application or ingress before reverting to an older
version, since the old shared-password implementation cannot isolate partners.
Do not restore the shared password or reopen ASP until a compatible fix is
ready. Reconcile any referrals created after migration and verify target and
ownership counts from the backup. Restore database state only using the
approved recovery process after assessing post-migration writes. Existing
legacy email keys and new partner-scoped keys can differ, so the old ASP
workflow is not a safe rollback path.
