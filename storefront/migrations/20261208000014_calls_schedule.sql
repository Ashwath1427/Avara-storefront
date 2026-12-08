-- 8 Dec 2026: the clock for AVARA calls. Run AFTER 20261208000013_calls.sql and AFTER the website is live.
-- First, once, save the same secret you put in Render as AVARA_CALLS_CRON_SECRET (type it yourself, never in a file):
--   select vault.create_secret('PASTE-THE-SECRET', 'avara_calls_cron');
-- Every minute: only if a call is due within 90 seconds, wake the server and tell it. So the free server sleeps
-- whenever nothing is booked. To stop: select cron.unschedule('avara-calls'); select cron.unschedule('avara-calls-tidy');

create extension if not exists pg_cron;
create extension if not exists pg_net;

select cron.schedule('avara-calls', '* * * * *', $job$
  select net.http_post(
    url := 'https://avara-storefront.onrender.com/api/calls/tick',
    headers := jsonb_build_object('Content-Type', 'application/json', 'X-Avara-Cron',
      (select decrypted_secret from vault.decrypted_secrets where name = 'avara_calls_cron')),
    body := '{}'::jsonb,
    timeout_milliseconds := 60000)
  where exists (select 1 from avara_store.calls
                where status in ('booked', 'ringing') and next_at <= extract(epoch from now()) + 90);
$job$);

-- Today's plan goes at the end of the day, and call records after 30 days, even if nothing rings.
select cron.schedule('avara-calls-tidy', '7 * * * *', $job$
  update avara_store.call_phones set plan_text = null, plan_until = null where plan_until < extract(epoch from now());
  delete from avara_store.calls where created < extract(epoch from now()) - 2592000
    and next_at < extract(epoch from now()) - 2592000;
$job$);
