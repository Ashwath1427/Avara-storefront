-- Server-owned monthly counters for paid plans, shared across installations.
begin;

create table if not exists avara_store.plan_feature_usage (
  owner_key text not null,
  period integer not null,
  feature text not null check (feature in ('website','presentation','screen')),
  count integer not null default 0 check (count >= 0),
  primary key (owner_key, period, feature)
);

alter table avara_store.plan_feature_usage enable row level security;
revoke all on avara_store.plan_feature_usage from public, anon, authenticated, service_role;

commit;
