-- 8 Dec 2026: AVARA calls you (1.3.1). Additive; server-only like the other tables.
-- Never audio or transcripts: only when a call is, its kind, a short note, how it ended and how long it lasted.
begin;

create table if not exists avara_store.call_phones (
  installation_id text primary key, token_hash text not null unique, subscription text not null, label text not null,
  calls_on integer not null default 1, plan_text text, plan_until bigint, at bigint not null);

create table if not exists avara_store.call_pairings (
  code_hash text primary key, installation_id text not null, expires bigint not null);

create table if not exists avara_store.calls (
  id bigint generated always as identity primary key, installation_id text not null, subject bigint not null,
  kind text not null, note text not null, tz integer not null, due_at bigint not null, next_at bigint not null,
  status text not null, plain integer not null default 0, attempts integer not null default 0, answered_at bigint,
  seconds integer not null default 0, created bigint not null);

create index if not exists calls_due_idx on avara_store.calls (status, next_at);
create index if not exists calls_installation_idx on avara_store.calls (installation_id, due_at);
create index if not exists calls_subject_idx on avara_store.calls (subject, created);

alter table avara_store.call_phones enable row level security;
alter table avara_store.call_pairings enable row level security;
alter table avara_store.calls enable row level security;
revoke all on avara_store.call_phones, avara_store.call_pairings, avara_store.calls from public, anon, authenticated;

commit;
