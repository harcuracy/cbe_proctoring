import test from 'node:test';
import assert from 'node:assert/strict';
import {createDetectionEditor} from '../src/lib/detection-rules.mjs';

// Minimal input surface for testing the editor's API payload, without a browser.
function editor() {
  const fields = new Map();
  const root = {
    set innerHTML(html) {
      for (const match of html.matchAll(/<input\b([^>]+)>/g)) {
        const attributes = Object.fromEntries([...match[1].matchAll(/([\w-]+)="([^"]*)"/g)].map(m => [m[1], m[2]]));
        fields.set('#' + attributes.id, {...attributes, checked: false, disabled: false,
          addEventListener(_, listener) { this.change = listener; }});
      }
    },
    querySelector(selector) { assert.ok(fields.has(selector), selector); return fields.get(selector); },
  };
  const result = createDetectionEditor(root);
  return {...result, field: name => fields.get('#exam-detection-' + name)};
}

test('saved zero points and false permissions survive an editor load and save', () => {
  const rules = editor();
  rules.write({phone_detected_points: 0, glasses_detected_points: 17, allow_glasses: false,
    allow_books: false, shared_exam_room: false, movement_reminder_enabled: false,
    movement_reminder_window_seconds: 55, max_score_threshold: 120});
  const payload = rules.read();
  assert.equal(payload.phone_detected_points, 0);
  assert.equal(payload.glasses_detected_points, 17);
  assert.equal(payload.allow_glasses, false);
  assert.equal(payload.allow_books, false);
  assert.equal(payload.shared_exam_room, false);
  assert.equal(payload.movement_reminder_enabled, false);
  assert.equal(payload.movement_reminder_window_seconds, 55);
  assert.equal(payload.max_score_threshold, 120);
  assert.equal(rules.field('phone_detected_points').disabled, true);
  for (const name of ['head_pose_points', 'heartbeat_gap_points', 'scratch_paper_grace_seconds']) {
    assert.equal(Object.hasOwn(payload, name), false);
  }
});

test('turning scoring off submits zero and turning it back on preserves the chosen value', () => {
  const rules = editor();
  rules.write({phone_detected_points: 37});
  const toggle = rules.field('phone_detected_points-enabled');
  toggle.checked = false; toggle.change();
  assert.equal(rules.read().phone_detected_points, 0);
  assert.equal(rules.field('phone_detected_points').disabled, true);
  toggle.checked = true; toggle.change();
  assert.equal(rules.read().phone_detected_points, 37);
  assert.equal(rules.field('phone_detected_points').disabled, false);
  rules.write({}); // Signing out clears the previous organization's choices.
  assert.equal(rules.read().phone_detected_points, 10);
  assert.equal(rules.read().shared_exam_room, false);
});
