-- AVARA Owner command-centre read models and protected audit metadata.
-- Number 27 follows locally verified Owner migration 26 and reserved migrations 23-25.
-- This migration creates empty contracts only; it does not backfill customer classifications,
-- payment evidence, trial origins, usage events, or recycle-bin entries.
begin;

create table if not exists avara_store.owner_account_segments (
  user_id bigint primary key references avara_store.users(id),
  segment text not null check (segment in ('external','internal_founder','internal_test','unknown')),
  reason text not null,
  updated_at bigint not null,
  updated_by text not null
);

create table if not exists avara_store.owner_entitlement_origins (
  entitlement_id bigint primary key references avara_store.entitlements(id),
  origin text not null check (origin in ('purchased','trial','free','complimentary','referral','migrated','unknown')),
  reason text not null,
  updated_at bigint not null,
  updated_by text not null
);

create table if not exists avara_store.owner_payment_events (
  id text primary key,
  source_type text not null check (source_type in ('app_order','website_order','manual')),
  source_id text not null,
  account_id bigint references avara_store.users(id),
  event_type text not null check (event_type in ('receipt','refund')),
  amount_paise bigint not null check (amount_paise > 0),
  currency text not null default 'INR' check (currency = 'INR'),
  occurred_at bigint not null,
  verification_status text not null default 'pending' check (verification_status in ('pending','verified','rejected')),
  evidence_ciphertext text not null,
  evidence_fingerprint text not null,
  idempotency_key text not null unique,
  reverses_event_id text references avara_store.owner_payment_events(id),
  reason text not null,
  recorded_at bigint not null,
  recorded_by text not null,
  verified_at bigint,
  verified_by text,
  check ((event_type = 'receipt' and reverses_event_id is null) or event_type = 'refund')
);
create unique index if not exists owner_payment_evidence_unique_idx
  on avara_store.owner_payment_events(evidence_fingerprint)
  where verification_status in ('pending','verified');
create index if not exists owner_payment_account_idx on avara_store.owner_payment_events(account_id,occurred_at desc);
create index if not exists owner_payment_source_idx on avara_store.owner_payment_events(source_type,source_id,event_type,verification_status);

create table if not exists avara_store.owner_usage_events (
  id text primary key,
  user_id bigint references avara_store.users(id),
  installation_id text references avara_store.app_installations(id),
  feature text not null check (feature in ('website','presentation','screen','ai','calls','remote_control','account')),
  occurred_at bigint not null,
  source text not null check (source in ('client_event','server_event')),
  check (user_id is not null or installation_id is not null)
);
create index if not exists owner_usage_feature_idx on avara_store.owner_usage_events(feature,occurred_at desc);

create table if not exists avara_store.owner_recycle_entries (
  id text primary key,
  source_type text not null check (source_type in ('review','early_access')),
  record_id text not null,
  reason text not null,
  moved_at bigint not null,
  moved_by text not null,
  restored_at bigint,
  restored_by text
);
create index if not exists owner_recycle_source_idx on avara_store.owner_recycle_entries(source_type,record_id,moved_at desc);

alter table avara_store.owner_account_segments enable row level security;
alter table avara_store.owner_entitlement_origins enable row level security;
alter table avara_store.owner_payment_events enable row level security;
alter table avara_store.owner_usage_events enable row level security;
alter table avara_store.owner_recycle_entries enable row level security;
revoke all on avara_store.owner_account_segments, avara_store.owner_entitlement_origins,
  avara_store.owner_payment_events, avara_store.owner_usage_events, avara_store.owner_recycle_entries
  from public, anon, authenticated, service_role;
commit;
