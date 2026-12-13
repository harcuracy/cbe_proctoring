import {analyzeFrame, createWarningSpeaker} from './lib/api-client.mjs';
import {blockedShortcut, computerSupported, liveTrack} from './lib/exam-guards.mjs';
import {DeskCamera} from './lib/second-camera.mjs';

const $ = id => document.getElementById(id);
const warningSpeaker = createWarningSpeaker();
const storageKey = 'floor9-exam-access-v1';
let attempt, token, clientId, media, detector, lockRelease;
let phoneCamera;
let tail = Promise.resolve(), saveTimer, heartbeatTimer, frameTimer, clockTimer;
let remainingAtSync = 0, syncAt = 0, localAnswers = {}, dirty = false, speechActive = false;
let lastVoiceAt = -Infinity, lastVadFrame = 0, lastCameraAt = 0, equipmentReady = false, joined = false, away = false, stopped = false, deadlineSyncing = false;

function notice(text = '', error = false) {
  $('exam-notice').textContent = text; $('exam-notice').hidden = !text;
  $('exam-notice').className = error ? 'notice error' : 'notice';
}
function active() { return attempt?.status === 'active' && !stopped; }
function remaining() { return Math.max(0, remainingAtSync - (performance.now() - syncAt)); }
function queue(work) { const next = tail.catch(() => {}).then(work); tail = next; return next; }

