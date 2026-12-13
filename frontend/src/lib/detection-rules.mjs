// These controls edit supported scoring settings, never reserved neutral fields.
const pointGroups = [
  ['Detection rules', [
    ['phone_detected_points', 'Phone detection', 10],
    ['glasses_detected_points', 'Glasses detection', 5],
    ['book_detected_points', 'Book detection', 8],
    ['multiple_faces_points', 'Additional people', 5],
    ['no_face_points', 'Face missing', 5],
    ['camera_obstructed_points', 'Camera obstructed', 10],
    ['identity_mismatch_points', 'Identity mismatch', 15],
  ]],
  ['Browser event scoring', [
    ['tab_switch_points', 'Tab switching', 5],
    ['window_minimized_points', 'Window minimized', 5],
    ['fullscreen_exit_points', 'Fullscreen exit', 5],
    ['focus_lost_points', 'Window focus lost', 3],
    ['clipboard_attempt_points', 'Copy / paste attempts', 5],
    ['multiple_monitors_points', 'Reported additional monitor', 10],
    ['split_screen_points', 'Reported split screen', 5],
    ['devtools_attempt_points', 'Reported developer tools', 10],
    ['background_audio_points', 'Reported background audio', 5],
  ]],
];
const boolFields = [
  ['glasses_monitoring_enabled', 'Enable glasses detection', true],
  ['allow_glasses', 'Allow glasses', true],
  ['allow_books', 'Allow books', false],
  ['shared_exam_room', 'Allow other people in the room', false],
  ['allow_scratch_paper', 'Allow scratch paper', true],
  ['movement_reminder_enabled', 'Movement reminders (zero points)', false],
];
const reminderFields = [
  ['movement_reminder_observations', 'Alternating observations', 4, 10, 4],
  ['movement_reminder_window_seconds', 'Time window (seconds)', 20, 120, 20],
  ['movement_reminder_cooldown_seconds', 'Reminder cooldown (seconds)', 15, 600, 60],
  ['spoken_warning_after_violations', 'Violations before spoken warning', 1, 50, 1],
];
const reviewFields = [
  ['max_score_threshold', 'Review score threshold', 1, 100000, 100],
  ['max_tab_switches', 'Tab switches before review', 1, 100000, 3],
];
const id = name => 'exam-detection-' + name;
const numberField = ([name, label, min, max, value]) => `<label>${label}<input id="${id(name)}" type="number" min="${min}" max="${max}" step="1" value="${value}" required></label>`;

export function createDetectionEditor(root) {
  root.innerHTML = pointGroups.map(([title, fields], group) => `<details class="policy-details"${group === 0 ? ' open' : ''}><summary>${title}</summary>
    <p class="field-help">${group === 0 ? 'Apply points after human review. Turning scoring off keeps evidence available.' : 'Client-reported events need review. Controlled voice and focus warnings use the monitoring rules above.'}</p>
    <div class="policy-columns" aria-hidden="true"><span>Apply points</span><span>Points / incident</span></div>
    ${fields.map(([name, label, value]) => `<div class="policy-rule"><label class="policy-toggle"><input id="${id(name)}-enabled" type="checkbox">${label}</label><label class="policy-points"><span class="policy-sr-only">${label} points</span><input id="${id(name)}" type="number" min="0" max="1000" step="1" value="${value}" required></label></div>`).join('')}</details>`).join('') +
    `<details class="policy-details"><summary>Room, glasses and reminders</summary><div class="detection-permissions">${boolFields.map(([name, label]) => `<label class="policy-toggle"><input id="${id(name)}" type="checkbox">${label}</label>`).join('')}</div>
    <p class="field-help">Permitted glasses, books and room occupants do not add detection points. Glasses detection does not distinguish smart glasses.</p><div class="parameter-grid">${reminderFields.map(numberField).join('')}</div>
    <p class="field-help">Movement reminders and camera interruptions always have zero points. Scratch paper has no writing time limit.</p></details>
    <details class="policy-details"><summary>Review alerts</summary><p class="field-help">Flags a session for human review. Automatic submission uses the point limit above.</p><div class="parameter-grid">${reviewFields.map(numberField).join('')}</div></details>`;
  const field = name => root.querySelector('#' + id(name));
  for (const [, fields] of pointGroups) {
    for (const [name] of fields) {
      const toggle = field(name + '-enabled');
      toggle.addEventListener('change', () => { field(name).disabled = !toggle.checked; });
    }
  }
  return {
    write(config) {
      for (const [, fields] of pointGroups) for (const [name, , fallback] of fields) {
        const value = config[name] ?? fallback;
        field(name).value = String(value || fallback);
        field(name + '-enabled').checked = value > 0;
        field(name).disabled = value <= 0;
      }
      for (const [name, , fallback] of boolFields) field(name).checked = Boolean(config[name] ?? fallback);
      for (const [name, , , , fallback] of [...reminderFields, ...reviewFields]) field(name).value = String(config[name] ?? fallback);
    },
    read() {
      const config = {};
      for (const [, fields] of pointGroups) for (const [name] of fields) {
        config[name] = field(name + '-enabled').checked ? Number(field(name).value) : 0;
      }
      for (const [name] of boolFields) config[name] = field(name).checked;
      for (const [name] of [...reminderFields, ...reviewFields]) config[name] = Number(field(name).value);
      return config;
    },
  };
}
