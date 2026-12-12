import {analyzeFrame, authHeaders, createWarningSpeaker, decryptExamDraft, encryptExamDraft, mergeSession, sessionPath} from './lib/api-client.mjs';
import {waitForGenerationJob} from './lib/generation-jobs.mjs';
import {createDetectionEditor} from './lib/detection-rules.mjs';
import {createKeyManager} from './lib/api-key-manager.mjs';

const $ = (id) => document.getElementById(id);
const warningSpeaker = createWarningSpeaker();

const state = {
  session: null,
  events: [],
  authenticated: false,
  studiedCourses: [],
  studiedCandidate: null,
  savedExamsOffset: 0,
  cameraStream: null,
  videoFile: null,
  videoUrl: null,
  uploadedFile: null,
  uploadUrl: null,
  evidenceUrl: null,
  loopActive: false,
  loopTimer: null,
  inFlight: false,
  socket: null,
  pingTimer: null,
  generatedExam: null,
  examAssignments: [],
  authRevision: 0,
  examBusy: false,
  editingQuestion: null,
  savingQuestion: false,
  issuingExam: null,
  issuingExamBusy: false,
  generationRequest: null,
  defaultPolicy: null,
  policyBusy: false,
  issuePolicy: null,
  policyRequestId: 0,
};

const keyManager = createKeyManager({
  request: apiRequest,
  isAdmin: () => state.authenticated && $('auth-mode').value === 'admin',
  onCredentialRetired: signOut,
});

// Share one editor between organization defaults and per-exam overrides.
const defaultPolicyEditor = $('issue-policy-fields').cloneNode(true);
defaultPolicyEditor.id = 'default-policy-editor';
defaultPolicyEditor.disabled = false;
defaultPolicyEditor.querySelectorAll('[id]').forEach(el => { el.id = el.id.replace(/^issue-/, 'default-'); });
$('default-policy-fields').appendChild(defaultPolicyEditor);
const detectionEditor = createDetectionEditor($('default-detection-fields'));

const policyFields = {
  second_camera_required: 'second-camera',
  voice_monitoring: 'voice-monitoring', focus_monitoring: 'focus-monitoring',
  head_turn_monitoring: 'head-monitoring', gaze_away_monitoring: 'gaze-monitoring',
  voice_warning_points: 'voice-points', focus_warning_points: 'focus-points',
  head_turn_warning_points: 'head-points', gaze_away_warning_points: 'gaze-points',
  voice_warning_limit: 'voice-limit', focus_warning_limit: 'focus-limit',
  end_on_voice_limit: 'end-on-voice', end_on_focus_limit: 'end-on-focus',
  visual_sustain_seconds: 'visual-sustain', visual_cooldown_seconds: 'visual-cooldown',
  score_limit_enabled: 'score-enabled', violation_score_limit: 'score-limit', score_limit_action: 'score-action',
};

function writePolicy(prefix, policy) {
  for (const [name, suffix] of Object.entries(policyFields)) {
    const el = $(`${prefix}-${suffix}`);
    if (el.type === 'checkbox') el.checked = policy[name];
    else el.value = String(policy[name]);
  }
}

function readPolicy(prefix) {
  const policy = Object.fromEntries(Object.entries(policyFields).map(([name, suffix]) => {
    const el = $(`${prefix}-${suffix}`);
    return [name, el.type === 'checkbox' ? el.checked : el.type === 'number' ? Number(el.value) : el.value];
  }));
  policy.detection_rules = prefix === 'default' ? detectionEditor.read() : state.issuePolicy?.policy.detection_rules ?? null;
  return policy;
}

function updateDefaultPolicyControls() {
  const ready = state.authenticated && state.defaultPolicy && !state.policyBusy;
  $('default-policy-controls').disabled = !ready;
  $('save-default-policy').disabled = !ready;
  $('reload-default-policy').disabled = state.policyBusy;
  $('default-policy-form').setAttribute('aria-busy', String(state.policyBusy));
}

async function loadDefaultPolicy() {
  if (!state.authenticated || state.policyBusy) return;
  const requestId = ++state.policyRequestId;
  state.policyBusy = true;
  updateDefaultPolicyControls();
  $('default-policy-status').textContent = 'Loading rules…';
  try {
    const [{data}, {data: scoring}] = await Promise.all([
      apiRequest('/exam-attempts/default-policy'), apiRequest('/sessions/scoring-config'),
    ]);
    state.defaultPolicy = data;
    writePolicy('default', data.policy);
    detectionEditor.write({...scoring, shared_exam_room: false, movement_reminder_enabled: false, ...data.policy.detection_rules});
    $('default-policy-status').textContent = 'Saved rules loaded.';
  } catch (error) {
    if (requestId === state.policyRequestId && state.authenticated) $('default-policy-status').textContent = `Could not load rules: ${error.message}`;
  } finally {
    if (requestId === state.policyRequestId) { state.policyBusy = false; updateDefaultPolicyControls(); }
  }
}

$('reload-default-policy').addEventListener('click', () => {
  if (!requireExamAdmin()) return;
  loadDefaultPolicy();
});
$('default-policy-form').addEventListener('input', () => {
  $('default-policy-status').textContent = 'Unsaved changes';
});
for (const form of [$('default-policy-form'), $('issue-exam-form')]) {
  form.addEventListener('invalid', event => {
    const details = event.target.closest('details');
    if (details) details.open = true;
  }, true);
}
$('default-policy-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!requireExamAdmin() || state.policyBusy || !state.defaultPolicy) return;
  const body = {policy: readPolicy('default'), version: state.defaultPolicy.version};
  const requestId = ++state.policyRequestId;
  state.policyBusy = true;
  updateDefaultPolicyControls();
  $('default-policy-status').textContent = 'Saving…';
  try {
    const {data} = await apiRequest('/exam-attempts/default-policy', {method: 'PUT', body});
    state.defaultPolicy = data;
    $('default-policy-status').textContent = 'Saved. New exams will use these rules.';
  } catch (error) {
    if (requestId === state.policyRequestId && state.authenticated) $('default-policy-status').textContent = `Not saved: ${error.message}`;
  } finally {
    if (requestId === state.policyRequestId) { state.policyBusy = false; updateDefaultPolicyControls(); }
  }
});

$('issue-use-defaults').addEventListener('change', () => {
  const inherit = $('issue-use-defaults').checked;
  if (inherit && state.issuePolicy) writePolicy('issue', state.issuePolicy.policy);
  $('issue-policy-fields').disabled = inherit || !state.issuePolicy;
  $('issue-policy-status').textContent = inherit ? 'Organization defaults' : 'Custom rules for this exam';
});

function setNotice(message, isError = false) {
  const el = $('notice');
  if (!message) {
    el.hidden = true;
    el.textContent = '';
    el.className = 'notice';
    return;
  }
  el.hidden = false;
  el.textContent = message;
  el.className = isError ? 'notice error' : 'notice';
}

function setPill(id, text, tone = '') {
  const el = $(id);
  el.textContent = text;
  el.className = tone ? `pill ${tone}` : 'pill';
}

function currentAuthHeaders() {
  return authHeaders($('auth-mode').value, $('admin-key').value, $('session-token').value);
}

async function apiRequest(path, options = {}) {
  const method = options.method || 'GET';
  const authRevision = state.authRevision;
  const authMode = $('auth-mode').value;
  let headers;
  try {
    headers = options.public ? {} : {...currentAuthHeaders(), ...(options.headers || {})};
  } catch (err) {
    if (authRevision !== state.authRevision) throw new Error('Workspace connection changed. Please try again.');
    setNotice(err.message, true);
    throw err;
  }
  let body = options.body;
  if (body && !(body instanceof FormData) && typeof body === 'object') {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  } else if (typeof body === 'string' && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }

  let response;
  try {
    response = await fetch(path, {method, headers, body});
  } catch (err) {
    if (authRevision !== state.authRevision) throw new Error('Workspace connection changed. Please try again.');
    setNotice(`Network error calling ${path}: ${err.message}`, true);
    throw err;
  }

  if (authRevision !== state.authRevision) throw new Error('Workspace connection changed. Please try again.');
  const contentType = response.headers.get('content-type') || '';
  let data = null;

  if (contentType.includes('application/json')) {
    data = await response.json();
  } else if (contentType.startsWith('image/')) {
    data = await response.blob();
  } else {
    data = await response.text();
  }

  if (authRevision !== state.authRevision) throw new Error('Workspace connection changed. Please try again.');

  if (!response.ok) {
    const detail = data && typeof data === 'object' && data.detail
      ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))
      : `HTTP ${response.status}`;
    if (response.status === 401 && state.authenticated) signOut('Your access could not be verified. Please sign in again.');
    const error = new Error(detail);
    error.status = response.status;
    error.data = data;
    throw error;
  }

  if (data && typeof data === 'object') {
    if (typeof data.session_token === 'string' && data.session_token && !path.startsWith('/exam-attempts')) {
      $('session-token').value = data.session_token;
    }
    if (Number.isInteger(data.session_id) && Number.isInteger(data.state_version)) {
      applySessionUpdate(data);
    }
  }

  return {response, data, contentType};
}

function applySessionUpdate(data) {
  if (state.session?.session_id !== data.session_id) {
    warningSpeaker.cancel();
    $('spoken-warning').hidden = true;
    $('spoken-warning').textContent = '';
  }
  state.session = mergeSession(state.session, data) || data;
  if (state.session?.session_id) {
    $('session-id').value = String(state.session.session_id);
    const paramSessionInput = $('param-session_id');
    if (paramSessionInput) paramSessionInput.value = String(state.session.session_id);
  }
  if (Array.isArray(data.events)) {
    state.events = data.events;
    renderEvents(state.events, data.event_count, data.has_more_events);
  }
  renderSessionSummary();
  renderMetricsAndObservations(data);
}

function renderSessionSummary() {
  const s = state.session;
  const box = $('session-summary');
  if (!s) {
    box.textContent = 'Create a session or load an existing ID.';
    return;
  }
  box.replaceChildren();
  const lines = [
    `Session #${s.session_id} · ${s.status.toUpperCase()} (v${s.state_version ?? 1})`,
    `Candidate: ${s.candidate_name || s.candidate_id} (${s.candidate_id})`,
    `Exam: ${s.external_exam_id || '—'} · Org: ${s.organization_id || 'default'}`,
    `Score: ${s.suspicious_score ?? 0} · Risk: ${s.risk_level || 'low'} · Warning: ${s.warning_level || 'none'}`,
    `Identity: ${s.identity_verified ? 'Verified' : (s.face_enrolled ? 'Enrolled (awaiting match)' : 'Not enrolled')}`,
    `Review required: ${s.review_required ? 'Yes' : 'No'} · Tab switches: ${s.tab_switch_count ?? 0}`,
    ...(s.exam_attempt_id ? [`Attempt: ${s.exam_attempt_status} · Speech: ${s.voice_warning_count ?? 0} · Focus: ${s.focus_warning_count ?? 0} · Head turns: ${s.head_turn_warning_count ?? 0} · Gaze away: ${s.gaze_away_warning_count ?? 0} · Policy points: ${s.exam_violation_score ?? 0}`] : []),
  ];
  for (const line of lines) {
    const div = document.createElement('div');
    div.textContent = line;
    box.appendChild(div);
  }
}

