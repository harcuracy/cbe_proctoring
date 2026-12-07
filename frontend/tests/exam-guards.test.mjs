import test from 'node:test';
import assert from 'node:assert/strict';
import {blockedShortcut, computerSupported, liveTrack} from '../src/lib/exam-guards.mjs';

test('desktop gate rejects phone, tablet and iPad desktop-mode signals without rejecting touch laptops', () => {
  assert.equal(computerSupported({userAgent: 'Mozilla Windows NT 10.0', maxTouchPoints: 10, platform: 'Win32'}), true);
  for (const nav of [{userAgent: 'Android Tablet'}, {userAgent: 'iPhone'}, {userAgentData: {mobile: true}}, {platform: 'MacIntel', maxTouchPoints: 5}]) assert.equal(computerSupported(nav), false);
});
test('exam shortcut restrictions leave answer editing and browser escape available', () => {
  assert.equal(blockedShortcut({key: 't', ctrlKey: true}), true);
  assert.equal(blockedShortcut({key: 'n', metaKey: true}), true);
  assert.equal(blockedShortcut({key: 'F11'}), true);
  for (const key of ['Escape', 'a', 'ArrowRight']) assert.equal(blockedShortcut({key}), false);
  assert.equal(blockedShortcut({key: 'c', ctrlKey: true}), false);
});
test('disconnected, muted and disabled media do not satisfy monitoring requirements', () => {
  const track = {kind: 'audio', readyState: 'live', enabled: true, muted: false};
  const stream = {getTracks: () => [track]};
  assert.equal(liveTrack(stream, 'audio'), true);
  assert.equal(liveTrack(stream, 'video'), false);
  track.muted = true; assert.equal(liveTrack(stream, 'audio'), false);
  track.muted = false; track.enabled = false; assert.equal(liveTrack(stream, 'audio'), false);
  track.enabled = true; track.readyState = 'ended'; assert.equal(liveTrack(stream, 'audio'), false);
});
