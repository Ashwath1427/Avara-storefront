-- 7 Dec 2026 (AVARA 1.3.0): AVARA AI. ai_turns: one row per message (and per bundle of Watch mode checks): who,
-- which week, how many model calls; never any text. ai_unlimited: accounts the OWNER gave unlimited use (owner page
-- or SQL only). ai_beta: who may use it during the beta (same). ai_verify: email confirmation codes (hashed). Additive; server-only like the other tables.
begin;

create table if not exists avara_store.ai_turns (
  user_id bigint not null, week bigint not null, turn text not null, part integer not null default 0,
  calls integer not null default 0, at bigint not null, primary key (user_id, week, turn, part));
create index if not exists ai_turns_at_idx on avara_store.ai_turns (at);

create table if not exists avara_store.ai_unlimited (user_id bigint primary key, at bigint not null);
create table if not exists avara_store.ai_beta (user_id bigint primary key, at bigint not null);
create table if not exists avara_store.ai_verify (
  user_id bigint primary key, code_hash text, expires bigint not null default 0, tries integer not null default 0,
  verified_at bigint);

alter table avara_store.ai_turns enable row level security;
alter table avara_store.ai_unlimited enable row level security;
alter table avara_store.ai_verify enable row level security;
alter table avara_store.ai_beta enable row level security;
revoke all on avara_store.ai_turns, avara_store.ai_unlimited, avara_store.ai_beta, avara_store.ai_verify from public, anon, authenticated;

commit;
