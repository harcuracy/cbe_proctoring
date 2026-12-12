// Small, browser-independent helpers. No credentials are persisted or put in URLs.
export function authHeaders(mode, adminKey, sessionToken) {
  if (mode === 'anonymous') return {};
  const value = (mode === 'admin' ? adminKey : sessionToken).trim();
  if (!value) throw new Error(mode === 'admin' ? 'Enter your admin key first.' : 'Enter the selected session token first.');
  return {[mode === 'admin' ? 'X-API-Key' : 'X-Session-Token']: value};
}

export function redact(value) {
  if (Array.isArray(value)) return value.map(redact);
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, /token|api.?key|challenge/i.test(key) ? '[redacted]' : redact(item)]));
  return value;
}

export function mergeSession(current, update) {
  if (!update || !Number.isInteger(update.session_id) || !Number.isInteger(update.state_version)) return current;
  if (current && current.session_id === update.session_id && current.state_version > update.state_version) return current;
  const {session_token, ...safe} = update;
  return current?.session_id === update.session_id ? {...current, ...safe} : safe;
}

export function sessionPath(id) {
  if (!/^\d+$/.test(String(id)) || Number(id) < 1 || !Number.isSafeInteger(Number(id))) throw new Error('Select a valid session ID first.');
  return `/sessions/${Number(id)}`;
}

const draftFormat = 'assessly-cbe-draft';
const draftIterations = 210000;
const draftLimit = 512 * 1024;
const draftContext = new TextEncoder().encode(`${draftFormat}:1`);

function base64(bytes) {
  let value = '';
  for (let offset = 0; offset < bytes.length; offset += 8192) {
    value += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
  }
  return btoa(value);
}

function unbase64(value, min, max) {
  if (typeof value !== 'string' || value.length > Math.ceil(max / 3) * 4 ||
      !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(value)) {
    throw new Error('Invalid private draft file.');
  }
  const raw = atob(value);
  if (raw.length < min || raw.length > max || btoa(raw) !== value) throw new Error('Invalid private draft file.');
  return Uint8Array.from(raw, (letter) => letter.charCodeAt(0));
}

async function draftKey(adminKey, salt) {
  if (!adminKey.trim()) throw new Error('Connect with your admin key first.');
  if (!globalThis.crypto?.subtle) throw new Error('Private drafts require localhost or a secure HTTPS connection.');
  const material = await crypto.subtle.importKey('raw', new TextEncoder().encode(adminKey.trim()), 'PBKDF2', false, ['deriveKey']);
  return crypto.subtle.deriveKey({name: 'PBKDF2', hash: 'SHA-256', salt, iterations: draftIterations}, material,
    {name: 'AES-GCM', length: 256}, false, ['encrypt', 'decrypt']);
}

export async function encryptExamDraft(draft, adminKey) {
  const plain = new TextEncoder().encode(JSON.stringify(draft));
  if (plain.length > draftLimit) throw new Error('Keep the private draft within 512 KB.');
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const key = await draftKey(adminKey, salt);
  const encrypted = await crypto.subtle.encrypt({name: 'AES-GCM', iv, additionalData: draftContext}, key, plain);
  return JSON.stringify({format: draftFormat, version: 1, iterations: draftIterations,
    salt: base64(salt), iv: base64(iv), ciphertext: base64(new Uint8Array(encrypted))});
}

export async function decryptExamDraft(fileText, adminKey) {
  if (typeof fileText !== 'string' || fileText.length > 1024 * 1024) throw new Error('Private draft files must be under 1 MB.');
  let envelope;
  try { envelope = JSON.parse(fileText); } catch { throw new Error('Invalid private draft file.'); }
  if (!envelope || envelope.format !== draftFormat || envelope.version !== 1 || envelope.iterations !== draftIterations) {
    throw new Error('This is not a supported private CBE draft.');
  }
  const salt = unbase64(envelope.salt, 16, 16);
  const iv = unbase64(envelope.iv, 12, 12);
  const ciphertext = unbase64(envelope.ciphertext, 16, draftLimit + 16);
  const key = await draftKey(adminKey, salt);
  try {
    const plain = await crypto.subtle.decrypt({name: 'AES-GCM', iv, additionalData: draftContext}, key, ciphertext);
    return JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(plain));
  } catch {
    throw new Error('Could not open this draft. Use the same admin key it was saved with and an unchanged file.');
  }
}

