// Run: node --test storefront/security_tests/plan_time.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import '../plan-time.js';

const {describe, duration, date, sync} = globalThis.AvaraTime;
const DAY = 86400, start = 1_766_100_000;
const trial = {state: 'active', plan_id: 'pro_trial', starts_at: start, expires_at: start + 7 * DAY};

test('a 7-day trial never reads 7 days after it started', () => {
  assert.equal(describe(trial, start).text, '7 days 0 hours left');
  assert.equal(describe(trial, start + 1).text, '6 days 23 hours 59 minutes left');
  assert.equal(describe(trial, start + DAY - 600).text, '6 days 0 hours 10 minutes left');  // the reported case: almost 24 hours in
  assert.equal(describe(trial, start + DAY + 1).text, '5 days 23 hours 59 minutes left');
});

test('boundaries: last day, last hour, last minute, the expiry second', () => {
  assert.equal(describe(trial, trial.expires_at - DAY).text, '1 day 0 hours left');
  assert.equal(describe(trial, trial.expires_at - DAY + 1).text, '23 hours 59 minutes left');
  assert.equal(describe(trial, trial.expires_at - 3600).text, '1 hour left');
  assert.equal(describe(trial, trial.expires_at - 60).text, '1 minute left');
  assert.equal(describe(trial, trial.expires_at - 1).text, 'less than 1 minute left');
  assert.deepEqual([describe(trial, trial.expires_at).text, describe(trial, trial.expires_at).state], ['Expired', 'expired']);
  assert.equal(describe(trial, trial.expires_at + 9 * DAY).text, 'Expired');
});

test('the bar shows elapsed time', () => {
  assert.equal(describe(trial, start).elapsed, 0);
  assert.equal(describe(trial, start + 3.5 * DAY).elapsed, 0.5);
  assert.equal(describe(trial, trial.expires_at).elapsed, 1);
});

test('every plan length, and an extension', () => {
  for (const [plan_id, days] of [['free', 30], ['basic', 30], ['pro', 30], ['six_month_basic', 180], ['six_month_pro', 180]]) {
    assert.equal(describe({state: 'active', plan_id, starts_at: start, expires_at: start + days * DAY}, start + 1).text, `${days - 1} days 23 hours 59 minutes left`);
  }
  assert.equal(describe({...trial, expires_at: trial.expires_at + 30 * DAY}, trial.expires_at).text, '30 days 0 hours left');
});

test('paused stands still, cancelled and expired never count down', () => {
  const paused = {...trial, state: 'paused', paused_at: start + 2 * DAY};
  assert.equal(describe(paused, start + 3 * DAY).text, 'Paused with 5 days 0 hours left');
  assert.equal(describe(paused, start + 300 * DAY).text, 'Paused with 5 days 0 hours left');
  assert.equal(describe({...trial, state: 'cancelled'}, start + 1).text, 'Cancelled');
  assert.equal(describe({...trial, state: 'expired'}, start + 1).text, 'Expired');
  assert.match(describe({...trial, plan_id: 'free'}, trial.expires_at).text, /^Expired/);
});

test('the server clock decides, not this device', () => {
  sync(trial.expires_at + 5);                       // the server says it is over, whatever this device thinks
  assert.equal(describe(trial).state, 'expired');
  sync(start + 1);
  assert.equal(describe(trial).text, '6 days 23 hours 59 minutes left');
});

test('the same moment reads the same in every timezone, and dates are India time', () => {
  const expires = Date.UTC(2026, 11, 25, 20, 0) / 1000;  // already 26 December in India
  for (const tz of ['Asia/Kolkata', 'UTC', 'America/Los_Angeles', 'Pacific/Auckland']) {
    process.env.TZ = tz;
    assert.match(date(expires), /^26 Dec 2026, 1:30 am IST$/i, tz);
    assert.equal(describe(trial, start + DAY).text, '6 days 0 hours left', tz);
  }
  assert.equal(duration(90061), '1 day 1 hour 1 minute');
});
