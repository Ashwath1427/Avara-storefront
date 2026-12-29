-- 1.3.4: AVARA Free on shared computers: up to three accounts share one allowance. Adds tables only; no existing row
-- is changed. 000024 is left for the founder passkeys migration developed separately.
begin;

create table if not exists avara_store.free_devices (
  device_key text primary key,
  started bigint not null
);

create table if not exists avara_store.free_device_accounts (
  device_key text not null references avara_store.free_devices(device_key),
  user_id bigint not null,
  linked bigint not null,
  last_used bigint not null,
  moved bigint not null default 0,
  released bigint,
  primary key (device_key, user_id)
);
create unique index if not exists free_device_one_computer on avara_store.free_device_accounts(user_id) where released is null;

create table if not exists avara_store.free_device_usage (
  device_key text not null references avara_store.free_devices(device_key),
  feature text not null,
  period_start bigint not null,
  count integer not null default 0 check (count >= 0),
  primary key (device_key, feature, period_start)
);

create table if not exists avara_store.free_usage_requests (
  user_id bigint not null,
  request_id text not null,
  created bigint not null,
  primary key (user_id, request_id)
);

alter table avara_store.free_devices enable row level security;
alter table avara_store.free_device_accounts enable row level security;
alter table avara_store.free_device_usage enable row level security;
alter table avara_store.free_usage_requests enable row level security;

revoke all on avara_store.free_devices, avara_store.free_device_accounts, avara_store.free_device_usage,
  avara_store.free_usage_requests from public, anon, authenticated, service_role;

commit;
