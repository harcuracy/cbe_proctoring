import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createWarningSpeaker} from '../src/lib/api-client.mjs';

test('speaks the supplied name, bounds repeats, and supports mute cancellation', () => {
  let clock = 0;
  let cancelled = 0;
  const spoken = [];
  const speaker = createWarningSpeaker({
    synthesis: {cancel() { cancelled++; }, speak(utterance) { spoken.push(utterance); }},
    Utterance: class { constructor(text) { this.text = text; } },
    now: () => clock,
  });
  const message = {session_id: 1, spoken_warning: 'Ada, please keep your attention on your exam.'};
  assert.equal(speaker.speak(message), true);
  assert.equal(spoken[0].text, message.spoken_warning);
  assert.equal(speaker.speak(message), false);
  clock = 59999;
  assert.equal(speaker.speak(message), false);
  clock = 60000;
  assert.equal(speaker.speak(message), true);
  speaker.cancel();
  assert.equal(cancelled, 3);
  assert.equal(speaker.speak({session_id: 1, spoken_warning: null}), false);
});

test('speech-unavailable browsers safely retain text-only behaviour', () => {
  const speaker = createWarningSpeaker({synthesis: null, Utterance: null});
  assert.equal(speaker.supported, false);
  assert.equal(speaker.speak({session_id: 1, spoken_warning: 'Ada, reminder'}), false);
  assert.doesNotThrow(() => speaker.cancel());
});

test('playback respects the administrator cooldown supplied by the API', () => {
  let clock = 0;
  let count = 0;
  const speaker = createWarningSpeaker({
    synthesis: {cancel() {}, speak() { count++; }},
    Utterance: class { constructor(text) { this.text = text; } }, now: () => clock,
  });
  const message = {session_id: 1, spoken_warning: 'Ada, reminder', spoken_warning_cooldown_seconds: 15};
  assert.equal(speaker.speak(message), true);
  clock = 14999;
  assert.equal(speaker.speak(message), false);
  clock = 15000;
  assert.equal(speaker.speak(message), true);
  assert.equal(count, 2);
});
