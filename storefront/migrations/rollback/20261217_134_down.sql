-- Removes only what 19-23 added. Normally NOT needed: the older server ignores these tables.
-- Running it discards 1.3.4 usage counts, ASP partner logins and consent records; back up first.
begin;
drop table if exists avara_store.asp_partner_sessions, avara_store.asp_referral_owners,
  avara_store.asp_partner_settings, avara_store.asp_partners;
drop table if exists avara_store.remote_month_sessions, avara_store.remote_month_usage;
drop table if exists avara_store.plan_feature_usage, avara_store.plan_feature_usage_migrations;
drop table if exists avara_store.marketing_consent;
commit;
