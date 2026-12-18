-- Rollback for 000025. Normally not needed: set AVARA_SHARED_FREE=0 (or deploy the previous server) and keep the tables.
-- Dropping them forgets which accounts share a computer. Account usage counters are not touched.
begin;
drop table if exists avara_store.free_usage_requests;
drop table if exists avara_store.free_device_usage;
drop table if exists avara_store.free_device_accounts;
drop table if exists avara_store.free_devices;
delete from avara_store.remote_month_sessions where owner_key like 'device:%';
delete from avara_store.remote_month_usage where owner_key like 'device:%';
commit;