function renderMetricsAndObservations(source) {
  const s = {...(state.session || {}), ...(source || {})};
  if (!s || s.session_id === undefined) return;
  $('metric-faces').textContent = s.face_count !== undefined && s.face_count !== null ? String(s.face_count) : '—';
  $('metric-score').textContent = s.suspicious_score !== undefined ? `${s.suspicious_score} (${s.risk_level || 'low'})` : '—';
  $('metric-identity').textContent = s.identity_verified
    ? 'Verified'
    : (s.face_enrolled ? 'Enrolled · unverified' : 'Not enrolled');
  $('metric-review').textContent = s.status === 'terminated'
    ? 'Terminated'
    : (s.review_required ? 'Review required' : 'Clear');

  const dl = $('observations');
  dl.replaceChildren();
  const pairs = [
    ['Status', s.status || '—'],
    ['Eyes', s.eye_status || '—'],
    ['Head', s.head_status || '—'],
    ['Mouth', s.mouth_status || '—'],
    ['Additional people', s.additional_person_count ?? '—'],
    ['Exam room', s.shared_exam_room === undefined ? '—' : (s.shared_exam_room ? 'Shared' : 'Individual')],
    ['Writing permitted', s.writing_permitted === undefined ? '—' : (s.writing_permitted ? 'Yes, throughout exam' : 'No')],
    ['Phone detected', s.phone_detected ? 'Yes' : 'No'],
    ['Camera obstructed', s.camera_obstructed ? 'Yes' : 'No'],
    ['Identity similarity', s.identity_similarity !== undefined && s.identity_similarity !== null ? Number(s.identity_similarity).toFixed(3) : '—'],
    ['Last frame', s.last_frame_at ? new Date(s.last_frame_at).toLocaleTimeString() : 'Never'],
    ['Current observations', (s.observations || []).map(item => item.description).join(' · ') || 'None'],
    ['Glasses', s.glasses_detection_status ? s.glasses_detection_status.replaceAll('_', ' ') : 'Not assessed'],
    ['VLM review', s.vlm_status || 'No frame result yet'],
    ['Visual proposals in this frame', (s.visual_proposals || []).map(item => `${item.event_type}: ${item.status}`).join(' · ') || 'None'],
  ];
  for (const [label, value] of pairs) {
    const wrap = document.createElement('div');
    const dt = document.createElement('dt');
    dt.textContent = label;
    const dd = document.createElement('dd');
    dd.textContent = String(value);
    wrap.append(dt, dd);
    dl.appendChild(wrap);
  }

  if (Array.isArray(s.events_triggered) && s.events_triggered.length > 0) {
    $('latest-event').textContent = `Triggered: ${s.events_triggered.join(' · ')}`;
  } else if (s.latest_event) {
    $('latest-event').textContent = `Latest event: ${s.latest_event}`;
  } else {
    $('latest-event').textContent = 'No review signals recorded on this session yet.';
  }
}

function renderEvents(events, totalCount = events.length, hasMore = false) {
  state.events = events;
  const tbody = $('events');
  tbody.replaceChildren();
  if (!events || events.length === 0) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 4;
    td.className = 'empty';
    td.textContent = 'No events recorded for this session.';
    tr.appendChild(td);
    tbody.appendChild(tr);
    $('events-note').textContent = '';
    return;
  }

  const paramEventInput = $('param-event_id');
  if (paramEventInput && !paramEventInput.value && events[0]?.id) {
    paramEventInput.value = String(events[0].id);
  }

  for (const ev of events) {
    const tr = document.createElement('tr');

    const tdEvent = document.createElement('td');
    const strong = document.createElement('strong');
    strong.textContent = `#${ev.id} ${ev.event_type}`;
    const small = document.createElement('small');
    small.textContent = ev.description || '';
    tdEvent.append(strong, small);

    const tdPoints = document.createElement('td');
    tdPoints.textContent = ev.category === 'observation' ? 'Observation · 0' : `${ev.points >= 0 ? '+' : ''}${ev.points}`;

    const tdTime = document.createElement('td');
    tdTime.textContent = ev.created_at ? new Date(ev.created_at).toLocaleTimeString() : '—';

    const tdEvidence = document.createElement('td');
    if (ev.snapshot_url) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'secondary';
      btn.textContent = 'View snapshot';
      btn.addEventListener('click', () => loadSnapshot(ev.snapshot_url));
      tdEvidence.appendChild(btn);
    } else {
      tdEvidence.textContent = '—';
    }

    tr.append(tdEvent, tdPoints, tdTime, tdEvidence);
    tbody.appendChild(tr);
  }

  $('events-note').textContent = `Showing ${events.length} of ${totalCount ?? events.length} event(s).${hasMore ? ' Use GET /sessions/{session_id}/events for pagination.' : ''}`;
}

async function loadVlmReviews() {
  if ($('auth-mode').value !== 'admin') return;
  const path = sessionPath($('session-id').value);
  const {data} = await apiRequest(`${path}/vlm-reviews?limit=10`);
  const list = $('vlm-reviews');
  list.replaceChildren();
  if (!data.length) {
    const empty = document.createElement('p');
    empty.className = 'hint';
    empty.textContent = 'No reviews yet. A visual proposal can be checked from its triggering image; general context reviews need three spaced frames.';
    list.appendChild(empty);
  }
  for (const review of data) {
    const item = document.createElement('details');
    const title = document.createElement('summary');
    title.textContent = `${review.status} · ${review.provider} / ${review.model} · ${review.frame_count} frames · ${new Date(review.created_at).toLocaleTimeString()}`;
    item.appendChild(title);
    if (review.result) {
      const summary = document.createElement('p');
      summary.textContent = `${review.result.assessment}: ${review.result.summary}`;
      item.appendChild(summary);
      for (const finding of review.result.findings) {
        const line = document.createElement('p');
        line.className = 'hint';
        line.textContent = `Frames ${finding.frame_indices.join(', ')} · ${finding.attribution}: ${finding.description}`;
        item.appendChild(line);
      }
      for (const check of review.result.proposal_checks || []) {
        const line = document.createElement('p');
        line.className = 'hint';
        line.textContent = `${check.event_type} · ${check.verdict} · proposal ${check.proposal_id} · frames ${check.frame_indices.join(', ')}: ${check.reason}`;
        item.appendChild(line);
      }
      const limits = document.createElement('p');
      limits.className = 'hint';
      limits.textContent = `Limitations: ${review.result.limitations.join(' ')}`;
      item.appendChild(limits);
    }
    if (review.error_code) {
      const error = document.createElement('p');
      error.className = 'hint';
      error.textContent = `Review status: ${review.error_code}`;
      item.appendChild(error);
    }
    const frames = document.createElement('div');
    frames.className = 'button-row';
    review.frame_urls.forEach((url, index) => {
      const button = document.createElement('button');
      button.className = 'quiet';
      button.textContent = `Frame ${index} · ${new Date(review.frame_timestamps[index]).toLocaleTimeString()}`;
      button.addEventListener('click', () => loadSnapshot(url));
      frames.appendChild(button);
    });
    item.appendChild(frames);
    list.appendChild(item);
  }
}

async function loadVisualProposals() {
  if ($('auth-mode').value !== 'admin') return;
  const path = sessionPath($('session-id').value);
  const {data} = await apiRequest(`${path}/visual-proposals?limit=20`);
  const list = $('visual-proposals');
  list.replaceChildren();
  if (!data.length) {
    const empty = document.createElement('p');
    empty.className = 'hint';
    empty.textContent = 'No visual proposals for this session.';
    list.appendChild(empty);
  }
  for (const proposal of data) {
    const item = document.createElement('details');
    const title = document.createElement('summary');
    title.textContent = `${proposal.event_type} · ${proposal.status} · proposed points ${proposal.proposed_points}`;
    item.appendChild(title);
    const reason = document.createElement('p');
    reason.className = 'hint';
    reason.textContent = `${proposal.description}. ${proposal.reason || 'Awaiting verification; no proposal points applied.'} Proposal ID: ${proposal.id}`;
    item.appendChild(reason);
    const evidence = document.createElement('button');
    evidence.className = 'quiet';
    evidence.textContent = 'View triggering image';
    evidence.addEventListener('click', () => loadSnapshot(proposal.snapshot_url));
    item.appendChild(evidence);
    list.appendChild(item);
  }
}

async function loadSnapshot(snapshotUrl) {
  try {
    const {data} = await apiRequest(snapshotUrl);
    if (state.evidenceUrl) URL.revokeObjectURL(state.evidenceUrl);
    state.evidenceUrl = URL.createObjectURL(data);
    $('evidence-image').src = state.evidenceUrl;
    $('evidence').hidden = false;
  } catch (err) {
    setNotice(`Could not load evidence snapshot: ${err.message}`, true);
  }
}

async function checkServiceHealth() {
  try {
    await apiRequest('/health/ready', {public: true});
    setPill('health', 'Service ready', 'good');
  } catch {
    try {
      await apiRequest('/health/live', {public: true});
      setPill('health', 'Live · dependencies degraded', 'bad');
    } catch {
      setPill('health', 'Service unreachable', 'bad');
    }
  }
}

function updateAuthModeUI() {
  const mode = $('auth-mode').value;
  $('admin-field').hidden = mode !== 'admin';
  $('token-field').hidden = mode !== 'candidate';
  $('reminder-settings').hidden = mode !== 'admin';
}

function reminderSettingsPath() {
  if ($('auth-mode').value !== 'admin') throw new Error('Administrator access is required.');
  return $('reminder-scope').value === 'organization'
    ? '/sessions/scoring-config'
    : `${sessionPath($('session-id').value)}/scoring-config`;
}

function showReminderSettings(config) {
  $('glasses-monitoring').value = String(Boolean(config.glasses_monitoring_enabled));
  $('allow-glasses').value = String(Boolean(config.allow_glasses));
  $('glasses-points').value = String(config.glasses_detected_points);
  $('reminder-enabled').value = String(Boolean(config.movement_reminder_enabled));
  $('reminder-observations').value = String(config.movement_reminder_observations);
  $('reminder-window').value = String(config.movement_reminder_window_seconds);
  $('reminder-cooldown').value = String(config.movement_reminder_cooldown_seconds);
}

async function startCamera() {
  const authRevision = state.authRevision;
  stopCamera();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: {width: {ideal: 640}, height: {ideal: 480}},
      audio: false,
    });
    if (authRevision !== state.authRevision || !state.authenticated) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    state.cameraStream = stream;
    const video = $('camera');
    video.removeAttribute('src');
    video.controls = false;
    video.loop = false;
    video.classList.remove('unmirrored');
    video.srcObject = stream;
    video.hidden = false;
    $('upload-preview').hidden = true;
    $('camera-empty').hidden = true;
    $('stop-camera').disabled = false;
    $('frame-source').textContent = 'Source: live webcam (640 × 480 JPEG frame capture).';
    setNotice('Camera started locally. Frames are sent only when you run an analysis.');
  } catch (err) {
    setNotice(`Camera access failed: ${err.message}. You can upload a video or image instead.`, true);
  }
}

