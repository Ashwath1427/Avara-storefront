-- Owner session role separation and reversible Owner archive metadata.
-- Apply after the reserved migrations 23, 24, and 25. No customer records are rewritten.
begin;
alter table avara_store.owner_sessions add column if not exists access_role text not null default 'full' check (access_role in ('full','mobile'));
create table if not exists avara_store.owner_archives (
  id text primary key, source_type text not null check (source_type in ('app_order','website_order','entitlement')),
  record_id text not null, reason text not null, archived_at bigint not null, archived_by text not null,
  restored_at bigint, restored_by text
);
create index if not exists owner_archives_source_idx on avara_store.owner_archives(source_type,record_id,archived_at desc);
alter table avara_store.owner_archives enable row level security;
revoke all on avara_store.owner_archives from public, anon, authenticated, service_role;
commit;

