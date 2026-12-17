-- Optional marketing consent. No row means no consent: existing accounts are never opted in.
begin;

create table if not exists avara_store.marketing_consent (
  user_id bigint primary key references avara_store.users(id),
  consented_at bigint not null,
  withdrawn_at bigint,
  source text not null check (source in ('signup','account'))
);

alter table avara_store.marketing_consent enable row level security;
revoke all on avara_store.marketing_consent from public, anon, authenticated, service_role;

commit;