function stopCamera() {
  if (state.cameraStream) {
    for (const track of state.cameraStream.getTracks()) track.stop();
    state.cameraStream = null;
  }
  if (state.videoUrl) {
    URL.revokeObjectURL(state.videoUrl);
    state.videoUrl = null;
    state.videoFile = null;
  }
  const video = $('camera');
  video.pause();
  video.srcObject = null;
  video.removeAttribute('src');
  video.controls = false;
  video.classList.remove('unmirrored');
  video.hidden = true;
  $('stop-camera').disabled = true;
  if (state.uploadUrl) {
    $('upload-preview').hidden = false;
    $('camera-empty').hidden = true;
    $('frame-source').textContent = `Source: uploaded image (${state.uploadedFile.name}).`;
  } else {
    $('upload-preview').hidden = true;
    $('camera-empty').hidden = false;
    $('frame-source').textContent = 'Select a video, start your camera, or upload an image.';
    stopAnalysisLoop();
  }
}

function handleVideoSelect(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  if (state.cameraStream) {
    for (const track of state.cameraStream.getTracks()) track.stop();
    state.cameraStream = null;
  }
  if (state.videoUrl) URL.revokeObjectURL(state.videoUrl);
  state.videoFile = file;
  state.videoUrl = URL.createObjectURL(file);
  const video = $('camera');
  video.srcObject = null;
  video.src = state.videoUrl;
  video.controls = true;
  video.loop = true;
  video.muted = true;
  video.classList.add('unmirrored');
  video.hidden = false;
  $('upload-preview').hidden = true;
  $('camera-empty').hidden = true;
  $('stop-camera').disabled = false;
  $('frame-source').textContent = `Source: video file (${file.name}, ${Math.round(file.size / 1024)} KiB) — play or scrub to any timestamp and analyze frames.`;
  video.play().catch(() => {});
  setNotice(`Loaded video "${file.name}". Use "Analyze current frame" or "Start live frame loop" while it plays.`);
}

function handleFileSelect(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  if (state.cameraStream || state.videoUrl) stopCamera();
  if (state.uploadUrl) URL.revokeObjectURL(state.uploadUrl);
  state.uploadedFile = file;
  state.uploadUrl = URL.createObjectURL(file);
  const img = $('upload-preview');
  img.src = state.uploadUrl;
  img.hidden = false;
  $('camera-empty').hidden = true;
  $('frame-source').textContent = `Source: uploaded image (${file.name}, ${Math.round(file.size / 1024)} KiB).`;
}

async function captureFrameBlob() {
  const video = $('camera');
  if ((state.cameraStream || state.videoUrl) && !video.hidden) {
    if (video.readyState < 2) {
      throw new Error('Video frame is still loading; wait a moment or press play.');
    }
    const rawW = video.videoWidth || 640;
    const rawH = video.videoHeight || 480;
    const scale = Math.min(1, 480 / rawW, 360 / rawH);
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(16, Math.round(rawW * scale));
    canvas.height = Math.max(16, Math.round(rawH * scale));
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    return new Promise((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (blob) resolve(blob);
        else reject(new Error('Could not encode video frame.'));
      }, 'image/jpeg', 0.75);
    });
  }
  if (state.uploadedFile) {
    return state.uploadedFile;
  }
  throw new Error('Upload a video, start your camera, or upload a JPEG/PNG image first.');
}

async function runSingleAnalysis() {
  if (state.inFlight) return;
  let path;
  let frame;
  try {
    path = sessionPath($('session-id').value);
    frame = await captureFrameBlob();
  } catch (err) {
    setNotice(err.message, true);
    stopAnalysisLoop();
    return;
  }

  state.inFlight = true;
  setPill('loop-state', 'Analyzing frame...', 'live');
  try {
    const {data} = await analyzeFrame(apiRequest, path, frame);
    if (data.spoken_warning) {
      $('spoken-warning').textContent = data.spoken_warning;
      $('spoken-warning').hidden = false;
      if ($('voice-warnings').checked) warningSpeaker.speak(data);
    }
    setNotice(null);
    if (data.events_triggered?.length || data.observations_recorded) {
      await loadEventsQuietly();
    }
    if (data.visual_proposals?.length) await loadVisualProposals();
  } catch (err) {
    setNotice(`Frame analysis failed: ${err.message}`, true);
    if (err.status === 401 || err.status === 403 || err.status === 409) {
      stopAnalysisLoop();
    }
  } finally {
    state.inFlight = false;
    setPill('loop-state', state.loopActive ? 'Live analysis · 1.2s' : 'Analysis paused', state.loopActive ? 'live' : '');
  }
}

function startAnalysisLoop() {
  try {
    sessionPath($('session-id').value);
  } catch (err) {
    setNotice(err.message, true);
    return;
  }
  if (!state.cameraStream && !state.videoUrl && !state.uploadedFile) {
    setNotice('Upload a video, start your camera, or upload a JPEG/PNG image before starting live analysis.', true);
    return;
  }
  if (state.videoUrl && $('camera').paused) {
    $('camera').play().catch(() => {});
  }
  state.loopActive = true;
  $('start-loop').disabled = true;
  $('stop-loop').disabled = false;
  setPill('loop-state', 'Live analysis · 1.2s', 'live');

  const tick = async () => {
    if (!state.loopActive) return;
    await runSingleAnalysis();
    if (state.loopActive) {
      state.loopTimer = window.setTimeout(tick, 1200);
    }
  };
  tick();
}

function stopAnalysisLoop() {
  warningSpeaker.cancel();
  state.loopActive = false;
  if (state.loopTimer) {
    clearTimeout(state.loopTimer);
    state.loopTimer = null;
  }
  $('start-loop').disabled = false;
  $('stop-loop').disabled = true;
  setPill('loop-state', 'Analysis paused');
}

async function enrollCurrentFace() {
  let path;
  let frame;
  try {
    path = sessionPath($('session-id').value);
    frame = await captureFrameBlob();
  } catch (err) {
    setNotice(err.message, true);
    return;
  }
  const reference = $('review-reference').value.trim();
  if (reference.length < 3) {
    setNotice('Enter an identity review reference (at least 3 characters) before enrolling.', true);
    return;
  }
  const body = new FormData();
  body.append('review_reference', reference);
  body.append('frame', frame, 'enrollment.jpg');
  try {
    await apiRequest(`${path}/enroll-face`, {method: 'POST', body});
    setNotice('Identity reference enrolled. Analyze a subsequent frame to verify identity matching.');
  } catch (err) {
    setNotice(`Face enrollment failed: ${err.message}`, true);
  }
}

async function loadSelectedSession() {
  try {
    const path = sessionPath($('session-id').value);
    await apiRequest(path);
    setNotice(null);
  } catch (err) {
    setNotice(`Could not load session: ${err.message}`, true);
  }
}

async function loadEventsQuietly() {
  try {
    const path = sessionPath($('session-id').value);
    const {data} = await apiRequest(`${path}/events?limit=100&offset=0`);
    renderEvents(data);
  } catch {
    // Ignore background event refresh errors
  }
}

function connectFeed() {
  disconnectFeed();
  const authRevision = state.authRevision;
  const scope = $('feed-scope').value;
  let wsPath = '/ws/proctor';
  if (scope === 'session') {
    try {
      const sPath = sessionPath($('session-id').value);
      wsPath = `/ws${sPath}`;
    } catch (err) {
      setNotice(err.message, true);
      return;
    }
  }

  const mode = $('auth-mode').value;
  const authPayload = {type: 'authenticate'};
  if (mode === 'admin') {
    const key = $('admin-key').value.trim();
    if (!key) {
      setNotice('Enter your admin key first.', true);
      return;
    }
    authPayload.api_key = key;
  } else if (mode === 'candidate') {
    const token = $('session-token').value.trim();
    if (!token) {
      setNotice('Enter the selected session token first.', true);
      return;
    }
    authPayload.session_token = token;
  }

  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const socket = new WebSocket(`${proto}//${window.location.host}${wsPath}`);
  state.socket = socket;
  setPill('socket-state', 'Connecting...', 'live');
  $('connect-feed').disabled = true;
  $('disconnect-feed').disabled = false;

  socket.addEventListener('open', () => {
    if (authRevision !== state.authRevision || state.socket !== socket) return;
    socket.send(JSON.stringify(authPayload));
  });

  socket.addEventListener('message', async (event) => {
    if (authRevision !== state.authRevision || state.socket !== socket) return;
    if (event.data === 'pong') return;
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === 'authenticated') {
        setPill('socket-state', `Feed connected (${scope})`, 'good');
        state.pingTimer = window.setInterval(() => {
          if (state.socket?.readyState === WebSocket.OPEN) state.socket.send('ping');
        }, 10000);
        if ($('session-id').value) {
          await loadSelectedSession();
        }
        return;
      }
      if (msg.type === 'vlm_review_updated' || msg.type === 'visual_proposals_updated') {
        if (String(msg.session_id) === String($('session-id').value)) {
          await loadVlmReviews();
          await loadVisualProposals();
        }
        return;
      }
      if (Number.isInteger(msg.session_id)) {
        applySessionUpdate(msg);
        if (String(msg.session_id) === String($('session-id').value)) {
          await loadEventsQuietly();
        }
      }
    } catch {
      // Ignore malformed message
    }
  });

  socket.addEventListener('close', (event) => {
    if (state.socket !== socket) return;
    if (state.pingTimer) {
      clearInterval(state.pingTimer);
      state.pingTimer = null;
    }
    state.socket = null;
    $('connect-feed').disabled = false;
    $('disconnect-feed').disabled = true;
    const tone = event.code === 1000 ? '' : 'bad';
    setPill('socket-state', `Feed disconnected (${event.code})`, tone);
  });
}

function disconnectFeed() {
  if (state.pingTimer) {
    clearInterval(state.pingTimer);
    state.pingTimer = null;
  }
  if (state.socket) {
    state.socket.close(1000);
    state.socket = null;
  }
  $('connect-feed').disabled = false;
  $('disconnect-feed').disabled = true;
  setPill('socket-state', 'Feed disconnected');
}

