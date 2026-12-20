-- AVARA Pay: merchant UPI checkouts, private screenshot records, reviewers, receipts, refunds and email outbox.
-- Number 28. Apply after 26 (Owner mobile role) and 27 (Owner command centre), which hold the payment ledger.
-- Additive only: no existing row or table is changed. Safe to run twice.
begin;
do $$ begin
    if to_regclass('avara_store.owner_payment_events') is null or to_regclass('avara_store.license_orders') is null then
        raise exception 'Apply the universal licensing and Owner command centre migrations first';
    end if;
end $$;

CREATE TABLE IF NOT EXISTS avara_store.pay_reviewers (
  email text PRIMARY KEY, salt bytea, password bytea,
  state text NOT NULL CHECK(state IN ('invited','active','revoked')), code_hash text, code_expires bigint NOT NULL DEFAULT 0,
  code_tries bigint NOT NULL DEFAULT 0, updated bigint NOT NULL);
CREATE TABLE IF NOT EXISTS avara_store.pay_passkeys (
  credential_id text PRIMARY KEY, email text NOT NULL REFERENCES avara_store.pay_reviewers(email), public_key bytea NOT NULL,
  sign_count bigint NOT NULL, created bigint NOT NULL, last_used bigint);
CREATE TABLE IF NOT EXISTS avara_store.pay_challenges (
  id text PRIMARY KEY, session_hash text NOT NULL, action_hash text NOT NULL, challenge text NOT NULL, expires bigint NOT NULL);
CREATE TABLE IF NOT EXISTS avara_store.pay_checkouts (
  order_id bigint PRIMARY KEY REFERENCES avara_store.license_orders(id), user_id bigint NOT NULL REFERENCES avara_store.users(id),
  reference text NOT NULL UNIQUE, amount_paise bigint NOT NULL CHECK(amount_paise>0),
  state text NOT NULL CHECK(state IN ('awaiting_upload','under_review','correction_requested','approved','rejected','cancelled','expired')),
  reason text, corrections bigint NOT NULL DEFAULT 0, late bigint NOT NULL DEFAULT 0, created bigint NOT NULL,
  updated bigint NOT NULL, expires_at bigint NOT NULL, submitted_at bigint, decided_at bigint, decided_by text);
CREATE INDEX IF NOT EXISTS pay_checkouts_user_idx ON avara_store.pay_checkouts(user_id);
CREATE INDEX IF NOT EXISTS pay_checkouts_state_idx ON avara_store.pay_checkouts(state, submitted_at);
CREATE TABLE IF NOT EXISTS avara_store.pay_upload_tokens (
  token_hash text PRIMARY KEY, order_id bigint NOT NULL REFERENCES avara_store.pay_checkouts(order_id), created bigint NOT NULL,
  expires_at bigint NOT NULL, used_at bigint, request_id text);
CREATE TABLE IF NOT EXISTS avara_store.pay_evidence (
  id text PRIMARY KEY, order_id bigint NOT NULL REFERENCES avara_store.pay_checkouts(order_id), object_path text NOT NULL,
  sha256 text NOT NULL, utr_fingerprint text NOT NULL, utr_cipher text NOT NULL,
  state text NOT NULL CHECK(state IN ('uploading','pending','approved','rejected','replaced')),
  submitted_at bigint NOT NULL, resolved_at bigint, delete_after bigint, deleted_at bigint,
  disputed bigint NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS pay_evidence_utr_idx ON avara_store.pay_evidence(utr_fingerprint) WHERE state IN ('pending','approved');
CREATE INDEX IF NOT EXISTS pay_evidence_order_idx ON avara_store.pay_evidence(order_id, submitted_at);
CREATE TABLE IF NOT EXISTS avara_store.pay_receipts (
  number text PRIMARY KEY, order_id bigint NOT NULL UNIQUE REFERENCES avara_store.pay_checkouts(order_id),
  payment_event_id text NOT NULL UNIQUE REFERENCES avara_store.owner_payment_events(id), issued_at bigint NOT NULL,
  snapshot text NOT NULL);
CREATE TABLE IF NOT EXISTS avara_store.pay_refunds (
  id text PRIMARY KEY, order_id bigint NOT NULL REFERENCES avara_store.pay_checkouts(order_id),
  reference_fingerprint text NOT NULL UNIQUE, amount_paise bigint NOT NULL CHECK(amount_paise>0),
  reason text NOT NULL, recorded_at bigint NOT NULL, recorded_by text NOT NULL);
CREATE TABLE IF NOT EXISTS avara_store.pay_outbox (
  id text PRIMARY KEY, user_id bigint, to_email text NOT NULL, kind text NOT NULL, subject text NOT NULL,
  body text NOT NULL, status text NOT NULL CHECK(status IN ('pending','sending','sent','failed')),
  attempts bigint NOT NULL DEFAULT 0, next_attempt bigint NOT NULL, created bigint NOT NULL, sent_at bigint, error text);
CREATE INDEX IF NOT EXISTS pay_outbox_due_idx ON avara_store.pay_outbox(status, next_attempt);
CREATE TABLE IF NOT EXISTS avara_store.pay_settings (
  version bigint PRIMARY KEY, payee_name text NOT NULL, vpa text NOT NULL, qr_object text NOT NULL,
  qr_sha256 text NOT NULL, created bigint NOT NULL, created_by text NOT NULL);

-- Financial records are never deleted, whatever code or script runs.
create or replace function avara_store.keep_financial_record() returns trigger language plpgsql set search_path='' as $$
begin raise exception 'financial records are never deleted'; end $$;
revoke all on function avara_store.keep_financial_record() from public, anon, authenticated, service_role;
drop trigger if exists owner_payment_events_keep on avara_store.owner_payment_events;
create trigger owner_payment_events_keep before delete or truncate on avara_store.owner_payment_events
    for each statement execute function avara_store.keep_financial_record();
drop trigger if exists pay_receipts_keep on avara_store.pay_receipts;
create trigger pay_receipts_keep before delete or truncate on avara_store.pay_receipts
    for each statement execute function avara_store.keep_financial_record();
drop trigger if exists pay_refunds_keep on avara_store.pay_refunds;
create trigger pay_refunds_keep before delete or truncate on avara_store.pay_refunds
    for each statement execute function avara_store.keep_financial_record();

alter table avara_store.pay_reviewers enable row level security;
alter table avara_store.pay_passkeys enable row level security;
alter table avara_store.pay_challenges enable row level security;
alter table avara_store.pay_checkouts enable row level security;
alter table avara_store.pay_upload_tokens enable row level security;
alter table avara_store.pay_evidence enable row level security;
alter table avara_store.pay_receipts enable row level security;
alter table avara_store.pay_refunds enable row level security;
alter table avara_store.pay_outbox enable row level security;
alter table avara_store.pay_settings enable row level security;
revoke all on avara_store.pay_reviewers, avara_store.pay_passkeys, avara_store.pay_challenges, avara_store.pay_checkouts, avara_store.pay_upload_tokens, avara_store.pay_evidence, avara_store.pay_receipts, avara_store.pay_refunds, avara_store.pay_outbox, avara_store.pay_settings
    from public, anon, authenticated, service_role;
commit;
