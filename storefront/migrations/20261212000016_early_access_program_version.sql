-- Keep historic 1.3.3 wait-list registrations distinct from new 1.3.4 signups.
-- Existing rows receive 1.3.3 via the column default; the current backend writes
-- 1.3.4 explicitly for new submissions. Additive only; no rows are rewritten.
begin;

alter table avara_store.early_access_registrations
  add column if not exists program_version text not null default '1.3.3';

commit;