function init() {
  $('load-reminder-settings').addEventListener('click', async () => {
    try {
      const path = reminderSettingsPath();
      const {data} = await apiRequest(path);
      showReminderSettings(data);
      $('reminder-save-status').textContent = `Loaded rules from ${path}.`;
    } catch (err) { setNotice(`Could not load reminder rules: ${err.message}`, true); }
  });
  $('reminder-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    try {
      const path = reminderSettingsPath();
      const body = {
        movement_reminder_enabled: $('reminder-enabled').value === 'true',
        movement_reminder_observations: Number($('reminder-observations').value),
        movement_reminder_window_seconds: Number($('reminder-window').value),
        movement_reminder_cooldown_seconds: Number($('reminder-cooldown').value),
        glasses_monitoring_enabled: $('glasses-monitoring').value === 'true',
        allow_glasses: $('allow-glasses').value === 'true',
        glasses_detected_points: Number($('glasses-points').value),
      };
      const {data} = await apiRequest(path, {method: 'PUT', body});
      showReminderSettings(data);
      $('reminder-save-status').textContent = `Saved rules to ${path}. Session overrides take precedence over organization defaults.`;
      setNotice('Camera rules saved.');
    } catch (err) { setNotice(`Could not save reminder rules: ${err.message}`, true); }
  });
  if (!warningSpeaker.supported) {
    $('voice-warnings').checked = false;
    $('voice-warnings').disabled = true;
    $('test-voice').disabled = true;
    $('voice-help').textContent = 'This browser does not support speech. Reminders will still appear as text.';
  }
  $('voice-warnings').addEventListener('change', () => {
    if (!$('voice-warnings').checked) warningSpeaker.cancel();
  });
  $('test-voice').addEventListener('click', () => {
    const name = state.session?.candidate_name || $('candidate-name').value.trim() || 'Candidate';
    warningSpeaker.speak({session_id: 0, spoken_warning: `${name}, voice reminders are ready. Please keep your attention on your exam.`}, true);
  });
  updateAuthModeUI();
  checkServiceHealth();

  $('auth-mode').addEventListener('change', updateAuthModeUI);
  $('check-vlm').addEventListener('click', async () => {
    try {
      const {data} = await apiRequest('/vlm/status');
      setPill('vlm-state', data.enabled && data.configured ? 'Enabled' : 'Setup needed', data.enabled && data.configured ? 'good' : '');
      $('vlm-config-note').textContent = `${data.provider} / ${data.model || 'model required'} · ${data.pending} pending. ${data.missing.length ? `Missing: ${data.missing.join(', ')}. Add the provider key in the private service environment.` : (data.enabled ? 'AI assistance is available on request. No automatic AI reviews.' : 'AI assistance is disabled. You can still review detector evidence directly.')}`;
    } catch (err) { setNotice(`Could not check VLM setup: ${err.message}`, true); }
  });
  $('load-vlm').addEventListener('click', async () => {
    try { await loadVlmReviews(); await loadVisualProposals(); } catch (err) { setNotice(`Could not load VLM reviews: ${err.message}`, true); }
  });
  $('load-proposals').addEventListener('click', async () => {
    try { await loadVisualProposals(); } catch (err) { setNotice(`Could not load visual proposals: ${err.message}`, true); }
  });
  $('request-vlm').addEventListener('click', async () => {
    try {
      const path = sessionPath($('session-id').value);
      await apiRequest(`${path}/vlm-reviews`, {method: 'POST'});
      await loadVlmReviews();
      setNotice('VLM review queued. Refresh reviews or connect the session feed for completion updates.');
    } catch (err) { setNotice(`Could not request VLM review: ${err.message}`, true); }
  });

  $('check-access').addEventListener('click', async () => {
    const mode = $('auth-mode').value;
    $('check-access').disabled = true;
    $('sign-in-status').textContent = 'Verifying access…';
    try {
      if (mode === 'admin') {
        await apiRequest(location.hash === '#keys' ? '/api-keys/permissions' : '/sessions/scoring-config');
        setNotice('Administrator key verified.');
        markWorkspaceConnected('Administrator');
      } else if (mode === 'candidate') {
        const path = sessionPath($('session-id').value);
        await apiRequest(path);
        setNotice('Scoped candidate session token verified.');
        markWorkspaceConnected('Candidate');
      } else {
        await apiRequest('/sessions');
      }
    } catch (err) {
      $('sign-in-status').textContent = `Could not sign in: ${err.message}`;
    } finally { $('check-access').disabled = false; }
  });

  $('create-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    try {
      const payload = {
        candidate_id: $('candidate-id').value.trim(),
        candidate_name: $('candidate-name').value.trim() || null,
        external_exam_id: $('exam-id').value.trim() || null,
        privacy_notice_version: $('privacy-version').value.trim(),
        lawful_basis_reference: $('lawful-reference').value.trim(),
        scoring_config: {
          shared_exam_room: $('shared-exam-room').value === 'true',
          allow_scratch_paper: $('allow-writing').value === 'true',
          allow_books: $('allow-books').value === 'true',
        },
      };
      const {data} = await apiRequest('/sessions', {method: 'POST', body: payload});
      renderEvents([]);
      setNotice(`Proctoring session #${data.session_id} created for this learner.`);
    } catch (err) {
      setNotice(`Could not create session: ${err.message}`, true);
    }
  });

  $('load-session').addEventListener('click', loadSelectedSession);
  $('refresh-session').addEventListener('click', loadSelectedSession);

  $('list-sessions').addEventListener('click', async () => {
    try {
      const {data} = await apiRequest('/sessions?limit=20&offset=0');
      const box = $('session-list');
      box.replaceChildren();
      if (!data.length) {
        setNotice('No sessions found for this organization.');
        return;
      }
      for (const item of data) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = `#${item.session_id} · ${item.candidate_name || item.candidate_id} · ${item.status} (score ${item.suspicious_score})`;
        btn.addEventListener('click', () => {
          $('session-id').value = String(item.session_id);
          loadSelectedSession();
        });
        box.appendChild(btn);
      }
      setNotice(null);
    } catch (err) {
      setNotice(`Could not list sessions: ${err.message}`, true);
    }
  });

  $('end-session').addEventListener('click', async () => {
    try {
      const path = sessionPath($('session-id').value);
      stopAnalysisLoop();
      await apiRequest(`${path}/end`, {method: 'POST'});
      setNotice('Session ended.');
    } catch (err) {
      setNotice(`Could not end session: ${err.message}`, true);
    }
  });

  $('start-camera').addEventListener('click', startCamera);
  $('stop-camera').addEventListener('click', stopCamera);
  $('video-file').addEventListener('change', handleVideoSelect);
  $('frame-file').addEventListener('change', handleFileSelect);
  $('analyze-once').addEventListener('click', runSingleAnalysis);
  $('start-loop').addEventListener('click', startAnalysisLoop);
  $('stop-loop').addEventListener('click', stopAnalysisLoop);
  $('enroll-face').addEventListener('click', enrollCurrentFace);

  $('load-events').addEventListener('click', async () => {
    try {
      const path = sessionPath($('session-id').value);
      const {data} = await apiRequest(`${path}/events?limit=100&offset=0`);
      renderEvents(data);
      setNotice(null);
    } catch (err) {
      setNotice(`Could not load events: ${err.message}`, true);
    }
  });
  $('view-phone-evidence').addEventListener('click', async () => {
    if (!state.session?.exam_attempt_id) { setNotice('Load the controlled exam session first.', true); return; }
    await loadSnapshot(`/exam-attempts/${state.session.exam_attempt_id}/second-camera/frame`);
  });

  $('connect-feed').addEventListener('click', connectFeed);
  $('disconnect-feed').addEventListener('click', disconnectFeed);

  $('close-evidence').addEventListener('click', () => {
    $('evidence').hidden = true;
    $('evidence-image').removeAttribute('src');
    if (state.evidenceUrl) {
      URL.revokeObjectURL(state.evidenceUrl);
      state.evidenceUrl = null;
    }
  });

}

function renderGeneratedExam(data) {
  const box = $('generated-exam');
  const heading = document.createElement('h3');
  heading.className = 'exam-preview-heading';
  heading.textContent = data.exam.title;
  const metadata = document.createElement('p');
  metadata.className = 'exam-preview-meta';
  metadata.textContent = `Learner: ${data.exam.candidate_id || data.candidate_id} · ${examTypeLabel(data.exam.exam_type)} · Exam ${data.exam.exam_id.slice(0, 8)}`;
  const list = document.createElement('ol');
  list.className = 'question-list';
  for (const question of data.exam.questions) {
    const item = document.createElement('li');
    item.className = 'exam-question';
    const prompt = document.createElement('p');
    prompt.className = 'question-prompt';
    prompt.textContent = question.question;
    item.appendChild(prompt);
    const kind = question.question_type || 'objective';
    const editRow = document.createElement('div');
    editRow.className = 'question-toolbar';
    const points = document.createElement('span');
    points.textContent = `${question.points} ${question.points === 1 ? 'mark' : 'marks'}`;
    const edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'text-button';
    edit.textContent = 'Edit question';
    edit.setAttribute('aria-label', `Edit question ${question.question_id}`);
    edit.addEventListener('click', () => openQuestionEditor(question.question_id));
    editRow.append(points, edit);
    item.prepend(editRow);
    if (kind === 'objective') {
      const options = document.createElement('ol');
      options.className = 'answer-options';
      for (const option of question.options) {
        const choice = document.createElement('li');
        choice.textContent = option;
        options.appendChild(choice);
      }
      item.appendChild(options);
    } else if (kind === 'theory' || kind === 'fill_in_gap') {
      const response = document.createElement(kind === 'theory' ? 'textarea' : 'input');
      response.className = 'response-placeholder';
      response.disabled = true;
      response.setAttribute('aria-label', `${question.question_id} learner response preview`);
      response.placeholder = kind === 'theory' ? 'Learner writes a detailed answer here…' : 'Learner enters the missing word or phrase…';
      if (kind === 'theory') response.rows = 4;
      item.appendChild(response);
    } else if (kind === 'coding_lab') {
      const language = document.createElement('p');
      language.className = 'code-language';
      language.textContent = `Language: ${question.language} · Starter code`;
      const code = document.createElement('pre');
      code.className = 'code-preview';
      code.textContent = question.starter_code;
      item.append(language, code);
      for (const [index, test] of question.sample_tests.entries()) {
        const sample = document.createElement('pre');
        sample.className = 'sample-test';
        sample.textContent = `Sample ${index + 1}\nInput: ${test.input}\nExpected output: ${test.expected_output}`;
        item.appendChild(sample);
      }
    }
    list.appendChild(item);
  }
  const answers = document.createElement('details');
  answers.className = 'private-answers';
  const summary = document.createElement('summary');
  summary.textContent = 'Private answer key & course references';
  answers.appendChild(summary);
  for (const answer of data.answer_key) {
    const reference = document.createElement('div');
    reference.className = 'answer-reference';
    const correct = document.createElement('strong');
    const kind = answer.question_type || 'objective';
    correct.textContent = kind === 'objective'
      ? `${answer.question_id.toUpperCase()} · Answer ${String.fromCharCode(65 + answer.correct_option_index)}`
      : `${answer.question_id.toUpperCase()} · ${examTypeLabel(kind)} marking guide`;
    const explanation = document.createElement('p');
    explanation.textContent = answer.explanation;
    const source = document.createElement('p');
    source.textContent = `${answer.course_id} — “${answer.source_quote}”`;
    reference.append(correct, explanation, source);
    if (kind === 'theory' || kind === 'fill_in_gap') {
      const expected = document.createElement('p');
      expected.textContent = kind === 'theory' ? `Expected answer: ${answer.expected_answer}`
        : `Accepted answers: ${answer.accepted_answers.join(' / ')}. Match without case sensitivity after trimming whitespace.`;
      reference.appendChild(expected);
    }
    if (answer.rubric) {
      const rubric = document.createElement('ul');
      for (const criterion of answer.rubric) {
        const line = document.createElement('li');
        line.textContent = criterion;
        rubric.appendChild(line);
      }
      reference.appendChild(rubric);
    }
    if (kind === 'coding_lab') {
      const solution = document.createElement('pre');
      solution.className = 'code-preview';
      solution.textContent = answer.reference_solution;
      reference.appendChild(solution);
      for (const test of answer.private_tests) {
        const line = document.createElement('pre');
        line.className = 'sample-test';
        line.textContent = `Private test\nInput: ${test.input}\nExpected output: ${test.expected_output}`;
        reference.appendChild(line);
      }
    }
    answers.appendChild(reference);
  }
  box.replaceChildren(heading, metadata, list, answers);
  setPill('preview-status', 'Ready for review', 'good');
  $('preview-summary').textContent = `${data.exam.total_points} points · Private marking guide available below`;
  $('download-exam').hidden = false;
  $('draft-actions').hidden = false;
  updateAssessmentOverview();
}

function setExamBusy(busy) {
  state.examBusy = busy;
  for (const id of ['open-draft', 'save-draft', 'download-exam', 'assignment-history']) $(id).disabled = busy;
}

