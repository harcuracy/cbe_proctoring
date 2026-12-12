import assert from 'node:assert/strict';
import test from 'node:test';

import {analyzeFrame, clearFrameChallenge} from '../src/lib/api-client.mjs';

test('pipelines next_frame_challenge after first upload and skips extra challenge requests', async () => {
  clearFrameChallenge();
  const calls = [];
  const request = async (url, options = {}) => {
    calls.push({url, headers: options.headers || {}});
    if (url.endsWith('/frame-challenge')) {
      return {data: {challenge: 'ch-1', expires_at: new Date(Date.now() + 30000).toISOString()}};
    }
    if (url.endsWith('/analyze-frame')) {
      const n = calls.filter(c => c.url.endsWith('/analyze-frame')).length;
      return {
        data: {
          face_count: 1,
          next_frame_challenge: `ch-${n + 1}`,
          next_frame_challenge_expires_at: new Date(Date.now() + 30000).toISOString(),
        },
      };
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const blob = new Blob([new Uint8Array([1, 2, 3])], {type: 'image/jpeg'});
  await analyzeFrame(request, '/sessions/1', blob);
  assert.deepEqual(calls.map(c => c.url), ['/sessions/1/frame-challenge', '/sessions/1/analyze-frame']);
  assert.equal(calls[1].headers['X-Frame-Challenge'], 'ch-1');

  await analyzeFrame(request, '/sessions/1', blob);
  assert.deepEqual(calls.map(c => c.url), [
    '/sessions/1/frame-challenge',
    '/sessions/1/analyze-frame',
    '/sessions/1/analyze-frame',
  ]);
  assert.equal(calls[2].headers['X-Frame-Challenge'], 'ch-2');
});

test('falls back once to /frame-challenge when a cached challenge gets 409', async () => {
  clearFrameChallenge();
  const calls = [];
  let failOnce = true;
  const request = async (url, options = {}) => {
    calls.push({url, challenge: options.headers?.['X-Frame-Challenge']});
    if (url.endsWith('/frame-challenge')) {
      const idx = calls.filter(c => c.url.endsWith('/frame-challenge')).length;
      return {data: {challenge: `fresh-${idx}`}};
    }
    if (url.endsWith('/analyze-frame')) {
      if (options.headers?.['X-Frame-Challenge'] === 'stale-pipelined' && failOnce) {
        failOnce = false;
        const err = new Error('Challenge expired');
        err.status = 409;
        throw err;
      }
      return {
        data: {
          next_frame_challenge: 'stale-pipelined',
          next_frame_challenge_expires_at: new Date(Date.now() + 30000).toISOString(),
        },
      };
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const blob = new Blob([new Uint8Array([1, 2, 3])], {type: 'image/jpeg'});
  await analyzeFrame(request, '/sessions/2', blob);
  const res = await analyzeFrame(request, '/sessions/2', blob);
  assert.equal(res.data.next_frame_challenge, 'stale-pipelined');
  assert.deepEqual(calls.map(c => c.url), [
    '/sessions/2/frame-challenge',
    '/sessions/2/analyze-frame',
    '/sessions/2/analyze-frame',
    '/sessions/2/frame-challenge',
    '/sessions/2/analyze-frame',
  ]);
  assert.equal(calls[2].challenge, 'stale-pipelined');
  assert.equal(calls[4].challenge, 'fresh-2');
});

test('ignores an already-expired pipelined challenge and fetches a fresh one', async () => {
  clearFrameChallenge();
  const calls = [];
  const request = async (url, options = {}) => {
    calls.push({url, challenge: options.headers?.['X-Frame-Challenge']});
    if (url.endsWith('/frame-challenge')) {
      const idx = calls.filter(c => c.url.endsWith('/frame-challenge')).length;
      return {data: {challenge: `fresh-${idx}`}};
    }
    return {
      data: {
        next_frame_challenge: 'already-expired',
        next_frame_challenge_expires_at: new Date(Date.now() - 5000).toISOString(),
      },
    };
  };

  const blob = new Blob([new Uint8Array([1, 2, 3])], {type: 'image/jpeg'});
  await analyzeFrame(request, '/sessions/3', blob);
  await analyzeFrame(request, '/sessions/3', blob);
  assert.deepEqual(calls.map(c => c.url), [
    '/sessions/3/frame-challenge',
    '/sessions/3/analyze-frame',
    '/sessions/3/frame-challenge',
    '/sessions/3/analyze-frame',
  ]);
  assert.equal(calls[3].challenge, 'fresh-2');
});
