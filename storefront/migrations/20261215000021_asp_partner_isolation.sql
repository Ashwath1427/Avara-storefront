-- Apply before the new application. Existing single-partner records belong to Lavith.
-- Review that attribution before applying. No existing referrals are deleted.
begin;
create table if not exists avara_store.asp_partners (
  id text primary key check (id ~ '^[a-z][a-z0-9_-]{2,39}$'),
  display_name text not null, password_hash text, active boolean not null default false
);
insert into avara_store.asp_partners(id,display_name,active) values ('lavith','Lavith',false)
  on conflict(id) do nothing;
create table if not exists avara_store.asp_partner_sessions (
  token_hash text primary key, partner_id text not null references avara_store.asp_partners(id),
  created bigint not null, expires bigint not null
);
create index if not exists asp_partner_sessions_expiry_idx on avara_store.asp_partner_sessions(expires);
create table if not exists avara_store.asp_referral_owners (
  referral_id bigint primary key references avara_store.asp_referrals(id),
  partner_id text not null references avara_store.asp_partners(id)
);
create index if not exists asp_referral_owners_partner_idx on avara_store.asp_referral_owners(partner_id);
insert into avara_store.asp_referral_owners(referral_id,partner_id)
  select id,'lavith' from avara_store.asp_referrals on conflict(referral_id) do nothing;
create table if not exists avara_store.asp_partner_settings (
  partner_id text not null references avara_store.asp_partners(id), month text not null,
  join_target integer not null default 0 check(join_target>=0),
  income_target_paise bigint not null default 0 check(income_target_paise>=0),
  basic_commission_paise bigint not null default 0 check(basic_commission_paise>=0),
  pro_commission_paise bigint not null default 0 check(pro_commission_paise>=0),
  updated_at bigint not null, updated_by text not null, primary key(partner_id,month)
);
insert into avara_store.asp_partner_settings
  select 'lavith',month,join_target,income_target_paise,basic_commission_paise,pro_commission_paise,updated_at,updated_by
  from avara_store.asp_month_settings on conflict(partner_id,month) do nothing;
alter table avara_store.asp_partners enable row level security;
alter table avara_store.asp_partner_sessions enable row level security;
alter table avara_store.asp_referral_owners enable row level security;
alter table avara_store.asp_partner_settings enable row level security;
revoke all on avara_store.asp_partners, avara_store.asp_partner_sessions,
  avara_store.asp_referral_owners, avara_store.asp_partner_settings from public, anon, authenticated, service_role;
commit;