function requireExamAdmin() {
  if (state.authenticated && $('admin-key').value.trim()) return true;
  $('connection-dialog').showModal();
  setNotice('Connect as an administrator to work with private exam drafts.', true);
  return false;
}

function rememberExam(data) {
  state.generatedExam = data;
  state.examAssignments = state.examAssignments.filter((entry) => entry.exam.exam_id !== data.exam.exam_id);
  state.examAssignments.unshift(data);
  state.examAssignments.length = Math.min(20, state.examAssignments.length);
  refreshAssignmentHistory();
  renderGeneratedExam(data);
}

function editorField(parent, labelText, path, value, {kind = 'text', max = 2000, rows = 3, choices = null} = {}) {
  const label = document.createElement('label');
  label.appendChild(document.createTextNode(labelText));
  const field = document.createElement(choices ? 'select' : kind === 'text' || kind === 'number' ? 'input' : 'textarea');
  if (choices) {
    for (const [value, text] of choices) {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = text;
      field.appendChild(option);
    }
  } else if (field.tagName === 'INPUT') {
    field.type = kind;
    if (kind === 'number') { field.min = '1'; field.max = '100'; field.step = '1'; }
  } else { field.rows = rows; }
  field.dataset.editPath = path;
  field.dataset.editKind = kind;
  field.value = Array.isArray(value) ? value.join('\n') : value;
  field.required = kind !== 'test';
  field.maxLength = max;
  if (kind === 'code' || kind === 'test') { field.classList.add('code-input'); field.spellcheck = false; }
  label.appendChild(field);
  parent.appendChild(label);
  return field;
}

function editorTestCases(parent, name, labelText, cases, max) {
  const group = document.createElement('fieldset');
  group.className = 'editor-tests';
  group.dataset.testGroup = name;
  const legend = document.createElement('legend');
  legend.textContent = labelText;
  const list = document.createElement('div');
  const add = document.createElement('button');
  add.type = 'button';
  add.className = 'text-button';
  add.textContent = 'Add test case';
  function refresh() {
    add.disabled = list.children.length >= max;
    [...list.children].forEach((row, index) => {
      row.querySelector('strong').textContent = `Test ${index + 1}`;
      row.querySelector('button').disabled = list.children.length <= 1;
    });
  }
  function append(test) {
    if (list.children.length >= max) return;
    const row = document.createElement('div');
    row.className = 'test-case-row';
    const header = document.createElement('div');
    header.className = 'question-toolbar';
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'text-button';
    remove.textContent = 'Remove test';
    remove.addEventListener('click', () => { row.remove(); refresh(); });
    header.append(document.createElement('strong'), remove);
    row.appendChild(header);
    editorField(row, 'Input (stdin)', 'input', test.input, {kind: 'test'});
    editorField(row, 'Expected output (stdout)', 'expected_output', test.expected_output, {kind: 'test'});
    list.appendChild(row);
    refresh();
  }
  add.addEventListener('click', () => append({input: '', expected_output: ''}));
  group.append(legend, list, add);
  parent.appendChild(group);
  cases.forEach(append);
}

function openQuestionEditor(questionId) {
  if (state.examBusy || !state.generatedExam || !requireExamAdmin()) return;
  const draft = structuredClone(state.generatedExam);
  const question = draft.exam.questions.find((entry) => entry.question_id === questionId);
  const answer = draft.answer_key.find((entry) => entry.question_id === questionId);
  state.editingQuestion = {draft, question, answer, revision: state.authRevision};
  const fields = $('editor-fields');
  fields.replaceChildren();
  $('editor-title').textContent = `Edit ${questionId.toUpperCase()} · ${examTypeLabel(question.question_type)}`;
  $('editor-error').hidden = true;
  editorField(fields, 'Exam title', 'exam.title', draft.exam.title, {max: 200});
  editorField(fields, 'Question', 'question.question', question.question, {kind: 'multiline', rows: 4});
  editorField(fields, 'Marks', 'question.points', question.points, {kind: 'number'});
  const kind = question.question_type;
  if (kind === 'objective') {
    question.options.forEach((option, index) => editorField(fields, `Option ${String.fromCharCode(65 + index)}`, `option.${index}`, option));
    editorField(fields, 'Correct answer', 'answer.correct_option_index', answer.correct_option_index,
      {kind: 'index', choices: [0, 1, 2, 3].map((index) => [String(index), `Option ${String.fromCharCode(65 + index)}`])});
  } else if (kind === 'theory') {
    editorField(fields, 'Expected answer (private)', 'answer.expected_answer', answer.expected_answer, {kind: 'multiline', rows: 5});
  } else if (kind === 'fill_in_gap') {
    editorField(fields, 'Accepted answers (private, one per line)', 'answer.accepted_answers', answer.accepted_answers, {kind: 'lines'});
  } else {
    editorField(fields, 'Starter code (shown to learner)', 'question.starter_code', question.starter_code, {kind: 'code', max: 12000, rows: 7});
    editorField(fields, 'Reference solution (private)', 'answer.reference_solution', answer.reference_solution, {kind: 'code', max: 12000, rows: 7});
    editorTestCases(fields, 'sample_tests', 'Sample tests · shown to learner', question.sample_tests, 3);
    editorTestCases(fields, 'private_tests', 'Private tests · marking only', answer.private_tests, 8);
  }
  if (answer.rubric) editorField(fields, 'Marking criteria (private, one per line)', 'answer.rubric', answer.rubric, {kind: 'lines', max: 16000, rows: 4});
  editorField(fields, 'Answer explanation (private)', 'answer.explanation', answer.explanation, {kind: 'multiline'});
  $('editor-source').textContent = `Original course reference: ${answer.course_id} — “${answer.source_quote}”`;
  $('question-editor').showModal();
  $('question-editor').scrollTop = 0;
  fields.querySelector('input, textarea, select')?.focus({preventScroll: true});
}

function closeQuestionEditor() {
  if (state.savingQuestion) return;
  $('question-editor').close();
  state.editingQuestion = null;
  $('editor-fields').replaceChildren();
}
$('close-editor').addEventListener('click', closeQuestionEditor);
$('cancel-editor').addEventListener('click', closeQuestionEditor);
$('question-editor').addEventListener('cancel', (event) => {
  event.preventDefault();
  closeQuestionEditor();
});
$('question-editor-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const editing = state.editingQuestion;
  if (!editing || state.savingQuestion) return;
  const {draft, question, answer, revision} = editing;
  for (const field of $('editor-fields').querySelectorAll('[data-edit-path]')) {
    if (field.closest('[data-test-group]')) continue;
    const [target, property] = field.dataset.editPath.split('.');
    let value = field.value;
    if (['number', 'index'].includes(field.dataset.editKind)) value = Number(value);
    if (field.dataset.editKind === 'lines') value = value.split('\n').map((line) => line.trim()).filter(Boolean);
    if (target === 'option') question.options[Number(property)] = value;
    else ({exam: draft.exam, question, answer})[target][property] = value;
  }
  for (const group of $('editor-fields').querySelectorAll('[data-test-group]')) {
    const cases = [...group.querySelectorAll('.test-case-row')].map((row) =>
      Object.fromEntries([...row.querySelectorAll('[data-edit-path]')].map((field) => [field.dataset.editPath, field.value])));
    (group.dataset.testGroup === 'sample_tests' ? question : answer)[group.dataset.testGroup] = cases;
  }
  draft.exam.total_points = draft.exam.questions.reduce((sum, entry) => sum + entry.points, 0);
  state.savingQuestion = true;
  const controls = [...$('question-editor').querySelectorAll('button, input, select, textarea')];
  const disabledBefore = controls.map((control) => control.disabled);
  controls.forEach((control) => { control.disabled = true; });
  $('save-question').textContent = 'Checking changes…';
  $('editor-error').hidden = true;
  try {
    const {data} = await apiRequest('/exams/validate-draft', {method: 'POST', body: draft});
    if (revision !== state.authRevision || state.editingQuestion !== editing) return;
    rememberExam(data);
    $('question-editor').close();
    state.editingQuestion = null;
    $('editor-fields').replaceChildren();
    setNotice('Question updated. Review its accuracy against the original course material, then save your private draft.');
  } catch (err) {
    if (revision !== state.authRevision) return;
    const detail = err.status === 422 && Array.isArray(err.data?.detail)
      ? [...new Set(err.data.detail.map((item) => item.msg))].join(' ') : err.message;
    $('editor-error').textContent = `Changes were not applied. ${detail}`;
    $('editor-error').hidden = false;
  } finally {
    state.savingQuestion = false;
    controls.forEach((control, index) => { control.disabled = disabledBefore[index]; });
    $('save-question').textContent = 'Apply changes';
  }
});

