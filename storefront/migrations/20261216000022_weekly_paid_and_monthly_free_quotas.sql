-- One stable rollout week for every account. Reapplying does not move it.
-- Apply after 20. Existing monthly rows stay intact. Free retains its original 30-day anchor.
begin;

create table if not exists avara_store.plan_feature_usage_migrations (
  id integer primary key check (id = 1),
  migrated_at bigint not null
);
insert into avara_store.plan_feature_usage_migrations (id, migrated_at)
values (1, floor(extract(epoch from current_timestamp))::bigint)
on conflict (id) do nothing;

alter table avara_store.plan_feature_usage_migrations enable row level security;
revoke all on avara_store.plan_feature_usage_migrations from public, anon, authenticated, service_role;

commit;
