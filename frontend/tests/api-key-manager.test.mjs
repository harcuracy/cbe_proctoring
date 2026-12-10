import test from 'node:test';
import assert from 'node:assert/strict';
import {KEY_PROFILES, canGrant, keyExpiry, keyActionAllowed} from '../src/lib/api-key-manager.mjs';

test('suggested integration profiles never delegate key management or unrestricted access', () => {
  for (const permissions of Object.values(KEY_PROFILES)) {
    assert(!permissions.includes('*'));
    assert(!permissions.includes('keys:manage'));
  }
  assert.deepEqual(KEY_PROFILES.reporting, ['results:read']);
  assert(canGrant(['*'], KEY_PROFILES.platform));
  assert(!canGrant(['keys:manage', 'results:read'], KEY_PROFILES.platform));
  assert(canGrant(['keys:manage', 'results:read'], KEY_PROFILES.reporting));
});

test('expiry supports bounded lifetimes and rejects missing or past custom dates', () => {
  const now = new Date('2026-12-10T12:00:00Z');
  assert.equal(keyExpiry('30', '', now), '2027-01-09T12:00:00.000Z');
  assert.equal(keyExpiry('never', '', now), null);
  assert.throws(() => keyExpiry('custom', '', now));
  assert.throws(() => keyExpiry('custom', '2026-01-01', now));
  assert.throws(() => keyExpiry('0', '', now));
  assert(new Date(keyExpiry('custom', '2027-01-01', now)) > now);
});

test('rotation and revocation reflect expiry, previous rotation and delegated grants', () => {
  const key = {status: 'active', permissions: ['results:read'], expires_at: '2027-01-01T00:00:00Z', rotated_to_id: null};
  const now = new Date('2026-12-10T12:00:00Z');
  assert(keyActionAllowed(key, ['*'], 'rotate', now));
  assert(!keyActionAllowed(key, ['keys:manage'], 'rotate', now));
  assert(!keyActionAllowed({...key, expires_at: '2026-01-01T00:00:00Z'}, ['*'], 'rotate', now));
  assert(!keyActionAllowed({...key, status: 'retiring', rotated_to_id: 'replacement'}, ['*'], 'rotate', now));
  assert(keyActionAllowed({...key, status: 'retiring'}, ['*'], 'revoke', now));
  assert(!keyActionAllowed({...key, status: 'revoked'}, ['*'], 'revoke', now));
});