const pendingFrameChallenges = new Map();

export function clearFrameChallenge(path) {
  if (path === undefined) pendingFrameChallenges.clear();
  else pendingFrameChallenges.delete(path);
}

export async function analyzeFrame(request, path, frame) {
  const upload = async (challenge) => {
    const body = new FormData();
    body.append('frame', frame, 'test-frame.jpg');
    return request(`${path}/analyze-frame`, {method: 'POST', body, headers: {'X-Frame-Challenge': challenge}});
  };
  const cached = pendingFrameChallenges.get(path);
  pendingFrameChallenges.delete(path);
  let result;
  if (cached && cached.expiresAt - Date.now() > 2000) {
    try {
      result = await upload(cached.challenge);
    } catch (err) {
      if (err?.status !== 409) throw err;
      const {data} = await request(`${path}/frame-challenge`, {method: 'POST'});
      result = await upload(data.challenge);
    }
  } else {
    // Each upload gets a new challenge. Mutations are never automatically retried.
    const {data} = await request(`${path}/frame-challenge`, {method: 'POST'});
    result = await upload(data.challenge);
  }
  const next = result?.data?.next_frame_challenge;
  if (next) {
    const parsed = Date.parse(result.data.next_frame_challenge_expires_at || '');
    const expiresAt = Number.isFinite(parsed) ? parsed : Date.now() + 25000;
    if (pendingFrameChallenges.size >= 32) {
      pendingFrameChallenges.delete(pendingFrameChallenges.keys().next().value);
    }
    pendingFrameChallenges.set(path, {challenge: next, expiresAt});
  }
  return result;
}

// Browser speech only; no provider key or external audio API is involved.
export function createWarningSpeaker({synthesis = globalThis.speechSynthesis, Utterance = globalThis.SpeechSynthesisUtterance, now = () => Date.now()} = {}) {
  const lastPlayed = new Map();
  return {
    supported: Boolean(synthesis && Utterance),
    cancel() { synthesis?.cancel(); },
    speak(data, preview = false) {
      if (!synthesis || !Utterance || !data?.spoken_warning) return false;
      const key = data.session_id;
      const timestamp = now();
      const cooldown = Math.max(15, Number(data.spoken_warning_cooldown_seconds) || 60) * 1000;
      if (!preview && lastPlayed.has(key) && timestamp - lastPlayed.get(key) < cooldown) return false;
      const utterance = new Utterance(data.spoken_warning);
      utterance.lang = 'en-NG';
      utterance.rate = 0.95;
      synthesis.cancel();
      synthesis.speak(utterance);
      if (!preview) {
        lastPlayed.set(key, timestamp);
        if (lastPlayed.size > 32) lastPlayed.delete(lastPlayed.keys().next().value);
      }
      return true;
    },
  };
}

