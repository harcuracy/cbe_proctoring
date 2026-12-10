// An in-memory DOM fixture exercises async UI state without real credentials.
import test from 'node:test';
import assert from 'node:assert/strict';
import {setImmediate} from 'node:timers/promises';
import {createKeyManager} from '../src/lib/api-key-manager.mjs';

class Element {
  constructor(tagName = 'div') {
    this.tagName = tagName; this.children = []; this.dataset = {}; this.listeners = {};
    this.value = ''; this.disabled = false; this.checked = false; this.open = false;
  }
  append(...elements) { elements.forEach(element => { element.parentElement = this; this.children.push(element); }); }
  replaceChildren(...elements) { this.children = []; this.append(...elements); }
  setAttribute() {}
  addEventListener(name, listener) { (this.listeners[name] ??= []).push(listener); }
  fire(name) { for (const listener of this.listeners[name] ?? []) listener({preventDefault() {}}); }
  showModal() { this.open = true; }
  close() { this.open = false; queueMicrotask(() => this.fire('close')); }
  reset() {}
  get selectedOptions() { return this.options.filter(option => option.value === this.value); }
}
const descendants = element => element.children.flatMap(child => [child, ...descendants(child)]);
const settle = async () => { await setImmediate(); await setImmediate(); };
const catalog = caller => ({data: {items: ['keys:manage', 'results:read'].map(permission => ({permission, description: permission})), caller}});
const key = (overrides = {}) => ({key_id: 'key-a', name: 'Platform', status: 'active', version: 1,
  permissions: ['results:read'], created_at: '2026-12-10T12:00:00Z', expires_at: null, rotated_to_id: null, ...overrides});

function fixture(request, caller = {key_id: null, permissions: ['*'], expires_at: null}) {
  const elements = new Map();
  const ids = ['create-dialog', 'action-dialog', 'secret-dialog', 'create-form', 'action-form', 'create-submit',
    'action-submit', 'name', 'profile', 'expiry', 'date-label', 'date', 'permissions', 'permission-summary',
    'create-status', 'action-status', 'action-title', 'action-description', 'overlap-label', 'overlap',
    'secret', 'copy-status', 'secret-expiry', 'secret-done', 'copy', 'new'];
  for (const id of ids) elements.set(`api-key-${id}`, new Element());
  for (const id of ['rows', 'refresh', 'previous', 'next', 'empty', 'page', 'status']) elements.set(`api-keys-${id}`, new Element());
  const $ = id => elements.get(id);
  $('api-key-profile').options = ['platform', 'reporting', 'grader', 'custom'].map(value => ({value}));
  $('api-key-profile').value = 'platform'; $('api-key-expiry').value = '90';
  $('api-key-permissions').parentElement = new Element('details');
  const doc = {
    defaultView: new Element(), getElementById: $,
    createElement: tag => new Element(tag),
    querySelectorAll(selector) {
      if (selector === '[data-key-close]') return [];
      if (selector.startsWith('#api-key-permissions')) return descendants($('api-key-permissions')).filter(element =>
        element.tagName === 'input' && (!selector.includes(':checked') || element.checked));
      if (selector === '#api-keys-rows button') return descendants($('api-keys-rows')).filter(element => element.tagName === 'button');
      return [];
    },
  };
  let authorized = true;
  const calls = [], retired = [];
  const manager = createKeyManager({document: doc, isAdmin: () => authorized,
    onCredentialRetired: message => retired.push(message),
    request: async (path, options) => {
      calls.push({path, options});
      if (request) return request(path, options, caller);
      return path.endsWith('/permissions') ? catalog(caller) : {data: {items: [], offset: 0, has_more: false}};
    }});
  return {$, doc, manager, calls, retired, authorize: value => { authorized = value; }};
}

test('anonymous view does not fetch keys; permission failure disables creation', async () => {
  const view = fixture(async () => { throw Object.assign(new Error('Forbidden'), {status: 403}); });
  view.authorize(false); await view.manager.load();
  assert.equal(view.calls.length, 0);
  assert(view.$('api-key-new').disabled);
  view.authorize(true); await view.manager.load();
  assert(view.$('api-key-new').disabled);
  assert.match(view.$('api-keys-status').textContent, /keys:manage/);
});

test('create uses selected grants, reveals secret once and clears it on dialog close', async () => {
  const secret = 'synthetic-one-time-secret';
  const view = fixture(async (path, options, caller) => {
    if (options?.method === 'POST') return {data: {key: key(), api_key: secret}};
    return path.endsWith('/permissions') ? catalog(caller) : {data: {items: [], offset: 0, has_more: false}};
  });
  await view.manager.load(); view.$('api-key-new').fire('click');
  view.$('api-key-name').value = 'Reporting';
  view.$('api-key-profile').value = 'reporting'; view.$('api-key-profile').fire('change');
  view.$('api-key-create-form').fire('submit'); await settle();
  const issued = view.calls.find(call => call.options?.method === 'POST');
  assert.deepEqual(issued.options.body.permissions, ['results:read']);
  assert.equal(view.$('api-key-secret').value, secret);
  assert(view.$('api-key-secret-dialog').open);
  view.$('api-key-secret-done').fire('click'); await settle();
  assert.equal(view.$('api-key-secret').value, '');
});

test('credential change discards a delayed creation response', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const view = fixture(async (path, options, caller) => {
    if (options?.method === 'POST') return pending;
    return path.endsWith('/permissions') ? catalog(caller) : {data: {items: [], offset: 0, has_more: false}};
  });
  await view.manager.load(); view.$('api-key-new').fire('click');
  view.$('api-key-name').value = 'Reporting';
  view.$('api-key-profile').value = 'reporting'; view.$('api-key-profile').fire('change');
  view.$('api-key-create-form').fire('submit');
  view.manager.clear(); view.authorize(false);
  finish({data: {key: key(), api_key: 'discard-me'}}); await settle();
  assert(!view.$('api-key-secret-dialog').open);
  assert.equal(view.$('api-key-secret').value, '');
  assert.equal(view.$('api-keys-rows').children.length, 0);
});

test('self rotation preserves replacement before sign-out and never reloads with the old key', async () => {
  const caller = {key_id: 'key-a', permissions: ['keys:manage', 'results:read'], expires_at: null};
  const view = fixture(async (path, options, identity) => {
    if (options?.method === 'POST') return {data: {key: key({key_id: 'key-b'}), api_key: 'replacement-only-once'}};
    return path.endsWith('/permissions') ? catalog(identity) : {data: {items: [key()], offset: 0, has_more: false}};
  }, caller);
  await view.manager.load();
  view.doc.querySelectorAll('#api-keys-rows button').find(button => button.textContent === 'Rotate').fire('click');
  view.$('api-key-overlap').value = '0'; view.$('api-key-action-form').fire('submit'); await settle();
  assert.equal(view.calls.length, 3);
  assert.deepEqual(view.calls[2].options.body, {expected_version: 1, overlap_seconds: 0});
  assert.equal(view.retired.length, 0);
  assert.equal(view.$('api-key-secret').value, 'replacement-only-once');
  view.$('api-key-secret-done').fire('click'); await settle();
  assert.equal(view.retired.length, 1);
  assert.equal(view.$('api-key-secret').value, '');
});
