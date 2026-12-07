-- 7 Dec 2026: AVARA AI for the owner's own computers (no account, no sign-in). Written only from the owner page or
-- SQL. Additive; server-only like the other tables. (ai_verify from the previous migration is no longer used.)
begin;

create table if not exists avara_store.ai_owner_computers (
  installation_id text primary key, label text not null, at bigint not null);

alter table avara_store.ai_owner_computers enable row level security;
revoke all on avara_store.ai_owner_computers from public, anon, authenticated;

commit;
