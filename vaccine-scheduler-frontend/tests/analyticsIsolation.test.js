import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { trackEvent } from '../src/utils/analytics.js';

const script = readFileSync(new URL('../index.html', import.meta.url), 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
const PROD = 'G-QRPJVWGW1T';
const STAGING = 'G-STAGING123';
const HOST = 'petvaxcalendar-staging.onrender.com';
function boot(host, id) {
  const appended = [];
  const w = { location: { hostname: host }, localStorage: { getItem: () => null } };
  runInNewContext(script.replaceAll('%VITE_STAGING_GA4_ID%', id), {
    window: w, document: { createElement: () => ({}), head: { appendChild: el => appended.push(el) } }
  });
  return { w, appended };
}
function withWindow(w, fn) {
  const old = globalThis.window;
  globalThis.window = w;
  try { return fn(); } finally { if (old === undefined) delete globalThis.window; else globalThis.window = old; }
}
test('production hosts keep the existing GA4 tag regardless of staging ID', () => {
  for (const host of ['petvaxcalendar.com', 'www.petvaxcalendar.com', 'app.petvaxcalendar.com']) {
    const { w, appended } = boot(host, STAGING);
    assert.equal(w.pvcAnalyticsMeasurementId, PROD);
    assert.equal(appended.length, 1);
    assert.equal(new URL(appended[0].src).searchParams.get('id'), PROD);
  }
});
test('staging loads only the isolated GA4 tag', () => {
  const { w, appended } = boot(HOST, STAGING);
  assert.equal(w.pvcAnalyticsMeasurementId, STAGING);
  assert.equal(appended.length, 1);
  assert.equal(new URL(appended[0].src).searchParams.get('id'), STAGING);
});
test('missing, invalid, unresolved or production IDs fail closed on staging', () => {
  for (const id of ['', 'GTM-ABC', '%VITE_STAGING_GA4_ID%', PROD]) {
    const { w, appended } = boot(HOST, id);
    assert.equal(w.pvcAnalyticsEnabled, undefined);
    assert.equal(appended.length, 0);
    assert.equal(withWindow(w, () => trackEvent('purchase')), false);
  }
});
test('unknown hosts never load or send analytics', () => {
  for (const host of ['localhost', 'preview.onrender.com', 'petvaxcalendar.com.evil.example']) {
    const { w, appended } = boot(host, STAGING);
    w.gtag = () => assert.fail('unexpected tag call');
    assert.equal(appended.length, 0);
    assert.equal(withWindow(w, () => trackEvent('purchase')), false);
  }
});
test('staging explicitly routes events only to its configured destination', () => {
  const { w } = boot(HOST, STAGING);
  assert.equal(withWindow(w, () => trackEvent('purchase', { transaction_id: 'cs_test_example', send_to: PROD })), true);
  const last = w.dataLayer.at(-1);
  assert.equal(last[1], 'purchase');
  assert.equal(last[2].send_to, STAGING);
});
test('staging never falls back to Zaraz', () => {
  const { w } = boot(HOST, STAGING);
  delete w.gtag;
  w.zaraz = { track: () => assert.fail('unexpected fallback') };
  assert.equal(withWindow(w, () => trackEvent('purchase')), false);
});
test('production rejects test purchases but still sends normal live analytics', () => {
  const { w } = boot('petvaxcalendar.com', STAGING);
  const initial = w.dataLayer.length;
  assert.equal(withWindow(w, () => trackEvent('purchase', { transaction_id: 'cs_test_example' })), false);
  assert.equal(w.dataLayer.length, initial);
  assert.equal(withWindow(w, () => trackEvent('purchase', { transaction_id: 'cs_live_example' })), true);
  assert.equal(w.dataLayer.at(-1)[2].transaction_id, 'cs_live_example');
});
