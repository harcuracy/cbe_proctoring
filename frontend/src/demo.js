import {analyzeFrame, createWarningSpeaker} from './lib/api-client.mjs';

const $ = id => document.getElementById(id);
const warningSpeaker = createWarningSpeaker();
const storageKey = 'assessly-local-demo-v1';
let attempt, token, answers = {}, editVersion = 0, savedVersion = 0;
let stream, frameTimer, pollTimer, clockTimer, saveTimer, saving;
let busy = false, finishing = false, conflict = false, remainingAtSync = 0, syncedAt = 0, retryAt = 0;

function notice(text = '', error = false) {
  $('demo-notice').textContent = text;
  $('demo-notice').hidden = !text;
  $('demo-notice').className = error ? 'notice error' : 'notice';
}

async function request(path, options = {}) {
  const headers = token ? {'X-Session-Token': token} : {};
  let body = options.body;
  if (body && !(body instanceof FormData)) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
  const response = await fetch(path, {...options, headers: {...headers, ...options.headers}, body, cache: 'no-store'});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return {data};
}

function isActive() { return attempt?.status === 'active'; }
function remaining() { return Math.max(0, remainingAtSync - (performance.now() - syncedAt)); }
function lockAnswers(lock) { $('demo-answer-form').querySelectorAll('input, button').forEach(control => { control.disabled = lock; }); }

function progress() {
  $('demo-progress').textContent = `${Object.keys(answers).length} of ${attempt.exam.questions.length} answered`;
}

function renderQuestions() {
  const box = $('demo-questions');
  box.replaceChildren();
  attempt.exam.questions.forEach((question, index) => {
    const fieldset = document.createElement('fieldset');
    fieldset.className = 'demo-question';
    fieldset.dataset.questionId = question.question_id;
    const legend = document.createElement('legend');
    legend.textContent = `${String(index + 1).padStart(2, '0')}. ${question.question}`;
    fieldset.appendChild(legend);
    question.options.forEach((option, optionIndex) => {
      const label = document.createElement('label');
      label.className = 'demo-choice';
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = question.question_id;
      radio.value = optionIndex;
      radio.checked = answers[question.question_id] === optionIndex;
      radio.addEventListener('change', () => {
        if (!isActive() || !remaining()) return;
        answers[question.question_id] = optionIndex;
        editVersion += 1;
        progress();
        $('demo-save-status').textContent = 'Saving answers…';
        clearTimeout(saveTimer);
        saveTimer = setTimeout(() => { void saveAnswers(); }, 400);
      });
      const text = document.createElement('span');
      text.textContent = `${String.fromCharCode(65 + optionIndex)}. ${option}`;
      label.append(radio, text);
      fieldset.appendChild(label);
    });
    box.appendChild(fieldset);
  });
  progress();
}

function stopCamera() {
  clearTimeout(frameTimer);
  if (stream) stream.getTracks().forEach(track => track.stop());
  stream = null;
  $('demo-camera').srcObject = null;
  $('demo-camera').hidden = true;
  $('demo-camera-placeholder').hidden = false;
}

function stopRuntime() {
  warningSpeaker.cancel();
  clearTimeout(frameTimer);
  clearTimeout(pollTimer);
  clearTimeout(saveTimer);
  clearInterval(clockTimer);
  stopCamera();
  $('demo-resume-camera').hidden = true;
}

function showResult() {
  stopRuntime();
  lockAnswers(true);
  $('demo-clock').textContent = attempt.status === 'timed_out' ? '00:00' : $('demo-clock').textContent;
  $('demo-attempt-status').textContent = attempt.status === 'timed_out' ? 'Time is up' : 'Exam ended';
  $('demo-attempt-status').className = 'pill';
  $('demo-save-status').textContent = 'Saved on the backend. Answers are now locked.';
  $('demo-submit').hidden = true;
  $('demo-camera-placeholder').textContent = 'Camera stopped';
  $('demo-monitor-status').textContent = 'Proctoring session ended.';
  $('demo-result').hidden = false;
  $('result-title').textContent = attempt.status === 'timed_out' ? 'Time is up — here is your result' : 'Your demo result';
  $('demo-score').textContent = `${attempt.result.score} / ${attempt.result.total_points}`;
  $('demo-result-detail').textContent = `${Object.keys(attempt.answers).length} of 5 questions answered. ${attempt.status === 'timed_out' ? 'The deadline was reached; only answers saved before it were marked.' : 'Your answers were submitted successfully.'}`;
  $('demo-ended-proctoring').textContent = 'Exam closed. Camera capture and frame analysis have stopped.';
  for (const question of attempt.exam.questions) {
    const fieldset = [...document.querySelectorAll('.demo-question')].find(field => field.dataset.questionId === question.question_id);
    fieldset.querySelector('.demo-marking')?.remove();
    const marking = document.createElement('p');
    marking.className = 'demo-marking';
    const correct = attempt.result.correct_answers[question.question_id];
    const outcome = attempt.answers[question.question_id] === undefined ? 'Unanswered' : attempt.answers[question.question_id] === correct ? 'Correct' : 'Incorrect';
    marking.textContent = `${outcome}. Correct answer: ${String.fromCharCode(65 + correct)}. ${attempt.result.explanations[question.question_id]}`;
    fieldset.appendChild(marking);
  }
}

