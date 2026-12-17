-- Monthly remote-control allowances by plan. Counts are server-side and cannot be reset by the desktop client.
begin;

create table if not exists avara_store.remote_month_usage (
  owner_key text not null,
  period integer not null,
  used_seconds integer not null default 0 check (used_seconds >= 0),
  primary key (owner_key, period)
);

create table if not exists avara_store.remote_month_sessions (
  id text primary key,
  owner_key text not null,
  period integer not null,
  started_at bigint not null,
  reserved_seconds integer not null check (reserved_seconds > 0)
);

create index if not exists remote_month_sessions_owner_idx
  on avara_store.remote_month_sessions(owner_key, period);

alter table avara_store.remote_month_usage enable row level security;
alter table avara_store.remote_month_sessions enable row level security;
revoke all on avara_store.remote_month_usage, avara_store.remote_month_sessions
  from public, anon, authenticated, service_role;

commit;