function downloadFile(text, filename, type = 'application/json') {
  const url = URL.createObjectURL(new Blob([text], {type}));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

$('save-draft').addEventListener('click', async () => {
  if (state.examBusy || !state.generatedExam || !requireExamAdmin()) return;
  const draft = structuredClone(state.generatedExam);
  const revision = state.authRevision;
  setExamBusy(true);
  try {
    const encrypted = await encryptExamDraft(draft, $('admin-key').value);
    if (revision !== state.authRevision) return;
    const id = draft.exam.exam_id.replace(/[^a-z0-9_-]/gi, '_');
    downloadFile(encrypted, `exam-${id}.cbedraft`);
    setNotice('Private draft downloaded. Keep the same admin key available to reopen this file.');
  } catch (err) {
    if (revision === state.authRevision) setNotice(err.message, true);
  } finally { setExamBusy(false); }
});
$('open-draft').addEventListener('click', () => {
  if (!state.examBusy && requireExamAdmin()) $('draft-file').click();
});
$('draft-file').addEventListener('change', async () => {
  const file = $('draft-file').files[0];
  $('draft-file').value = '';
  if (!file || state.examBusy || !requireExamAdmin()) return;
  const revision = state.authRevision;
  const key = $('admin-key').value;
  setExamBusy(true);
  try {
    if (file.size > 1024 * 1024) throw new Error('Private draft files must be under 1 MB.');
    const draft = await decryptExamDraft(await file.text(), key);
    if (revision !== state.authRevision) return;
    const {data} = await apiRequest('/exams/validate-draft', {method: 'POST', body: draft});
    if (revision !== state.authRevision) return;
    rememberExam(data);
    setNotice('Private draft opened. Its original learner assignment has been preserved.');
  } catch (err) {
    if (revision === state.authRevision) setNotice(err.status === 422 ? 'This draft contains invalid exam data. Your current exam has been kept.' : err.message, true);
  } finally { setExamBusy(false); }
});

$('check-exam-generation').addEventListener('click', async () => {
  if (!requireExamAdmin()) return;
  try {
    const [{data}, {data: knowledge}] = await Promise.all([apiRequest('/exams/generation-status'), apiRequest('/knowledge/status')]);
    $('exam-generation-status').textContent = data.enabled && data.configured && knowledge.enabled && knowledge.configured
      ? 'Exam generation and course retrieval are configured.'
      : 'Exam generation needs configuration. Ask your service administrator to enable the AI and course connection.';
  } catch (err) {
    $('exam-generation-status').textContent = err.message;
  }
});

$('exam-generation-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (state.examBusy) return;
  const authRevision = state.authRevision;
  const button = $('generate-exam');
  const courseIds = [...$('studied-course-list').querySelectorAll('input:checked')].map((input) => input.value);
    if (state.studiedCandidate !== $('generation-candidate-id').value.trim() || !courseIds.length) {
    setNotice('Load this learner’s coursework and select at least one course.', true);
    showAssessmentStep('courses');
    return;
  }
  if (!state.authenticated || !$('admin-key').value.trim()) {
    $('connection-dialog').showModal();
    setNotice('Connect as an administrator to generate an exam.', true);
    return;
  }
  const controls = [...$('exam-generation-form').elements];
  const disabledBefore = new Map(controls.map((control) => [control, control.disabled]));
  controls.forEach((control) => { control.disabled = true; });
  setExamBusy(true);
  $('generated-exam').setAttribute('aria-busy', 'true');
  button.querySelector('span').textContent = 'Creating your exam…';
  $('download-exam').hidden = true;
  $('draft-actions').hidden = true;
  state.generatedExam = null;
  $('assignment-history').disabled = true;
  $('assignment-history').value = '';
  updateAssessmentOverview();
  setGenerationFeedback('loading');
  try {
    const exam = {
      candidate_id: $('generation-candidate-id').value.trim(),
      course_ids: courseIds, focus: $('generation-focus').value.trim(),
      question_count: Number($('generation-count').value), difficulty: $('generation-difficulty').value,
      duration_minutes: Number($('generation-duration').value),
      exam_type: $('generation-type').value,
      coding_language: $('generation-language').value,
    };
    const serialized = JSON.stringify(exam);
    if (state.generationRequest?.serialized !== serialized) {
      state.generationRequest = {serialized, request_key: crypto.randomUUID()};
    }
    const {data: job} = await apiRequest('/knowledge/generation-jobs', {method: 'POST', body: {
      request_key: state.generationRequest.request_key, exam,
    }});
    const data = await waitForGenerationJob(apiRequest, job.job_id, {
      active: () => authRevision === state.authRevision,
      onProgress: (current) => {
        $('exam-generation-status').textContent = current.status === 'queued'
          ? 'Your exam is queued. You can find its progress in Saved exams.'
          : 'Generating and checking fresh questions against saved exam history…';
      },
    });
    if (authRevision !== state.authRevision) return;
    if (!data) {
      setGenerationFeedback('pending', 'Your request is still processing. Open Saved exams and refresh Generation requests to check its progress.');
      return;
    }
    state.generationRequest = null;
    rememberExam(data);
    $('exam-generation-status').textContent = 'Exam saved and checked against the configured question history. Review before issuing.';
  } catch (err) {
    if (authRevision !== state.authRevision) return;
    if (err.terminalJob) state.generationRequest = null;
    const message = err.status === 401 ? 'Your workspace key could not be verified. Check your connection settings.'
      : err.status === 429 ? 'You have reached the generation limit. Please try again in a minute.'
      : err.status === 502 || err.status === 503 ? 'The AI service could not generate this exam. Check the provider setup or try again.'
      : `Could not generate exam: ${err.message}`;
    setGenerationFeedback('error', message);
  } finally {
    setExamBusy(false);
    controls.forEach((control) => { control.disabled = disabledBefore.get(control); });
    $('generated-exam').setAttribute('aria-busy', 'false');
    $('assignment-history').disabled = false;
    button.querySelector('span').textContent = 'Generate exam';
  }
});

function workspaceIcon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', `#i-${name}`);
  svg.appendChild(use);
  return svg;
}

function markWorkspaceConnected(role) {
  state.authenticated = true;
  document.body.classList.add('signed-in');
  $('connection-dialog').close();
  $('sign-in-status').textContent = '';
  const button = document.querySelector('.top-actions .connection-trigger');
  button.replaceChildren(workspaceIcon('shield'), document.createTextNode(`${role} connected`));
  setNotice(`${role} workspace connected. You’re ready to continue.`);
  if (location.hash === '#rules' && role === 'Administrator') loadDefaultPolicy();
  if (location.hash === '#keys' && role === 'Administrator') keyManager.load();
}

function setGenerationFeedback(type, message = '') {
  const box = document.createElement('div');
  box.className = type === 'loading' ? 'generation-loading' : 'generation-error';
  const heading = document.createElement('h3');
  const detail = document.createElement('p');
  if (type === 'loading') {
    const spinner = document.createElement('span');
    spinner.className = 'loading-orbit';
    spinner.setAttribute('aria-hidden', 'true');
    heading.textContent = 'Your exam is taking shape';
    detail.textContent = 'Writing questions and finding supporting references in your course material.';
    box.append(spinner, heading, detail);
    setPill('preview-status', 'Generating…', 'live');
    $('exam-generation-status').textContent = 'Generating your exam. This may take a moment.';
  } else if (type === 'pending') {
    box.className = 'generation-loading';
    heading.textContent = 'Your request is saved';
    detail.textContent = message;
    box.append(workspaceIcon('file'), heading, detail);
    setPill('preview-status', 'Queued');
    $('exam-generation-status').textContent = message;
  } else {
    heading.textContent = 'Let’s give that another try';
    detail.textContent = message;
    box.append(workspaceIcon('file'), heading, detail);
    setPill('preview-status', 'Needs attention', 'bad');
    $('exam-generation-status').textContent = message;
  }
  $('generated-exam').replaceChildren(box);
}

function updateCourseEditor() {
  updateAssessmentOverview();
}

function showWorkspaceView(event) {
  const views = {
    studio: ['Exam studio', 'COMPUTER-BASED EXAMINATION', 'Set each learner’s exam from the courses they have studied.'],
    proctoring: ['Live proctoring', 'ASSESS WITH CONFIDENCE', 'Set up a session and follow the observations that matter.'],
    reviews: ['Review center', 'EVIDENCE & OVERSIGHT', 'Review visual evidence and keep human judgment at the center.'],
    courses: ['Coursework', 'TAUGHT MATERIAL', 'Manage studied lessons and index course PDFs for assessment.'],
    exams: ['Saved exams', 'ASSESSMENT RECORDS', 'Reopen your organization?s saved exams and private marking guides.'],
    rules: ['Exam rules', 'SETTINGS', 'Default monitoring and submission settings.'],
    keys: ['API keys', 'SETTINGS', 'Manage access for your integrations.'],
  };
  const requested = location.hash.slice(1);
  if (requested === 'main-content') return;
  const selected = Object.hasOwn(views, requested) ? requested : 'studio';
  if (selected === 'keys') keyManager.load();
  else keyManager.hide();
  document.querySelectorAll('.app-view').forEach((view) => { view.hidden = view.id !== `view-${selected}`; });
  document.querySelectorAll('[data-view-target]').forEach((link) => {
    const active = link.dataset.viewTarget === selected;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  const [title, eyebrow, description] = views[selected];
  $('page-title').textContent = title;
  $('breadcrumb-page').textContent = title;
  $('page-eyebrow').textContent = eyebrow;
  $('page-description').textContent = description;
  document.title = `Floor9 — ${title}`;
  window.scrollTo({top: 0, behavior: 'instant'});
  if (selected === 'exams' && state.authenticated) loadSavedExams();
  if (selected === 'rules' && state.authenticated && !state.defaultPolicy) loadDefaultPolicy();
  if (event?.type === 'hashchange') $('page-title').focus({preventScroll: true});
}

document.querySelectorAll('.connection-trigger').forEach((button) => {
  button.addEventListener('click', () => $('connection-dialog').showModal());
});
$('close-connection').addEventListener('click', () => $('connection-dialog').close());
$('exam-generation-form').addEventListener('input', updateCourseEditor);
$('download-exam').addEventListener('click', () => {
  if (state.examBusy || !state.generatedExam) return;
  const exam = state.generatedExam.exam;
  const learner = (exam.candidate_id || state.generatedExam.candidate_id).replace(/[^a-z0-9_-]/gi, '_');
  const id = exam.exam_id.replace(/[^a-z0-9_-]/gi, '_');
  downloadFile(JSON.stringify(exam, null, 2), `exam-${learner}-${id}.json`);
});
window.addEventListener('hashchange', showWorkspaceView);
function updateAssessmentOverview() {
  const exam = state.generatedExam?.exam;
  $('overview-questions').textContent = exam ? exam.questions.length : $('generation-count').value || '—';
  $('overview-duration').textContent = `${exam ? exam.duration_minutes : $('generation-duration').value || '—'} min`;
  const difficulty = exam?.difficulty || $('generation-difficulty').value;
  $('overview-difficulty').textContent = difficulty.charAt(0).toUpperCase() + difficulty.slice(1);
  const learner = exam?.candidate_id || state.generatedExam?.candidate_id || $('generation-candidate-id').value.trim();
  $('overview-context').textContent = `${examTypeLabel(exam?.exam_type || $('generation-type').value)} · ${learner ? 'Learner: ' + learner : 'Learner not selected'}`;
}

function examTypeLabel(kind) {
  return {objective: 'Objective', theory: 'Theory', coding_lab: 'Coding lab', fill_in_gap: 'Fill in the gap'}[kind] || 'Objective';
}

function refreshAssignmentHistory() {
  const select = $('assignment-history');
  const placeholder = document.createElement('option');
  placeholder.value = '';
  placeholder.textContent = 'Choose an exam';
  select.replaceChildren(placeholder);
  for (const entry of state.examAssignments) {
    const option = document.createElement('option');
    option.value = entry.exam.exam_id;
    option.textContent = `${entry.candidate_id} · ${examTypeLabel(entry.exam.exam_type)} · ${entry.exam.exam_id.slice(0, 8)}`;
    select.appendChild(option);
  }
  select.value = state.generatedExam?.exam.exam_id || '';
  $('assignment-history-field').hidden = !state.examAssignments.length;
}

const emptyExamPreview = [...$('generated-exam').childNodes].map((node) => node.cloneNode(true));
$('assignment-history').addEventListener('change', () => {
  const entry = state.examAssignments.find((item) => item.exam.exam_id === $('assignment-history').value);
  if (!entry) return;
  state.generatedExam = entry;
  renderGeneratedExam(entry);
  $('exam-generation-status').textContent = 'Viewing a previously generated exam. The form is used only for new generation.';
});

function updateExamFormat() {
  const kind = $('generation-type').value;
  $('coding-language-field').hidden = kind !== 'coding_lab';
  $('exam-format-help').textContent = {
    objective: 'Four answer options with one correct answer per question.',
    theory: 'Written questions with a private model answer and marking rubric. Requires reviewer grading.',
    coding_lab: 'Programming tasks with starter code, public samples, and private tests. No code is executed here.',
    fill_in_gap: 'One blank per question, with private accepted answers for marking.',
  }[kind];
  updateCourseEditor();
}
$('generation-type').addEventListener('change', updateExamFormat);

function showAssessmentStep(step) {
  if (step === 'settings') {
    const invalid = [...$('course-stage').querySelectorAll('input, textarea')]
      .find((input) => !input.checkValidity());
    if (invalid) { invalid.reportValidity(); return; }
    if (!state.studiedCourses.length || !document.querySelector('#studied-course-list input:checked')) {
      setNotice('Load the learner’s coursework and select a course to continue.', true);
      return;
    }
  }
  const settings = step === 'settings';
  $('course-stage').hidden = settings;
  $('settings-stage').hidden = !settings;
  $('continue-to-settings').hidden = settings;
  $('back-to-courses').hidden = !settings;
  $('generate-exam').hidden = !settings;
  $('course-step').classList.toggle('is-complete', settings);
  $('course-step').querySelector('span').textContent = settings ? '✓' : '1';
  document.querySelector('.builder-panel .panel-description').textContent = settings
    ? 'Choose the length, difficulty, and learner for this exam.'
    : 'Select the coursework your learner has covered.';
  for (const id of ['course-step', 'settings-step']) {
    const active = id === (settings ? 'settings-step' : 'course-step');
    if (active) $(id).setAttribute('aria-current', 'step');
    else $(id).removeAttribute('aria-current');
  }
}
$('continue-to-settings').addEventListener('click', () => showAssessmentStep('settings'));
$('settings-step').addEventListener('click', () => showAssessmentStep('settings'));
$('course-step').addEventListener('click', () => showAssessmentStep('courses'));
$('back-to-courses').addEventListener('click', () => showAssessmentStep('courses'));
$('exam-generation-form').addEventListener('invalid', (event) => {
  if ($('course-stage').contains(event.target) && $('course-stage').hidden) showAssessmentStep('courses');
}, true);
// Enter from a course field advances the setup instead of submitting hidden settings.
$('exam-generation-form').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && event.target.tagName === 'INPUT' && !$('course-stage').hidden) {
    event.preventDefault();
    showAssessmentStep('settings');
  }
});
for (const id of ['admin-key', 'session-token', 'auth-mode']) {
  $(id).addEventListener(id === 'auth-mode' ? 'change' : 'input', () => {
    state.authRevision += 1;
    document.querySelector('.top-actions .connection-trigger').replaceChildren(
      workspaceIcon('link'), document.createTextNode('Sign in'));
    state.authenticated = false;
    document.body.classList.remove('signed-in');
    clearPrivateWorkspace();
    state.generatedExam = null;
    state.examAssignments = [];
    state.editingQuestion = null;
    $('question-editor').close();
    $('editor-fields').replaceChildren();
    $('editor-source').textContent = '';
    $('editor-error').textContent = '';
    refreshAssignmentHistory();
    $('generated-exam').replaceChildren(...emptyExamPreview.map((node) => node.cloneNode(true)));
    $('download-exam').hidden = true;
    $('draft-actions').hidden = true;
    setPill('preview-status', 'Awaiting content');
    $('preview-summary').textContent = 'Generate an exam to review its questions.';
    updateAssessmentOverview();
  });
}
showWorkspaceView();
updateAssessmentOverview();
init();

