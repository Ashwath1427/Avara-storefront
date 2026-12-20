-- Removes AVARA Pay tables ONLY while no money has ever been recorded. Otherwise it refuses: switch Pay off with
-- AVARA_PAY_ENABLED=0 and keep the tables. The payment ledger (owner_payment_events) is never touched.
begin;
do $$ begin
    if exists (select 1 from avara_store.pay_receipts) or exists (select 1 from avara_store.pay_refunds)
       or exists (select 1 from avara_store.pay_checkouts where state in ('under_review','correction_requested')) then
        raise exception 'AVARA Pay holds payment records or payments waiting; rollback refused';
    end if;
end $$;
drop table if exists avara_store.pay_settings;
drop table if exists avara_store.pay_outbox;
drop table if exists avara_store.pay_refunds;
drop table if exists avara_store.pay_receipts;
drop table if exists avara_store.pay_evidence;
drop table if exists avara_store.pay_upload_tokens;
drop table if exists avara_store.pay_checkouts;
drop table if exists avara_store.pay_challenges;
drop table if exists avara_store.pay_passkeys;
drop table if exists avara_store.pay_reviewers;
commit;
