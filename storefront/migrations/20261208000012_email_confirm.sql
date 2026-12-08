-- 8 Dec 2026 (security audit M4): confirm the email of NEW accounts with a 6-digit code. Accounts without a row are
-- never asked, so existing customers are unaffected. Additive; server-only like the other tables.
begin;

create table if not exists avara_store.email_confirm (
  user_id bigint primary key, code_hash text, expires bigint not null default 0, tries integer not null default 0,
  confirmed_at bigint);

alter table avara_store.email_confirm enable row level security;
revoke all on avara_store.email_confirm from public, anon, authenticated;

commit;