export const endpoints = [
  ['GET', '/exams/generation-status', 'Check text exam generation configuration. Admin only.'],
  ['POST', '/exams/validate-draft', 'Validate a complete private exam draft after edits. Admin only. No AI call, storage or publication. Supply candidate_id, exam and answer_key.'],
  ['POST', '/exams/generate', 'Generate a learner-specific exam. exam_type: objective, theory, coding_lab or fill_in_gap. Admin only. Keep answer_key on the platform backend; send only exam to its assigned learner.', {candidate_id:'synthetic-test', completed_courses:[{course_id:'python-intro', title:'Introduction to Python', content:'A Python list is an ordered, mutable collection. Lists can contain duplicate values. List indexes start at zero.'}], question_count:1, difficulty:'easy', duration_minutes:15, exam_type:'objective', coding_language:'python'}],
  ['GET', '/health/live', 'Liveness probe. Public.'],
  ['GET', '/health/ready', 'Checks database, evidence storage and event broker. Public.'],
  ['GET', '/capabilities', 'AI limitations and decision mode. Public.'],
  ['GET', '/vlm/status', 'Check VLM provider setup and organization queue counts. Admin only; no keys are returned.'],
  ['GET', '/metrics', 'Prometheus metrics. Admin only.'],
  ['GET', '/sessions', 'List organization sessions. Admin only. Optional query: limit, offset, status.', null, 'limit=20&offset=0'],
  ['POST', '/sessions', 'Create a synthetic test session. Admin only.', {candidate_id:'synthetic-test', candidate_name:'Test candidate', external_exam_id:'engineering-test', privacy_notice_version:'engineering-test-only', lawful_basis_reference:'synthetic-test-no-real-candidate'}],
  ['GET', '/sessions/scoring-config', 'Read organization scoring defaults. Admin only.'],
  ['PUT', '/sessions/scoring-config', 'Change organization defaults; session overrides take precedence. Admin only.', {tab_switch_points:5}],
  ['POST', '/sessions/check-heartbeats', 'Check all active organization sessions for camera gaps. Admin only. May add events.', null, 'timeout_seconds=15'],
  ['GET', '/sessions/{session_id}', 'Read selected session state. Admin or scoped candidate.'],
  ['GET', '/sessions/{session_id}/scoring-config', 'Read effective selected-session rules, including movement reminders. Admin only.'],
  ['PUT', '/sessions/{session_id}/scoring-config', 'Change selected session scoring. Admin only.', {tab_switch_points:5}],
  ['POST', '/sessions/{session_id}/end', 'End selected session. Admin only.'],
  ['POST', '/sessions/{session_id}/enroll-face', 'Enroll selected image after your identity review. Admin only. Use the review reference field in Camera & detection.', 'multipart'],
  ['POST', '/sessions/{session_id}/reset-identity', 'Clear identity reference so it can be enrolled again. Admin only.', {reason:'Reset synthetic test identity'}],
  ['POST', '/sessions/{session_id}/rotate-token', 'Replace token; existing candidate connections and old token stop working. Admin only.'],
  ['POST', '/sessions/{session_id}/frame-challenge', 'Request a single-use frame challenge. Admin or scoped candidate.'],
  ['POST', '/sessions/{session_id}/analyze-frame', 'Analyze selected image. A fresh challenge is obtained automatically. Admin or scoped candidate.', 'multipart'],
  ['POST', '/sessions/{session_id}/violation', 'Simulate an untrusted browser telemetry report.', {violation_type:'tab_switch'}],
  ['POST', '/sessions/{session_id}/manual-offense', 'Add a reviewer observation. Admin only.', {event_type:'manual_admin_flag', description:'Synthetic test observation', points:7}],
  ['GET', '/sessions/{session_id}/events', 'Read event page. Admin or scoped candidate.', null, 'limit=100&offset=0'],
  ['PATCH', '/sessions/{session_id}/events/{event_id}', 'Adjust event points. Does not automatically reopen a session. Admin only.', {points:0, reason:'Dismiss synthetic test observation'}],
  ['GET', '/sessions/{session_id}/events/{event_id}/snapshot', 'Fetch encrypted evidence as an authenticated, decrypted image.'],
  ['POST', '/sessions/{session_id}/review', 'Apply a human decision. Admin only.', {decision:'clear', reason:'Reviewed synthetic test session'}],
  ['GET', '/sessions/{session_id}/audit', 'Read administrator audit page. Admin only.', null, 'limit=100&offset=0'],
  ['GET', '/sessions/{session_id}/vlm-reviews', 'List advisory VLM reviews and supporting frame links. Admin only.', null, 'limit=20&offset=0'],
  ['POST', '/sessions/{session_id}/vlm-reviews', 'Queue verification of pending proposal images or a context review of three recent frames. Provider must be enabled. Admin only.'],
  ['GET', '/sessions/{session_id}/visual-proposals', 'Read pending/supported/rejected visual proposals. Only accepted signals enter the scored event log. Admin only.', null, 'limit=50&offset=0'],
  ['POST', '/sessions/{session_id}/visual-proposals/{proposal_id}/review', 'Explicit human acceptance/rejection with an audit reason. Admin only.', {decision:'reject', reason:'Reviewed the original evidence and exam policy'}],
  ['GET', '/sessions/{session_id}/visual-proposals/{proposal_id}/snapshot', 'Retrieve original proposal evidence. Admin only.'],
  ['DELETE', '/sessions/{session_id}', 'Permanently delete selected session and evidence; minimal audit remains. Admin only.', null, 'reason=Delete%20synthetic%20test%20session'],
];
