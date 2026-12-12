import {gatherIce} from './lib/second-camera.mjs';

const $ = id => document.getElementById(id);
const storageKey = 'floor9-phone-camera-v1';
let access, media, peer, frameTimer, statusTimer, stopped = true, busy = false, nextChallenge = null;
function message(text) { $('phone-camera-status').textContent = text; }
function secret() { return btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', ''); }
function base(suffix = '') { return `/second-cameras/${access.pairId}${suffix}`; }
async function request(suffix, {body, method = 'GET', headers = {}} = {}) {
  if (access.cameraToken) headers = {...headers, 'X-Camera-Token': access.cameraToken};
  if (body && !(body instanceof FormData)) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
  const response = await fetch(base(suffix), {method, headers, body, cache: 'no-store', signal: AbortSignal.timeout(12000)});
  const data = await response.json();
  if (!response.ok) { const error = new Error(typeof data.detail === 'string' ? data.detail : 'Camera connection failed.'); error.status = response.status; throw error; }
  return data;
}
async function frame() {
  if (stopped) return;
  try {
    const video = $('phone-camera');
    if (document.visibilityState !== 'visible' || video.readyState < 2 || !media?.getVideoTracks().some(t => t.readyState === 'live' && !t.muted)) throw new Error('Keep this page open with the camera available.');
    const canvas = document.createElement('canvas');
    const scale = Math.min(1, 480 / Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.max(1, Math.round(video.videoWidth * scale)); canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', .7));
    if (!blob) throw new Error('Unable to capture a camera image.');
    const upload = async (value) => {
      const body = new FormData(); body.append('frame', blob, 'phone.jpg');
      return request('/frame', {method: 'POST', body, headers: {'X-Camera-Challenge': value}});
    };
    const cached = nextChallenge;
    nextChallenge = null;
    let result;
    if (cached) {
      try {
        result = await upload(cached);
      } catch (err) {
        if (err?.status !== 409) throw err;
        const {challenge} = await request('/challenge', {method: 'POST'});
        result = await upload(challenge);
      }
    } else {
      const {challenge} = await request('/challenge', {method: 'POST'});
      result = await upload(challenge);
    }
    if (result?.next_challenge) nextChallenge = result.next_challenge;
  } catch (error) {
    if ([401, 404, 409].includes(error.status)) { await stop(false); message(error.message); return; }
    message(error.message + ' Reconnecting…');
  }
  if (!stopped) frameTimer = setTimeout(frame, 2500);
}
async function poll() {
  if (stopped) return;
  try {
    const state = await request('');
    if (state.answer && peer && !peer.currentRemoteDescription) await peer.setRemoteDescription(state.answer);
    message(state.confirmed ? 'Camera connected. Keep this page open until your examination ends.' : 'Camera connected. Confirm the picture on your laptop.');
  } catch (error) {
    if ([401, 404, 409].includes(error.status)) { await stop(false); message('Camera access ended. ' + error.message); return; }
    message('Connection interrupted. Keep this page open while reconnecting.');
  }
  if (!stopped) statusTimer = setTimeout(poll, 2000);
}
async function stop(revoke = true) {
  stopped = true; nextChallenge = null; clearTimeout(frameTimer); clearTimeout(statusTimer);
  peer?.close(); peer = null; media?.getTracks().forEach(track => track.stop()); media = null;
  $('phone-camera').srcObject = null; $('disconnect-phone').disabled = true;
  if (revoke && access?.cameraToken) {
    try { await fetch(base('/disconnect'), {method: 'POST', headers: {'X-Camera-Token': access.cameraToken}, keepalive: true}); } catch { /* Server freshness checks lock a disconnected camera. */ }
  }
  sessionStorage.removeItem(storageKey); $('connect-phone').disabled = true;
}
$('connect-phone').addEventListener('click', async () => {
  if (busy) return; busy = true; $('connect-phone').disabled = true;
  try {
    if (!isSecureContext || !navigator.mediaDevices?.getUserMedia) throw new Error('Open this page over HTTPS in your phone browser.');
    if (!access) throw new Error('Scan a new QR code on your laptop.');
    if (!access.cameraToken) {
      const claimed = await request('/claim', {method: 'POST', body: {code: access.code, claim_id: access.claimId}});
      access = {pairId: access.pairId, cameraToken: claimed.camera_token, iceServers: claimed.ice_servers, title: claimed.exam_title};
      sessionStorage.setItem(storageKey, JSON.stringify(access));
    }
    $('phone-exam-title').textContent = access.title;
    media = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}, width: {ideal: 640}, height: {ideal: 480}}, audio: false});
    $('phone-camera').srcObject = media; await $('phone-camera').play();
    stopped = false; $('disconnect-phone').disabled = false;
    media.getTracks().forEach(track => track.addEventListener('ended', () => { void stop(); message('Camera disconnected. Scan a new QR code on your laptop.'); }));
    void frame(); void poll();
    if (globalThis.RTCPeerConnection) {
      try {
        peer = new RTCPeerConnection({iceServers: access.iceServers});
        for (const track of media.getVideoTracks()) peer.addTrack(track, media);
        await peer.setLocalDescription(await peer.createOffer()); await gatherIce(peer);
        if (!stopped) await request('/offer', {method: 'POST', body: peer.localDescription.toJSON()});
      } catch { /* Encrypted snapshot delivery continues if live video is unavailable. */ }
    }
  } catch (error) {
    media?.getTracks().forEach(track => track.stop()); media = null;
    message(error.name === 'NotAllowedError' ? 'Camera permission was denied. Allow camera access in your browser, then retry.' : error.message);
    $('connect-phone').disabled = false;
  } finally { busy = false; }
});
$('disconnect-phone').addEventListener('click', async () => { await stop(); message('Camera disconnected. Scan a new QR code to reconnect.'); });
window.addEventListener('pagehide', () => { void stop(); });
try {
  const query = new URLSearchParams(location.hash.slice(1));
  const pairId = query.get('pair'), code = query.get('code');
  history.replaceState(null, '', location.pathname);
  if (pairId && /^[a-f0-9]{32}$/.test(pairId) && code && /^[A-Za-z0-9_-]{32,128}$/.test(code)) {
    access = {pairId, code, claimId: secret()}; sessionStorage.setItem(storageKey, JSON.stringify(access));
  } else access = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
  if (!access) { $('connect-phone').disabled = true; message('Scan the QR code displayed on your examination laptop.'); }
  else message('Tap below to allow your camera and connect to your examination.');
} catch { $('connect-phone').disabled = true; message('Scan a new QR code displayed on your laptop.'); }