async function request(path, {method = 'GET', body, headers = {}} = {}) {
  const auth = {'X-Session-Token': token, ...headers};
  if (body && !(body instanceof FormData)) { auth['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
  const response = await fetch(path, {method, body, headers: auth, cache: 'no-store', signal: AbortSignal.timeout(12000)});
  const data = await response.json();
  if (!response.ok) { const error = new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${response.status})`); error.status = response.status; throw error; }
  return {data};
}
function path(suffix = '') { return `/exam-attempts/${attempt.attempt_id}${suffix}`; }
function requirements() {
  return {client_id: clientId, desktop: computerSupported(), camera: liveTrack(media, 'video'),
    microphone: liveTrack(media, 'audio'), fullscreen: Boolean(document.fullscreenElement),
    visible: document.visibilityState === 'visible' && document.hasFocus(),
    voice_monitor_ready: !attempt.policy.voice_monitoring || Boolean(detector?.listening && !detector.errored && performance.now() - lastVadFrame < 5000)};
}
function canAnswer() {
  const state = requirements();
  return active() && remaining() > 0 && joined && equipmentReady && (!attempt.policy.second_camera_required || phoneCamera?.ready) && performance.now() - lastCameraAt <= 20000 &&
    Object.entries(state).every(([name, value]) => name === 'client_id' || value);
}
function updateStartButton() {
  $('start-exam').disabled = !equipmentReady || !$('rules-agreed').checked || (attempt?.policy.second_camera_required && !phoneCamera?.ready);
  lockAnswers();
}
function lockAnswers() {
  const locked = !canAnswer();
  $('candidate-answer-form').querySelectorAll('input,textarea,button').forEach(control => { control.disabled = locked; });
}
function apply(data, replace = false) {
  const previousWarnings = attempt ? warningCount(attempt) : 0;
  const previousPoints = attempt?.violation_score ?? 0;
  attempt = data;
  remainingAtSync = data.deadline ? Math.max(0, Date.parse(data.deadline) - Date.parse(data.server_time)) : 0;
  syncAt = performance.now();
  $('voice-warning-count').textContent = data.policy.voice_monitoring ? `Speech warnings: ${data.voice_warnings}${data.policy.end_on_voice_limit ? ' / ' + data.policy.voice_warning_limit : ''}` : 'Speech warnings: disabled';
  $('focus-warning-count').textContent = data.policy.focus_monitoring ? `Leaving exam view: ${data.focus_warnings}${data.policy.end_on_focus_limit ? ' / ' + data.policy.focus_warning_limit : ''}` : 'Focus warnings: disabled';
  $('camera-warning-count').textContent = `Head turns: ${data.policy.head_turn_monitoring ? data.head_turn_warnings ?? 0 : 'disabled'} · Gaze away: ${data.policy.gaze_away_monitoring ? data.gaze_away_warnings ?? 0 : 'disabled'}`;
  $('policy-point-count').textContent = `Policy points: ${data.violation_score ?? 0}${data.policy.score_limit_enabled ? ' / ' + data.policy.violation_score_limit : ' (no point limit)'}`;
  if (joined && (warningCount(data) > previousWarnings || data.violation_score !== previousPoints) && (data.spoken_warning || data.latest_policy_warning)) {
    const text = data.spoken_warning || data.latest_policy_warning;
    notice(data.latest_policy_warning || data.spoken_warning, true);
    warningSpeaker.speak({session_id: data.session_id, spoken_warning: text, spoken_warning_cooldown_seconds: 15});
  }
  if (replace) { localAnswers = {...data.answers}; dirty = false; }
  if (!['active', 'ready'].includes(data.status)) finishScreen();
  lockAnswers();
}
function warningCount(data) {
  return (data.voice_warnings || 0) + (data.focus_warnings || 0) + (data.head_turn_warnings || 0) + (data.gaze_away_warnings || 0);
}

function renderQuestions() {
  $('candidate-title').textContent = attempt.title;
  $('candidate-questions').replaceChildren();
  for (const [index, question] of attempt.exam.questions.entries()) {
    const group = document.createElement('fieldset'); group.className = 'candidate-question';
    const legend = document.createElement('legend'); legend.textContent = `${index + 1}. ${question.question}`; group.appendChild(legend);
    if (question.question_type === 'objective') {
      question.options.forEach((option, optionIndex) => {
        const label = document.createElement('label'); label.className = 'candidate-option';
        const radio = document.createElement('input'); radio.type = 'radio'; radio.name = question.question_id; radio.value = String(optionIndex); radio.checked = localAnswers[question.question_id] === optionIndex;
        radio.addEventListener('change', () => edit(question.question_id, optionIndex));
        const text = document.createElement('span'); text.textContent = option; label.append(radio, text); group.appendChild(label);
      });
    } else {
      if (question.question_type === 'coding_lab') {
        const code = document.createElement('pre'); code.textContent = `Language: ${question.language}\n${question.starter_code}`; group.appendChild(code);
        for (const sample of question.sample_tests) { const text = document.createElement('pre'); text.textContent = `Sample input:\n${sample.input}\nExpected output:\n${sample.expected_output}`; group.appendChild(text); }
      }
      const label = document.createElement('label'); label.textContent = question.question_type === 'coding_lab' ? 'Your code' : 'Your answer';
      const field = document.createElement(question.question_type === 'fill_in_gap' ? 'input' : 'textarea');
      field.value = localAnswers[question.question_id] ?? ''; field.maxLength = 12000;
      if (field.tagName === 'TEXTAREA') field.rows = question.question_type === 'coding_lab' ? 12 : 6;
      field.addEventListener('input', () => edit(question.question_id, field.value)); label.appendChild(field); group.appendChild(label);
    }
    $('candidate-questions').appendChild(group);
  }
  progress(); lockAnswers();
}
function progress() { $('answer-progress').textContent = `${Object.values(localAnswers).filter(value => value !== '').length} of ${attempt.question_count} answered`; }
function edit(id, answer) {
  if (!canAnswer()) { lockAnswers(); return; }
  localAnswers[id] = answer; dirty = true; progress();
  $('answer-save-status').textContent = 'Saving answers…';
  clearTimeout(saveTimer); saveTimer = setTimeout(() => { void save().catch(error => notice(error.message, true)); }, 500);
}
async function save(submit = false) {
  return queue(async () => {
    if (!active() || !canAnswer() || (!dirty && !submit)) return;
    const snapshot = {...localAnswers};
    const {data} = await request(path(submit ? '/submit' : '/answers'), {method: submit ? 'POST' : 'PUT', body: {
      client_id: clientId, answer_revision: attempt.answer_revision, answers: snapshot}});
    dirty = JSON.stringify(snapshot) !== JSON.stringify(localAnswers);
    apply(data);
    $('answer-save-status').textContent = dirty ? 'Saving latest changes…' : 'All answers saved.';
  });
}
async function signal(kind) {
  if (!active()) return;
  if (dirty && canAnswer()) await save();
  const eventId = crypto.randomUUID();
  return queue(async () => {
    if (!active()) return;
    const send = () => request(path('/signals'), {method: 'POST', body: {client_id: clientId, event_id: eventId, kind}});
    let result;
    try { result = await send(); } catch (error) {
      if (error.status === 401) throw error;
      // The same event ID makes a lost response safe to retry without a second warning.
      result = await send();
    }
    apply(result.data);
  });
}
function voiceWarning() {
  if (!active() || performance.now() - lastVoiceAt < 5200) return;
  lastVoiceAt = performance.now();
  void signal('voice_activity').catch(error => { equipmentReady = false; interrupt(error.message); });
}

async function exclusiveWindow() {
  if (lockRelease) return;
  if (!navigator.locks) throw new Error('Use a current Chrome or Edge browser with single-window protection support.');
  await new Promise((resolve, reject) => {
    navigator.locks.request(`floor9-attempt-${attempt.attempt_id}`, {ifAvailable: true}, lock => {
      if (!lock) { reject(new Error('This examination is open in another tab. Return to that window.')); return; }
      return new Promise(release => { lockRelease = release; resolve(); });
    }).catch(reject);
  });
}
async function equipment() {
  equipmentReady = false;
  if (!isSecureContext || !computerSupported()) throw new Error('Use a laptop or desktop over HTTPS (or localhost during setup). Phones and tablets cannot start this exam.');
  if (!navigator.mediaDevices?.getUserMedia || !document.fullscreenEnabled) throw new Error('Camera, microphone and fullscreen support are required. Use a current desktop browser.');
  await exclusiveWindow();
  await stopMedia();
  media = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 640}, height: {ideal: 480}}, audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
  $('candidate-camera').srcObject = media;
  if (!joined) $('preflight-camera').appendChild($('candidate-camera'));
  await $('candidate-camera').play();
  media.getTracks().forEach(track => {
    track.addEventListener('ended', () => { equipmentReady = false; interrupt('Camera or microphone disconnected. Restore monitoring promptly.'); });
    track.addEventListener('mute', () => { if (active()) interrupt('Camera or microphone is unavailable.'); });
  });
  if (attempt.policy.voice_monitoring) {
    const {MicVAD} = await import('@ricky0123/vad-web');
    const assets = new URL('./monitor-assets/', location.href).href;
    detector = await MicVAD.new({model: 'v5', baseAssetPath: assets, onnxWASMBasePath: assets, startOnLoad: false,
      minSpeechMs: 400, redemptionMs: 800, positiveSpeechThreshold: 0.55, negativeSpeechThreshold: 0.35,
      getStream: async () => new MediaStream(media.getAudioTracks()), pauseStream: async () => {},
      resumeStream: async () => new MediaStream(media.getAudioTracks()),
      ortConfig: ort => { ort.env.wasm.numThreads = 1; ort.env.wasm.proxy = false; ort.env.logLevel = 'error'; },
      onFrameProcessed: () => { lastVadFrame = performance.now(); },
      onSpeechRealStart: () => { speechActive = true; voiceWarning(); },
      onSpeechEnd: () => { speechActive = false; }, onVADMisfire: () => { speechActive = false; }});
    await detector.start();
  }
  await queue(cameraFrame);
  equipmentReady = true;
}

async function cameraFrame() {
  const video = $('candidate-camera');
  if (!liveTrack(media, 'video') || video.readyState < 2) throw new Error('Waiting for a live camera picture.');
  const canvas = document.createElement('canvas'); canvas.width = 480; canvas.height = 360;
  canvas.getContext('2d').drawImage(video, 0, 0, 480, 360);
  const frame = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.72));
  const {data} = await analyzeFrame(request, `/sessions/${attempt.session_id}`, frame);
  if (data.face_count !== 1 && !joined) throw new Error('The camera must show exactly one face before the exam starts.');
  lastCameraAt = performance.now();
  $('camera-check-status').textContent = `Camera checked at ${new Date().toLocaleTimeString()}.`;
  const reminder = data.observations?.find(item => item.event_type === 'observation_movement_reminder');
  if (joined && data.spoken_warning) {
    notice(data.spoken_warning, true);
    warningSpeaker.speak(data);
  } else if (joined && reminder) {
    notice(reminder.description);
  }
  if (joined && (data.exam_attempt_status !== attempt.status || data.head_turn_warning_count !== attempt.head_turn_warnings
      || data.gaze_away_warning_count !== attempt.gaze_away_warnings)) {
    const {data: current} = await request(path()); apply(current);
  }
}
async function fullscreen() {
  if (!document.fullscreenElement) await document.documentElement.requestFullscreen();
  // Best effort only. Escape/system security shortcuts remain available to the browser/OS.
  try { await navigator.keyboard?.lock(['ControlLeft', 'ControlRight', 'AltLeft', 'AltRight', 'MetaLeft', 'MetaRight', 'Tab', 'KeyT', 'KeyN', 'KeyW', 'F11']); } catch { /* Focus/fullscreen monitoring still applies. */ }
}
function interrupt(message) {
  if (!active() || !joined) return;
  if (attempt.policy.second_camera_required && !phoneCamera?.ready) {
    $('interruption-phone-camera').appendChild($('phone-camera-section'));
    message = 'Restore the phone camera and confirm its desk view. The exam timer continues.';
  }
  lockAnswers();
  $('interruption-detail').textContent = message || 'Answers are locked while camera, microphone, focus or fullscreen requirements are not met. The timer continues.';
  if (!$('exam-interruption').open) $('exam-interruption').showModal();
}
function attention() {
  if (!active() || !joined) return;
  const missing = !document.fullscreenElement || document.visibilityState !== 'visible' || !document.hasFocus();
  if (missing && !away) {
    away = true; interrupt('You left the examination view. Return to fullscreen to continue.');
    void signal('attention_lost').catch(error => notice(error.message, true));
  }
  lockAnswers();
}
async function heartbeat() {
  if (!active() || !joined) return;
  try {
    await queue(async () => { const {data} = await request(path('/heartbeat'), {method: 'POST', body: requirements()}); apply(data); });
    if (!canAnswer()) interrupt();
    if (dirty && canAnswer()) void save().catch(error => notice(error.message, true));
  } catch (error) { equipmentReady = false; interrupt('Connection lost. Answers are locked until monitoring is restored.'); notice(error.message, true); }
  if (active()) heartbeatTimer = setTimeout(heartbeat, 4000);
}
async function frames() {
  if (!active() || !joined || !liveTrack(media, 'video')) return;
  try {
    if (dirty && canAnswer()) await save();
    await queue(cameraFrame);
  } catch (error) { interrupt(`Camera check failed: ${error.message}`); }
  if (active()) frameTimer = setTimeout(frames, 700);
}
function runtime() {
  joined = true;
  if (phoneCamera) $('runtime-phone-camera').appendChild($('phone-camera-section'));
  document.querySelector('.candidate-monitor h2').after($('candidate-camera'));
  $('exam-preflight').hidden = true; $('candidate-runtime').hidden = false;
  renderQuestions();
  clearTimeout(heartbeatTimer); clearTimeout(frameTimer); clearInterval(clockTimer);
  void heartbeat(); void frames();
  clockTimer = setInterval(() => {
    if (!active()) return;
    const seconds = Math.ceil(remaining() / 1000);
    $('exam-clock').textContent = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
    if (!seconds && !deadlineSyncing) {
      lockAnswers(); deadlineSyncing = true;
      void queue(async () => { const {data} = await request(path()); apply(data); })
        .catch(error => notice(error.message, true)).finally(() => { deadlineSyncing = false; });
    }
    if (speechActive) voiceWarning();
    if (!canAnswer() || performance.now() - lastCameraAt > 20000) interrupt();
  }, 1000);
}
async function stopMedia() {
  speechActive = false;
  const old = detector; detector = null;
  try { if (old) await old.destroy(); }
  finally {
    media?.getTracks().forEach(track => track.stop()); media = null;
    $('candidate-camera').srcObject = null;
  }
}
function stop() {
  warningSpeaker.cancel();
  stopped = true; equipmentReady = false; joined = false;
  if (phoneCamera) {
    phoneCamera.stop();
    void fetch(path('/second-camera/revoke'), {method: 'POST', headers: {'X-Session-Token': token}, keepalive: true}).catch(() => {});
  }
  clearTimeout(heartbeatTimer); clearTimeout(frameTimer); clearInterval(clockTimer); clearTimeout(saveTimer);
  void stopMedia().catch(() => {}); navigator.keyboard?.unlock(); lockRelease?.(); lockRelease = null;
  if (document.fullscreenElement) void document.exitFullscreen().catch(() => {});
}
function finishScreen() {
  notice();
  stop(); lockAnswers();
  $('exam-preflight').hidden = true; $('candidate-runtime').hidden = true; $('attempt-ended').hidden = false;
  $('exam-interruption').close();
  $('ended-title').textContent = attempt.status === 'submitted' ? 'Examination submitted' : attempt.status === 'timed_out' ? 'Time is up' : 'Examination closed for review';
  const reasons = {violation_score_limit: `The administrator’s policy-point limit was reached (${attempt.violation_score} / ${attempt.policy.violation_score_limit}). Your saved answers are locked for review.`, voice_warning_limit: 'The administrator’s voice-warning limit was reached.', focus_warning_limit: 'The administrator’s focus-warning limit was reached.',
    monitoring_disconnected: 'Monitoring disconnected for more than 30 seconds.', monitoring_requirements_lost: 'Required monitoring was unavailable for more than 15 seconds.',
    setup_expired: 'The 15-minute setup window expired.', deadline_reached: 'The examination deadline was reached.', candidate_submitted: 'Your saved answers have been submitted.'};
  $('ended-detail').textContent = reasons[attempt.ended_reason] || 'The linked proctoring session ended. Contact your institution.';
  $('exam-clock').textContent = 'Closed'; sessionStorage.removeItem(storageKey);
}
async function connect(access) {
  if (!computerSupported()) throw new Error('Phones and tablets are not supported. Use a laptop or desktop with camera and microphone.');
  token = access.token; clientId = access.clientId || crypto.randomUUID(); stopped = false;
  const {data} = await request(`/exam-attempts/${access.id}`);
  apply(data, true);
  $('exam-access').hidden = true;
  if (!['ready', 'active'].includes(data.status)) return;
  sessionStorage.setItem(storageKey, JSON.stringify({id: data.attempt_id, token, clientId}));
  $('exam-preflight').hidden = false;
  if (data.policy.second_camera_required) {
    $('phone-camera-section').hidden = false;
    phoneCamera = new DeskCamera({request, path, clientId, canvas: $('phone-camera-qr'), video: $('desk-camera-video'),
      image: $('desk-camera-image'), status: $('desk-camera-status'), confirmButton: $('confirm-phone-camera'),
      fetchImage: async () => {
        const response = await fetch(path('/second-camera/frame'), {headers: {'X-Session-Token': token}, cache: 'no-store', signal: AbortSignal.timeout(8000)});
        if (!response.ok) throw new Error('Waiting for a phone-camera image.');
        return response.blob();
      }, onChange: () => { updateStartButton(); if (joined && active() && !phoneCamera?.ready) interrupt(); }});
    await phoneCamera.start();
    if (!phoneCamera.current?.pair_id) await phoneCamera.pair();
  }
  $('preflight-title').textContent = data.title;
  $('exam-details').textContent = `${data.question_count} questions · ${data.duration_minutes} minutes · Learner ${data.candidate_id}${data.status === 'active' ? ' · Timer already running; restore monitoring now.' : ''}`;
  $('voice-rules').textContent = data.policy.voice_monitoring
    ? `Keep the room quiet. ${data.policy.end_on_voice_limit ? `The attempt closes at ${data.policy.voice_warning_limit} voice warnings.` : 'Voice warnings are recorded for review.'} Continuous speech can produce another warning every 5.2 seconds.`
    : 'Microphone access is required; voice warnings are disabled for this attempt.';
  const cameraRules = [];
  if (data.policy.head_turn_monitoring) cameraRules.push(`sideways head turns (+${data.policy.head_turn_warning_points} points)`);
  if (data.policy.gaze_away_monitoring) cameraRules.push(`estimated gaze away (+${data.policy.gaze_away_warning_points} points)`);
  $('camera-policy-rules').textContent = cameraRules.length
    ? `Camera warnings: ${cameraRules.join(' and ')} sustained for ${data.policy.visual_sustain_seconds} seconds, with a ${data.policy.visual_cooldown_seconds}-second cooldown. These estimates do not measure concentration.`
    : 'Head-turn and gaze-away warnings are disabled for this attempt.';
  $('policy-point-rules').textContent = `${data.policy.voice_monitoring ? 'Speech: +' + data.policy.voice_warning_points + ' points. ' : ''}${data.policy.focus_monitoring ? 'Leaving exam view: +' + data.policy.focus_warning_points + ' points. ' : ''}${data.policy.score_limit_enabled ? `At ${data.policy.violation_score_limit} total points, the attempt will ${data.policy.score_limit_action === 'submit' ? 'submit saved answers' : 'stop'} for review.` : 'There is no total policy-point limit.'} Policy points are separate from your exam marks.`;
  const detection = data.policy.detection_rules;
  if (detection) {
    const permissions = [['allow_glasses', 'Glasses'], ['allow_books', 'Books'],
      ['allow_scratch_paper', 'Scratch paper'], ['shared_exam_room', 'Other people in the room']]
      .filter(([key]) => detection[key] !== null && detection[key] !== undefined)
      .map(([key, label]) => `${label}: ${detection[key] ? 'permitted' : 'not permitted'}.`);
    $('policy-point-rules').textContent += ' ' + permissions.join(' ') + ' Human-reviewed detection points also count toward the total.';
  }
  $('attempt-token').value = '';
}
$('access-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = event.target.querySelector('button'); button.disabled = true;
  try { await connect({id: $('attempt-id').value.trim(), token: $('attempt-token').value.trim()}); notice(); }
  catch (error) { notice(error.message, true); }
  finally { button.disabled = false; }
});
$('check-equipment').addEventListener('click', async () => {
  $('check-equipment').disabled = true; $('equipment-status').textContent = 'Checking camera, microphone and local voice detector…';
  try { await equipment(); $('equipment-status').textContent = 'Camera and microphone ready. Voice monitoring runs on this device.'; updateStartButton(); }
  catch (error) { $('equipment-status').textContent = `Equipment check failed: ${error.message}`; await stopMedia(); lockRelease?.(); lockRelease = null; }
  finally { $('check-equipment').disabled = false; }
});
$('rules-agreed').addEventListener('change', updateStartButton);
$('refresh-phone-code').addEventListener('click', async () => {
  if (!phoneCamera) return;
  if (phoneCamera.ready && !confirm('Replace the connected phone camera? You will need to scan and confirm the new code.')) return;
  $('refresh-phone-code').disabled = true;
  try { await phoneCamera.pair(); } catch (error) { notice(error.message, true); }
  finally { $('refresh-phone-code').disabled = false; }
});
$('confirm-phone-camera').addEventListener('click', async () => {
  try { await phoneCamera?.confirm(); } catch (error) { notice(error.message, true); }
});
$('start-exam').addEventListener('click', async () => {
  $('start-exam').disabled = true;
  try {
    await fullscreen();
    await queue(cameraFrame);
    const {data} = await queue(() => request(path('/start'), {method: 'POST', body: requirements()}));
    apply(data); if (active()) { runtime(); notice(); }
  } catch (error) { notice(error.message, true); updateStartButton(); }
});
$('restore-exam').addEventListener('click', async () => {
  $('restore-exam').disabled = true;
  try {
    await fullscreen();
    if (!equipmentReady || !liveTrack(media, 'video') || !liveTrack(media, 'audio') || detector?.errored) await equipment();
    await queue(cameraFrame);
    away = false;
    await signal('attention_restored');
    const {data} = await queue(() => request(path('/heartbeat'), {method: 'POST', body: requirements()})); apply(data);
    if (active() && canAnswer()) { $('exam-interruption').close(); if (phoneCamera) $('runtime-phone-camera').appendChild($('phone-camera-section')); lockAnswers(); notice(); }
  } catch (error) { $('interruption-detail').textContent = error.message; }
  finally { $('restore-exam').disabled = false; }
});
$('exam-interruption').addEventListener('cancel', event => event.preventDefault());
$('candidate-answer-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!canAnswer() || !confirm('Submit your examination now? You cannot change answers afterwards.')) return;
  try { await save(true); } catch (error) { notice(`Submission not confirmed: ${error.message}`, true); }
});
$('leave-exam').addEventListener('click', () => {
  if (!confirm('Disconnect monitoring? This does not submit answers. The attempt closes after 30 seconds without monitoring.')) return;
  stop(); sessionStorage.removeItem(storageKey); location.reload();
});
for (const event of ['visibilitychange', 'fullscreenchange']) document.addEventListener(event, attention);
window.addEventListener('blur', attention);
document.addEventListener('keydown', event => { if (active() && joined && blockedShortcut(event)) { event.preventDefault(); notice('This shortcut is restricted during your examination.'); } });
for (const name of ['copy', 'cut', 'paste', 'contextmenu']) document.addEventListener(name, event => { if (active() && joined) event.preventDefault(); });
window.addEventListener('beforeunload', event => { if (active()) { event.preventDefault(); event.returnValue = ''; } });
window.addEventListener('pagehide', stop);
try {
  const saved = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
  if (saved) void connect(saved).catch(error => { notice(`Could not restore attempt: ${error.message}`, true); sessionStorage.removeItem(storageKey); });
} catch { sessionStorage.removeItem(storageKey); }