function applyState(data, replaceAnswers = false) {
  if (attempt && data.answer_revision < attempt.answer_revision) return;
  attempt = data;
  remainingAtSync = Math.max(0, Date.parse(data.deadline) - Date.parse(data.server_time));
  syncedAt = performance.now();
  if (replaceAnswers || !isActive()) { answers = {...data.answers}; renderQuestions(); }
  $('demo-setup').hidden = true;
  $('demo-attempt').hidden = false;
  $('demo-session-reference').textContent = `Demo session #${data.session_id}`;
  $('demo-deadline').textContent = `Ends at ${new Date(data.deadline).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit', second:'2-digit'})}`;
  if (!isActive()) showResult();
  else { lockAnswers(conflict || finishing || !remaining()); updateClock(); }
}

async function saveAnswers() {
  if (saving) return saving;
  if (!isActive() || conflict || savedVersion === editVersion || !remaining()) return;
  const version = editVersion;
  const snapshot = {...answers};
  saving = (async () => {
    try {
      const {data} = await request(`/demo-exams/${attempt.session_id}/answers`, {method:'PUT', body:{answers:snapshot, answer_revision:attempt.answer_revision}});
      savedVersion = version;
      applyState(data);
      $('demo-save-status').textContent = savedVersion === editVersion ? 'All answers saved.' : 'Saving your latest changes…';
    } catch (error) {
      if (error.status === 409) { conflict = true; lockAnswers(true); }
      $('demo-save-status').textContent = 'Answers are not saved yet. Keep this page open and retry.';
      notice(error.message, true);
    } finally {
      saving = null;
      if (isActive() && !conflict && savedVersion !== editVersion && remaining()) saveTimer = setTimeout(() => { void saveAnswers(); }, 3000);
    }
  })();
  return saving;
}

function updateClock() {
  if (!isActive()) return;
  const seconds = Math.ceil(remaining() / 1000);
  $('demo-clock').textContent = `${String(Math.floor(seconds / 60)).padStart(2,'0')}:${String(seconds % 60).padStart(2,'0')}`;
  $('demo-clock').classList.toggle('urgent', seconds <= 30);
  if (!seconds) {
    lockAnswers(true);
    stopCamera();
    if (!finishing && performance.now() >= retryAt) void finish(true);
  }
}

async function finish(expired = false) {
  if (finishing || !isActive() || conflict && !expired) return;
  finishing = true;
  clearTimeout(saveTimer);
  lockAnswers(true);
  $('demo-save-status').textContent = expired ? 'Time is up. Confirming the saved result…' : 'Submitting your answers…';
  try {
    await saving;
    if (!isActive()) return;
    if (conflict && !expired) return;
    const path = `/demo-exams/${attempt.session_id}`;
    const {data} = expired ? await request(path) : await request(`${path}/submit`, {method:'POST', body:{answers:{...answers}, answer_revision:attempt.answer_revision}});
    applyState(data);
    notice('');
  } catch (error) {
    notice(`${error.message} ${expired ? 'The exam is locked. Reconnect to confirm your saved result.' : 'Your exam has not been confirmed as submitted. Please retry.'}`, true);
    retryAt = performance.now() + 3000;
  } finally {
    finishing = false;
    lockAnswers(conflict || !isActive() || !remaining());
  }
}

async function enableCamera() {
  const media = await navigator.mediaDevices.getUserMedia({video:{width:{ideal:640},height:{ideal:480}}, audio:false});
  stream = media;
  const video = $('demo-camera');
  video.srcObject = media;
  video.hidden = false;
  $('demo-camera-placeholder').hidden = true;
  await video.play();
  $('demo-resume-camera').hidden = true;
  media.getVideoTracks()[0].addEventListener('ended', () => {
    if (!isActive()) return;
    $('demo-monitor-status').textContent = 'Camera disconnected. The exam timer continues.';
    $('demo-resume-camera').hidden = false;
  });
}

async function analyzeCamera() {
  if (!isActive() || !stream || !remaining()) return;
  try {
    const video = $('demo-camera');
    if (video.readyState < 2) throw new Error('Waiting for the camera picture.');
    const canvas = document.createElement('canvas');
    canvas.width = 480; canvas.height = 360;
    canvas.getContext('2d').drawImage(video,0,0,480,360);
    const frame = await new Promise(resolve => canvas.toBlob(resolve,'image/jpeg',.72));
    if (!frame || !isActive() || !stream || !remaining()) return;
    const {data} = await analyzeFrame(request, `/sessions/${attempt.session_id}`, frame);
    if (!isActive() || !stream) return;
    $('demo-monitor-status').textContent = `Camera monitoring active · checked ${new Date().toLocaleTimeString()}`;
    $('demo-observation').textContent = data.spoken_warning || `${data.face_count} ${data.face_count === 1 ? 'face' : 'faces'} detected. Identity is not enrolled in this demo.`;
    if (isActive() && data.spoken_warning) warningSpeaker.speak(data);
  } catch (error) {
    if (isActive() && remaining()) $('demo-monitor-status').textContent = `Camera check needs attention: ${error.message}`;
  } finally {
    if (isActive() && stream && remaining()) frameTimer = setTimeout(() => { void analyzeCamera(); },700);
  }
}