function clearPrivateWorkspace() {
  keyManager.clear();
  state.policyRequestId += 1;
  state.policyBusy = false;
  state.defaultPolicy = null;
  state.issuePolicy = null;
  $('default-policy-form').reset();
  detectionEditor.write({});
  $('default-policy-status').textContent = 'Sign in to load your organization’s rules.';
  updateDefaultPolicyControls();
  if (state.uploadUrl) URL.revokeObjectURL(state.uploadUrl);
  state.uploadUrl = null;
  state.uploadedFile = null;
  $('upload-preview').removeAttribute('src');
  $('frame-file').value = '';
  $('video-file').value = '';
  stopAnalysisLoop();
  stopCamera();
  disconnectFeed();
  warningSpeaker.cancel();
  state.session = null;
  state.events = [];
  state.studiedCourses = [];
  state.studiedCandidate = null;
  state.savedExamsOffset = 0;
  state.generationRequest = null;
  state.issuingExam = null;
  state.issuingExamBusy = false;
  $('issue-exam-dialog').close();
  $('issue-exam-form').reset();
  for (const id of ['issued-session-token', 'issued-attempt-id', 'issued-candidate-url']) $(id).value = '';
  $('issued-exam-access').hidden = true;
  for (const id of ['studied-course-list', 'saved-exams-list', 'generation-jobs-list', 'session-list', 'vlm-reviews', 'visual-proposals', 'progress-courses']) $(id).replaceChildren();
  for (const id of ['session-id', 'session-token', 'progress-candidate', 'generation-candidate-id', 'exam-search-candidate']) $(id).value = '';
  $('progress-form').reset();
  $('pdf-upload-form').reset();
  $('create-form').reset();
  $('studied-course-status').textContent = 'Choose a learner to load their coursework.';
  $('saved-exams-status').textContent = 'Sign in to load your organization’s exams.';
  $('knowledge-status').textContent = 'Connection has not been checked.';
  $('generation-jobs-status').textContent = 'Sign in to load generation requests.';
  $('prepare-question-index').hidden = true;
  $('progress-status').textContent = '';
  $('pdf-upload-status').textContent = 'Uploads must be enabled by your service administrator.';
  $('spoken-warning').textContent = '';
  $('spoken-warning').hidden = true;
  if (state.evidenceUrl) URL.revokeObjectURL(state.evidenceUrl);
  state.evidenceUrl = null;
  $('evidence-image').removeAttribute('src');
  $('evidence').hidden = true;
  renderEvents([]);
  renderSessionSummary();
  renderMetricsAndObservations({});
  showAssessmentStep('courses');
}

function signOut(message = 'You have signed out.') {
  $('admin-key').value = '';
  $('admin-key').dispatchEvent(new Event('input'));
  $('sign-in-status').textContent = message;
  if (!$('connection-dialog').open) $('connection-dialog').showModal();
}

$('sign-out').addEventListener('click', () => signOut());
$('dialog-sign-out').addEventListener('click', () => signOut());
$('connection-dialog').addEventListener('cancel', (event) => {
  if (!state.authenticated) event.preventDefault();
});
$('close-connection').addEventListener('click', () => {
  if (!state.authenticated && !$('connection-dialog').open) $('connection-dialog').showModal();
});
$('admin-key').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); $('check-access').click(); }
});
$('generation-candidate-id').addEventListener('input', () => {
  state.studiedCourses = [];
  state.studiedCandidate = null;
  $('studied-course-list').replaceChildren();
  $('studied-course-status').textContent = 'Load coursework for this learner.';
});

$('load-studied-courses').addEventListener('click', async () => {
  if (!requireExamAdmin() || !$('generation-candidate-id').reportValidity()) return;
  const candidate = $('generation-candidate-id').value.trim();
  const button = $('load-studied-courses');
  button.disabled = true;
  $('studied-course-status').textContent = 'Loading studied courses…';
  state.studiedCourses = [];
  $('studied-course-list').replaceChildren();
  try {
    const {data} = await apiRequest(`/knowledge/learners/${encodeURIComponent(candidate)}/progress`);
    if ($('generation-candidate-id').value.trim() !== candidate) return;
    state.studiedCandidate = candidate;
    state.studiedCourses = data.courses;
    for (const course of data.courses) {
      const label = document.createElement('label');
      label.className = 'course-choice';
      const check = document.createElement('input');
      check.type = 'checkbox'; check.value = course.course_id; check.checked = true;
      const text = document.createElement('span');
      const title = document.createElement('strong'); title.textContent = course.title;
      const detail = document.createElement('small'); detail.textContent = `${course.lesson_ids.length} studied lessons · ${course.course_id}`;
      text.append(title, detail); label.append(check, text); $('studied-course-list').appendChild(label);
    }
    $('studied-course-status').textContent = data.courses.length
      ? `${data.courses.length} courses available · ${data.reserved_questions} questions already reserved for this learner.`
      : 'No studied coursework recorded. Add verified lessons in Coursework first.';
  } catch (err) { $('studied-course-status').textContent = `Could not load coursework: ${err.message}`; }
  finally { button.disabled = false; }
});

function addProgressCourse(course = {course_id: '', title: '', lesson_ids: []}) {
  if ($('progress-courses').children.length >= 4) return;
  const row = document.createElement('fieldset'); row.className = 'progress-course';
  const legend = document.createElement('legend'); legend.textContent = 'Studied course';
  row.appendChild(legend);
  for (const [key, caption, value] of [['course_id', 'Course ID', course.course_id], ['title', 'Course title', course.title],
    ['lesson_ids', 'Studied lesson IDs (one per line)', course.lesson_ids.join('\n')]]) {
    const label = document.createElement('label'); label.appendChild(document.createTextNode(caption));
    const input = document.createElement(key === 'lesson_ids' ? 'textarea' : 'input');
    input.dataset.progressField = key; input.value = value; input.required = true;
    input.maxLength = key === 'lesson_ids' ? 12899 : key === 'title' ? 200 : 128;
    if (key === 'lesson_ids') input.rows = 3;
    label.appendChild(input); row.appendChild(label);
  }
  const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'text-button'; remove.textContent = 'Remove course';
  remove.addEventListener('click', () => { row.remove(); $('add-progress-course').disabled = false; });
  row.appendChild(remove); $('progress-courses').appendChild(row);
  $('add-progress-course').disabled = $('progress-courses').children.length >= 4;
}
$('add-progress-course').addEventListener('click', () => addProgressCourse());
$('progress-candidate').addEventListener('input', () => {
  $('progress-courses').replaceChildren(); $('add-progress-course').disabled = false;
  $('progress-status').textContent = 'Load existing coursework before making changes.';
});
$('load-progress').addEventListener('click', async () => {
  if (!requireExamAdmin() || !$('progress-candidate').reportValidity()) return;
  const candidate = $('progress-candidate').value.trim();
  $('load-progress').disabled = true;
  try {
    const {data} = await apiRequest(`/knowledge/learners/${encodeURIComponent(candidate)}/progress`);
    if ($('progress-candidate').value.trim() !== candidate) return;
    $('progress-courses').replaceChildren();
    data.courses.forEach(addProgressCourse);
    $('add-progress-course').disabled = data.courses.length >= 4;
    $('progress-status').textContent = data.courses.length ? 'Current studied scope loaded.' : 'No studied lessons are recorded yet.';
  } catch (err) { $('progress-status').textContent = `Could not load coursework: ${err.message}`; }
  finally { $('load-progress').disabled = false; }
});
$('progress-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!requireExamAdmin()) return;
  const candidate = $('progress-candidate').value.trim();
  const courses = [...$('progress-courses').children].map((row) => {
    const value = Object.fromEntries([...row.querySelectorAll('[data-progress-field]')].map((input) => [input.dataset.progressField, input.value.trim()]));
    value.lesson_ids = value.lesson_ids.split('\n').map((id) => id.trim()).filter(Boolean);
    return value;
  });
  const controls = [...event.target.elements]; controls.forEach((control) => { control.disabled = true; });
  $('progress-status').textContent = 'Saving studied lessons…';
  try {
    await apiRequest(`/knowledge/learners/${encodeURIComponent(candidate)}/progress`, {method: 'PUT', body: {courses}});
    $('progress-status').textContent = `Studied lessons saved for ${candidate}.`;
  } catch (err) { $('progress-status').textContent = `Could not save coursework: ${err.message}`; }
  finally { controls.forEach((control) => { control.disabled = false; }); $('add-progress-course').disabled = courses.length >= 4; }
});
$('pdf-upload-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!requireExamAdmin()) return;
  const file = $('course-pdf').files[0];
  if (!file || file.size > 2 * 1024 * 1024) { $('pdf-upload-status').textContent = 'Select a PDF of at most 2 MB.'; return; }
  const body = new FormData();
  body.append('course_id', $('pdf-course').value.trim()); body.append('lesson_id', $('pdf-lesson').value.trim());
  body.append('title', $('pdf-title').value.trim()); body.append('file', file);
  const controls = [...event.target.elements]; controls.forEach((control) => { control.disabled = true; });
  $('pdf-upload-status').textContent = 'Extracting and indexing the lesson. Keep this page open…';
  try {
    const {data} = await apiRequest('/knowledge/pdf', {method: 'POST', body});
    $('pdf-upload-status').textContent = `${data.chunks_indexed} passages indexed from ${data.pages_with_text} pages. Lesson: ${data.lesson_id}.`;
    $('course-pdf').value = '';
  } catch (err) { $('pdf-upload-status').textContent = `Could not index PDF: ${err.message}`; }
  finally { controls.forEach((control) => { control.disabled = false; }); }
});
$('check-knowledge').addEventListener('click', async () => {
  if (!requireExamAdmin()) return;
  $('check-knowledge').disabled = true;
  $('knowledge-status').textContent = 'Checking the course collection…';
  try {
    const {data: config} = await apiRequest('/knowledge/status');
    $('prepare-question-index').hidden = config.question_reuse_policy !== 'organization';
    if (!config.enabled || !config.configured) {
      $('knowledge-status').textContent = `Course connection needs configuration. ${config.missing.length ? 'Missing: ' + config.missing.join(', ') : 'Course knowledge is disabled.'}`;
      return;
    }
    await apiRequest('/knowledge/connection-check', {method: 'POST'});
    $('knowledge-status').textContent = `Connected to ${config.collection}. Repeat checks: ${config.question_reuse_policy === 'organization' ? 'all learners in this organization' : 'each learner’s own history'}. Embeddings: ${config.embedding_model} (${config.dimensions} dimensions).`;
  } catch (err) { $('knowledge-status').textContent = `Connection unavailable: ${err.message}`; }
  finally { $('check-knowledge').disabled = false; }
});
$('prepare-question-index').addEventListener('click', async () => {
  if (!requireExamAdmin()) return;
  $('prepare-question-index').disabled = true;
  $('knowledge-status').textContent = 'Preparing the question history index…';
  try {
    const {data} = await apiRequest('/knowledge/question-index/initialize', {method: 'POST'});
    $('knowledge-status').textContent = `Question history is ready in ${data.collection}. Existing questions have been indexed.`;
  } catch (error) { $('knowledge-status').textContent = `Question history needs attention: ${error.message}`; }
  finally { $('prepare-question-index').disabled = false; }
});

