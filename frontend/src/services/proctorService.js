import api from "./api";

export const getProctorStatus = async () => {
  const response = await api.get("/proctor/status");
  return response.data;
};

export const logProctorViolation = async (
  attemptId,
  violationType
) => {
  const response = await api.post(
    "/proctor/violation",
    {
      attempt_id: attemptId,
      violation_type: violationType,
    }
  );

  return response.data;
};

export const getScoringConfig = async () => {
  const response = await api.get("/sessions/scoring-config");
  return response.data;
};

export const updateScoringConfig = async (config) => {
  const response = await api.put("/sessions/scoring-config", config);
  return response.data;
};

export const updateEventScore = async (sessionId, eventId, payload) => {
  const response = await api.patch(`/sessions/${sessionId}/events/${eventId}`, payload);
  return response.data;
};

export const logManualOffense = async (sessionId, payload) => {
  const response = await api.post(`/sessions/${sessionId}/manual-offense`, payload);
  return response.data;
};

export const getStudentDisplayName = (data) => {
  if (data?.candidate_name) {
    return String(data.candidate_name).trim();
  }
  try {
    const storedUser = JSON.parse(localStorage.getItem("user") || "{}");
    if (storedUser.name) return String(storedUser.name).trim();
    if (storedUser.sub) return String(storedUser.sub).split("@")[0];
  } catch {
    // Ignore malformed user payload in localStorage.
  }
  const email = localStorage.getItem("user_email");
  if (email) {
    return email.split("@")[0];
  }
  return "Student";
};

export const buildConcentrationWarning = (data) => {
  if (!data) return null;
  if (data.spoken_warning) return data.spoken_warning;

  const name = getStudentDisplayName(data);
  if (data.camera_obstructed || data.head_status === "Camera Obstructed") {
    return `${name}, your camera appears to be covered or too dark. Please uncover your camera and sit in a well-lit area.`;
  }
  if (data.phone_detected) {
    return `${name}, a mobile phone was detected. Please put the phone away immediately and concentrate on your exam.`;
  }
  if (data.second_laptop_detected) {
    return `${name}, a secondary laptop or screen was detected. Please remove extra devices and concentrate on your exam.`;
  }
  if (data.book_detected) {
    return `${name}, an unauthorized book or study material was detected. Please keep only permitted items on your desk.`;
  }
  if (data.identity_verified === false) {
    return `${name}, face identity mismatch detected. Please face the camera clearly.`;
  }
  if (data.mouth_status === "Talking") {
    return `${name}, you are not concentrating. Please stop talking and focus on your exam.`;
  }
  if (data.head_status && data.head_status !== "Straight" && data.head_status !== "No Face") {
    return `${name}, you are not concentrating (${data.head_status}). Please face your exam screen directly.`;
  }
  if (data.eye_status === "Looking Away") {
    return `${name}, you are not concentrating (Looking Away). Please keep your eyes on your exam screen.`;
  }
  if (data.concentration_status === "Not Concentrating") {
    return `${name}, please concentrate on your exam.`;
  }
  return null;
};

export const speakStudentWarning = (message, lastSpokenAtRef, cooldownMs = 6000) => {
  if (!message || typeof window === "undefined" || !("speechSynthesis" in window)) {
    return false;
  }
  const now = Date.now();
  if (lastSpokenAtRef && now - lastSpokenAtRef.current < cooldownMs) {
    return false;
  }
  if (lastSpokenAtRef) {
    lastSpokenAtRef.current = now;
  }
  try {
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(message);
    utterance.rate = 1.0;
    utterance.pitch = 1.0;
    window.speechSynthesis.speak(utterance);
    return true;
  } catch {
    return false;
  }
};