-- Read-only. Run before and after switching sharing on. Existing claims must be unchanged, and no computer may show
-- more than three places. Before the switch the second and third queries return nothing.
select count(*) as free_claims, count(machine_hash) as claims_with_computer from avara_store.free_plan_claims;
select device_key, count(*) filter (where released is null) as places
  from avara_store.free_device_accounts group by device_key having count(*) filter (where released is null) > 3;
select count(*) as computers, (select count(*) from avara_store.free_device_accounts where released is null) as linked
  from avara_store.free_devices;
