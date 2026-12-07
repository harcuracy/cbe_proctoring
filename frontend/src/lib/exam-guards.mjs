// Capability checks improve ordinary-browser exam integrity; they do not attest hardware.
export function computerSupported(nav = globalThis.navigator) {
  if (nav?.userAgentData?.mobile || /Android|iPhone|iPad|iPod|Mobile|Tablet/i.test(nav?.userAgent || '')) return false;
  if (nav?.platform === 'MacIntel' && nav?.maxTouchPoints > 1) return false;
  return true;
}

export function blockedShortcut(event) {
  const key = event.key?.toLowerCase();
  return ((event.ctrlKey || event.metaKey) && ['t', 'n', 'w', 'r', 'l', 'p', 'u'].includes(key)) ||
    (event.altKey && ['tab', 'f4'].includes(key)) || ['F11', 'F12'].includes(event.key);
}

export function liveTrack(stream, kind) {
  return Boolean(stream?.getTracks().some(track => track.kind === kind && track.readyState === 'live' && track.enabled && !track.muted));
}