async function poll() {
  if (!isActive()) return;
  try {
    const {data} = await request(`/demo-exams/${attempt.session_id}`);
    applyState(data);
    if (isActive() && savedVersion !== editVersion) void saveAnswers();
  } catch (error) { notice(`Connection interrupted: ${error.message}. The backend deadline still applies.`, true); }
  if (isActive()) pollTimer = setTimeout(() => { void poll(); },10000);
}

function startRuntime() {
  clockTimer = setInterval(updateClock,250);
  pollTimer = setTimeout(() => { void poll(); },10000);
  if (attempt.monitoring_mode === 'camera') {
    if (stream) void analyzeCamera();
    else {
      $('demo-camera-placeholder').textContent = 'Resume your camera';
      $('demo-monitor-status').textContent = 'Camera paused after reload. Resume it to continue monitoring; the timer is still running.';
      $('demo-resume-camera').hidden = false;
    }
  } else {
    $('demo-camera-placeholder').textContent = 'Practice mode';
    $('demo-monitor-status').textContent = 'Camera monitoring is off for this practice attempt.';
  }
}

$('demo-start-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || isActive()) return;
  busy = true;
  $('demo-start').disabled = true;
  const monitoring_mode = document.querySelector('input[name="monitoring"]:checked').value;
  try {
    notice(monitoring_mode === 'camera' ? 'Allow camera access to start your proctored demo.' : 'Starting your practice demo…');
    if (monitoring_mode === 'camera') await enableCamera();
    const {data} = await request('/demo-exams', {method:'POST', body:{duration_minutes:Number($('demo-duration').value), monitoring_mode}});
    token = data.session_token;
    delete data.session_token;
    editVersion = savedVersion = 0;
    applyState(data,true);
    try { sessionStorage.setItem(storageKey,JSON.stringify({sessionId:data.session_id,token})); }
    catch { notice('Browser storage is blocked. Keep this page open; refreshing cannot restore your demo.',true); }
    startRuntime();
    if (!$('demo-notice').textContent.includes('storage')) notice('');
  } catch (error) {
    stopCamera();
    notice(`${error.message} ${monitoring_mode === 'camera' ? 'Allow your camera, or choose practice without camera.' : 'Check that local demo exams are enabled on the backend.'}`,true);
  } finally { busy = false; $('demo-start').disabled = false; }
});
$('demo-answer-form').addEventListener('submit', event => { event.preventDefault(); void finish(); });
$('demo-resume-camera').addEventListener('click', async () => {
  if (!isActive() || !remaining()) return;
  $('demo-resume-camera').disabled = true;
  try { stopCamera(); await enableCamera(); void analyzeCamera(); notice(''); }
  catch (error) { notice(`Camera could not resume: ${error.message}`,true); }
  finally { $('demo-resume-camera').disabled = false; }
});
$('demo-again').addEventListener('click', () => {
  stopRuntime();
  attempt = null; token = null;
  answers = {}; editVersion = savedVersion = 0; conflict = false;
  try { sessionStorage.removeItem(storageKey); } catch {}
  $('demo-attempt').hidden = $('demo-result').hidden = true;
  $('demo-setup').hidden = false;
  $('demo-submit').hidden = false;
  $('demo-observation').textContent = '';
  $('demo-clock').classList.remove('urgent');
  $('demo-attempt-status').textContent = 'Exam in progress';
  $('demo-attempt-status').className = 'pill live';
  notice('');
  window.scrollTo({top:0});
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden && isActive() && remaining() && attempt.monitoring_mode === 'camera') {
    void request(`/sessions/${attempt.session_id}/violation`,{method:'POST',body:{violation_type:'tab_switch'}}).catch(() => {});
  }
});
window.addEventListener('pagehide',stopRuntime);

async function restore() {
  busy = true;
  $('demo-start').disabled = true;
  try {
    const stored = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
    if (!stored?.sessionId || !stored.token) return;
    token = stored.token;
    const {data} = await request(`/demo-exams/${stored.sessionId}`);
    applyState(data,true);
    if (isActive()) startRuntime();
  } catch (error) {
    notice(`Could not restore the demo: ${error.message}. Retry by reloading; starting a new demo creates a separate attempt.`,true);
  } finally { busy = false; $('demo-start').disabled = false; }
}
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
void restore();