async function loadGenerationJobs() {
  if (!state.authenticated) return;
  $('refresh-generation-jobs').disabled = true;
  try {
    const {data} = await apiRequest('/knowledge/generation-jobs?limit=20');
    $('generation-jobs-list').replaceChildren();
    for (const job of data.items) {
      const row = document.createElement('article'); row.className = 'saved-exam-row';
      const text = document.createElement('div');
      const title = document.createElement('h3'); title.textContent = `Learner ${job.candidate_id}`;
      const detail = document.createElement('p'); detail.className = 'hint';
      detail.textContent = `${job.status.charAt(0).toUpperCase() + job.status.slice(1)} · ${new Date(job.created_at).toLocaleString()}${job.error_message ? ' · ' + job.error_message : ''}`;
      text.append(title, detail); row.append(text);
      if (job.status === 'completed') {
        const open = document.createElement('button'); open.type = 'button'; open.className = 'secondary'; open.textContent = 'Review exam';
        open.addEventListener('click', async () => {
          if (state.examBusy) return;
          open.disabled = true;
          try {
            const {data: stored} = await apiRequest(`/knowledge/exams/${encodeURIComponent(job.exam_id)}`);
            rememberExam(stored.assignment); location.hash = 'studio';
          } catch (error) { setNotice(error.message, true); }
          finally { open.disabled = false; }
        });
        row.append(open);
      }
      $('generation-jobs-list').append(row);
    }
    $('generation-jobs-status').textContent = data.items.length ? 'Latest generation requests. Refresh to update their status.' : 'No generation requests yet.';
  } catch (error) { $('generation-jobs-status').textContent = `Could not load requests: ${error.message}`; }
  finally { $('refresh-generation-jobs').disabled = false; }
}
$('refresh-generation-jobs').addEventListener('click', loadGenerationJobs);

async function loadSavedExams() {
  if (!state.authenticated) return;
  loadGenerationJobs();
  $('refresh-saved-exams').disabled = true;
  $('saved-exams-status').textContent = 'Loading saved exams…';
  const query = new URLSearchParams({limit: '20', offset: String(state.savedExamsOffset)});
  if ($('exam-search-candidate').value.trim()) query.set('candidate_id', $('exam-search-candidate').value.trim());
  try {
    const {data} = await apiRequest('/knowledge/exams?' + query);
    $('saved-exams-list').replaceChildren();
    for (const exam of data.items) {
      const row = document.createElement('article'); row.className = 'saved-exam-row';
      const text = document.createElement('div');
      const title = document.createElement('h3'); title.textContent = exam.title;
      const detail = document.createElement('p'); detail.className = 'hint';
      detail.textContent = `${exam.candidate_id} · ${examTypeLabel(exam.exam_type)} · ${exam.question_count} questions · ${exam.duration_minutes} min · ${new Date(exam.created_at).toLocaleDateString()}`;
      text.append(title, detail);
      const open = document.createElement('button'); open.type = 'button'; open.className = 'secondary'; open.textContent = 'Review exam';
      open.addEventListener('click', async () => {
        if (state.examBusy) return;
        open.disabled = true;
        try {
          const {data: stored} = await apiRequest(`/knowledge/exams/${encodeURIComponent(exam.exam_id)}`);
          rememberExam(stored.assignment);
          location.hash = 'studio';
          $('exam-generation-status').textContent = 'Viewing a saved exam. Changes in the editor are review drafts; the saved original is retained.';
          for (const source of stored.sources) {
            const line = document.createElement('p'); line.className = 'hint';
            line.textContent = `${source.question_id.toUpperCase()}: ${source.course_id} / ${source.lesson_id}${source.page ? ' · page ' + source.page : ''} · source ${source.chunk_id}`;
            $('generated-exam').querySelector('.private-answers').appendChild(line);
          }
        } catch (err) { setNotice(`Could not open exam: ${err.message}`, true); }
        finally { open.disabled = false; }
      });
      const actions = document.createElement('div'); actions.className = 'button-row';
      const issue = document.createElement('button'); issue.type = 'button'; issue.className = 'primary'; issue.textContent = 'Issue exam';
      issue.addEventListener('click', async () => {
        if (!requireExamAdmin()) return;
        state.issuingExam = exam;
        $('issue-exam-form').reset(); $('issue-exam-form').hidden = false;
        $('issued-exam-access').hidden = true;
        for (const id of ['issued-session-token', 'issued-attempt-id', 'issued-candidate-url']) $(id).value = '';
        $('issue-exam-status').textContent = '';
        state.issuePolicy = null;
        $('issue-policy-fields').disabled = true;
        $('issue-policy-status').textContent = 'Loading default rules…';
        $('issue-exam-form').querySelector('[type="submit"]').disabled = true;
        $('issue-exam-summary').textContent = `${exam.title} · Learner ${exam.candidate_id} · ${exam.duration_minutes} minutes`;
        $('issue-exam-dialog').showModal();
        try {
          const {data} = await apiRequest('/exam-attempts/default-policy');
          if (state.issuingExam !== exam || !$('issue-exam-dialog').open) return;
          state.issuePolicy = data;
          writePolicy('issue', data.policy);
          $('issue-policy-status').textContent = 'Organization defaults';
          $('issue-exam-form').querySelector('[type="submit"]').disabled = false;
        } catch (error) {
          if (state.issuingExam === exam) $('issue-policy-status').textContent = `Could not load rules: ${error.message}. Reopen this dialog to retry.`;
        }
      });
      actions.append(open, issue);
      row.append(text, actions); $('saved-exams-list').appendChild(row);
    }
    $('saved-exams-status').textContent = data.items.length ? `Showing ${state.savedExamsOffset + 1}–${state.savedExamsOffset + data.items.length} exams.` : 'No saved exams found. Generate an exam from studied coursework to begin.';
    $('saved-exams-prev').disabled = state.savedExamsOffset === 0;
    $('saved-exams-next').disabled = !data.has_more;
  } catch (err) { $('saved-exams-status').textContent = `Could not load exams: ${err.message}`; }
  finally { $('refresh-saved-exams').disabled = false; }
}
$('refresh-saved-exams').addEventListener('click', loadSavedExams);
$('exam-search-form').addEventListener('submit', (event) => { event.preventDefault(); state.savedExamsOffset = 0; loadSavedExams(); });
$('saved-exams-prev').addEventListener('click', () => { state.savedExamsOffset = Math.max(0, state.savedExamsOffset - 20); loadSavedExams(); });
$('saved-exams-next').addEventListener('click', () => { state.savedExamsOffset += 20; loadSavedExams(); });
$('connection-dialog').showModal();

function clearIssuedAccess() {
  for (const id of ['issued-session-token', 'issued-attempt-id', 'issued-candidate-url']) $(id).value = '';
  state.issuingExam = null;
  state.issuePolicy = null;
}
$('close-issue-exam').addEventListener('click', () => { clearIssuedAccess(); $('issue-exam-dialog').close(); });
$('issue-exam-dialog').addEventListener('close', clearIssuedAccess);
$('issue-exam-dialog').addEventListener('cancel', event => {
  if (state.issuingExamBusy) event.preventDefault();
  else clearIssuedAccess();
});
$('issue-exam-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!state.issuingExam || !state.issuePolicy || state.issuingExamBusy || !requireExamAdmin()) return;
  const inheritedPolicy = $('issue-use-defaults').checked;
  state.issuingExamBusy = true;
  $('close-issue-exam').disabled = true;
  const controls = [...event.target.elements]; controls.forEach(control => { control.disabled = true; });
  $('issue-exam-status').textContent = 'Issuing examination access…';
  try {
    const {data} = await apiRequest('/exam-attempts', {method: 'POST', body: {
      exam_id: state.issuingExam.exam_id, candidate_name: $('issue-candidate-name').value.trim(),
      privacy_notice_version: $('issue-privacy-notice').value.trim(), lawful_basis_reference: $('issue-lawful-reference').value.trim(),
      ...(inheritedPolicy ? {default_policy_version: state.issuePolicy.version} : {policy: readPolicy('issue')}),
    }});
    $('issued-candidate-url').value = new URL(data.candidate_url, location.origin).href;
    $('issued-attempt-id').value = data.attempt_id; $('issued-session-token').value = data.session_token;
    $('issue-exam-form').hidden = true; $('issued-exam-access').hidden = false;
    $('issue-exam-status').textContent = 'Access issued. Copy these credentials now; the access token is not stored in this page after the dialog closes.';
  } catch (error) { $('issue-exam-status').textContent = `Could not issue exam: ${error.message}`; }
  finally {
    state.issuingExamBusy = false;
    $('close-issue-exam').disabled = false;
    controls.forEach(control => { control.disabled = false; });
    $('issue-policy-fields').disabled = $('issue-use-defaults').checked || !state.issuePolicy;
  }
});
$('copy-issued-access').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(`Candidate page: ${$('issued-candidate-url').value}\nAttempt ID: ${$('issued-attempt-id').value}\nAccess token: ${$('issued-session-token').value}`);
    $('issue-exam-status').textContent = 'Access details copied. Deliver them only to the assigned learner.';
  } catch { $('issue-exam-status').textContent = 'Clipboard access unavailable. Select and copy the fields manually.'; }
});
