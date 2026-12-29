-- 28 Nov 2026 (owner request): see each customer's plan usage on the owner page.
-- The app reports how much of its Basic allowances it has used (websites, presentations, screen tasks) with its
-- regular activation check; the store keeps the latest report per installation. Additive and nullable: older apps
-- simply don't send it, and the server only writes these columns once they exist.
begin;

alter table avara_store.app_installations add column if not exists usage_json text;
alter table avara_store.app_installations add column if not exists usage_at bigint;

commit;
