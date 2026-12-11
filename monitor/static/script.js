const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const DESIGN_WIDTH = 1440;
const DESIGN_HEIGHT = 810;

function updateUiScale() {
  const fluid = window.matchMedia('(max-width: 900px)').matches;
  const scale = fluid ? 1 : Math.min(window.innerWidth / DESIGN_WIDTH, window.innerHeight / DESIGN_HEIGHT);
  document.documentElement.style.setProperty('--ui-scale', String(scale));
}
updateUiScale();
window.addEventListener('resize', updateUiScale);

const toast = $('#toast');
let toastTimer;
function showToast(message) {
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 2600);
}

function updateClock() {
  const now = new Date();
  $('#clock').textContent = now.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  $('#date').textContent = now.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });
  const streamClock = $('#streamClock');
  if (streamClock) streamClock.textContent = now.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}
updateClock();
setInterval(updateClock, 1000);

const emptyReadings = {
  temp_c: '—', humidity_pct: '—', co2_ppm: '—'
};

// Границы аларма относительно нормальной комнаты (~25.8°C / 34% / 450 ppm).
const SENSOR_LIMITS = {
  temp_c: { min: 20, max: 28, label: 'Температура', unit: '°C' },
  humidity_pct: { min: 25, max: 60, label: 'Влажность', unit: '%' },
  co2_ppm: { min: null, max: 1000, label: 'Уровень CO₂', unit: 'ppm' }
};

const latestSensorValues = { temp_c: null, humidity_pct: null, co2_ppm: null };
const alarmActive = { temp_c: false, humidity_pct: false, co2_ppm: false };
const alarmDismissed = { temp_c: false, humidity_pct: false, co2_ppm: false };

// ~2.5s poll × 24 ≈ последняя минута показаний
const SPARK_POINTS = 24;
const sparkHistory = {
  temp_c: [],
  humidity_pct: [],
  co2_ppm: []
};

function notificationsEnabled() {
  const btn = $('#securityNotificationsBtn');
  if (btn) return btn.getAttribute('aria-checked') === 'true';
  return localStorage.getItem('radio-nanny-security-notifications') === '1';
}

function formatAlarmValue(key, value) {
  if (key === 'co2_ppm') return String(Math.round(value));
  return Number(value).toFixed(1).replace(/\.0$/, '');
}

function alarmKindFor(key, value) {
  const limits = SENSOR_LIMITS[key];
  if (!limits || !Number.isFinite(value)) return null;
  if (limits.min != null && value < limits.min) return 'low';
  if (limits.max != null && value > limits.max) return 'high';
  return null;
}

function setMetricAlarmVisual(key, alarming) {
  $(`[data-card="${key}"]`)?.classList.toggle('is-alarm', alarming);
  $(`[data-report-metric="${key}"]`)?.classList.toggle('is-alarm', alarming);
}

function clearAlarmPopups() {
  const stack = $('#alarmStack');
  if (!stack) return;
  stack.replaceChildren();
}

function removeAlarmPopup(key) {
  $(`#alarmStack [data-alarm-key="${key}"]`)?.remove();
}

function showAlarmPopup(key, kind, value) {
  const stack = $('#alarmStack');
  const limits = SENSOR_LIMITS[key];
  if (!stack || !limits || !notificationsEnabled()) return;
  if ($(`#alarmStack [data-alarm-key="${key}"]`)) return;

  const direction = kind === 'low' ? 'ниже нормы' : 'выше нормы';
  const popup = document.createElement('div');
  popup.className = 'alarm-popup';
  popup.dataset.alarmKey = key;
  popup.setAttribute('role', 'alert');

  const title = document.createElement('h3');
  title.textContent = `${limits.label}: ${formatAlarmValue(key, value)}${limits.unit} - ${direction}`;

  const note = document.createElement('p');
  note.textContent = 'Уведомление также отправлено на вашу электронную почту.';

  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'alarm-close';
  close.setAttribute('aria-label', 'Закрыть');
  close.textContent = '×';
  close.addEventListener('click', () => {
    alarmDismissed[key] = true;
    removeAlarmPopup(key);
  });

  popup.append(title, note, close);
  stack.append(popup);
}

async function sendAlarmEmail(key, kind, value) {
  try {
    const response = await fetch('/api/alarm/email', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key, kind, value }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || (data.sent === false && !data.skipped)) {
      const note = document.querySelector(`#alarmStack [data-alarm-key="${key}"] p`);
      if (note) note.textContent = data.error || 'Не удалось отправить письмо.';
    }
  } catch {
    const note = document.querySelector(`#alarmStack [data-alarm-key="${key}"] p`);
    if (note) note.textContent = 'Не удалось отправить письмо.';
  }
}

function evaluateSensorAlarms(readings = {}) {
  Object.keys(SENSOR_LIMITS).forEach(key => {
    if (!Object.prototype.hasOwnProperty.call(readings, key)) return;
    const value = Number(readings[key]);
    if (!Number.isFinite(value)) return;
    latestSensorValues[key] = value;

    const kind = alarmKindFor(key, value);
    const alarming = Boolean(kind);
    const wasActive = alarmActive[key];
    alarmActive[key] = alarming;
    setMetricAlarmVisual(key, alarming);

    if (!alarming) {
      alarmDismissed[key] = false;
      removeAlarmPopup(key);
      return;
    }

    // Новый аларм — снова разрешить попап, даже если раньше закрыли крестиком.
    if (!wasActive) alarmDismissed[key] = false;
    if (notificationsEnabled() && !alarmDismissed[key]) {
      showAlarmPopup(key, kind, value);
      void sendAlarmEmail(key, kind, value);
    }
  });
}

function linePathFromValues(values, width = 100, height = 24, minSpan = 0.4) {
  if (!values.length) return '';
  const padY = Math.max(3, height * 0.08);
  let min = Math.min(...values);
  let max = Math.max(...values);
  // Чуть растягиваем шкалу, чтобы мелкие изменения были видны
  if (max - min < minSpan) {
    const mid = (min + max) / 2;
    min = mid - minSpan / 2;
    max = mid + minSpan / 2;
  }
  const range = max - min || 1;
  const stepX = values.length === 1 ? 0 : width / (values.length - 1);
  const points = values.map((value, index) => {
    const x = index * stepX;
    const y = padY + (height - padY * 2) * (1 - (value - min) / range);
    return [x, y];
  });
  if (points.length === 1) {
    const [, y] = points[0];
    return `M0 ${y.toFixed(2)} L${width} ${y.toFixed(2)}`;
  }
  let d = `M${points[0][0].toFixed(2)} ${points[0][1].toFixed(2)}`;
  for (let i = 1; i < points.length; i += 1) {
    const [x0, y0] = points[i - 1];
    const [x1, y1] = points[i];
    const cx = (x0 + x1) / 2;
    d += ` Q${cx.toFixed(2)} ${y0.toFixed(2)} ${x1.toFixed(2)} ${y1.toFixed(2)}`;
  }
  return d;
}

function drawSpark(key) {
  const path = $(`[data-spark="${key}"]`);
  if (!path) return;
  path.setAttribute('d', linePathFromValues(sparkHistory[key] || [], 100, 24, 0.4));
}

function pushSparkSample(key, value) {
  const num = Number(value);
  if (!Number.isFinite(num) || !sparkHistory[key]) return;
  const hist = sparkHistory[key];
  hist.push(num);
  if (hist.length > SPARK_POINTS) hist.shift();
  drawSpark(key);
}

function clearSparks() {
  Object.keys(sparkHistory).forEach(key => {
    sparkHistory[key] = [];
    drawSpark(key);
  });
}

function setReading(key, value, live = false) {
  const target = $(`[data-reading="${key}"]`);
  if (!target || value === undefined || value === null || value === '') return;
  const display = String(value);
  target.textContent = display;
  const reportTarget = $(`[data-report="${key}"]`);
  if (reportTarget) reportTarget.textContent = display;
  const state = $(`[data-state="${key}"]`);
  if (state) {
    state.textContent = live ? 'Онлайн' : 'Офлайн';
    state.classList.toggle('live-state', live);
  }
  if (live) pushSparkSample(key, value);
  else if (sparkHistory[key]) {
    sparkHistory[key] = [];
    drawSpark(key);
  }
}

function restoreEmptyReadings() {
  clearSparks();
  Object.entries(emptyReadings).forEach(([key, value]) => setReading(key, value, false));
  Object.keys(SENSOR_LIMITS).forEach(key => {
    alarmActive[key] = false;
    alarmDismissed[key] = false;
    latestSensorValues[key] = null;
    setMetricAlarmVisual(key, false);
  });
  clearAlarmPopups();
}

function createEventRow(title, detail, tone = '') {
  const row = document.createElement('div');
  row.className = 'event-row';
  const time = document.createElement('time');
  time.className = 'event-time';
  time.textContent = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  const mark = document.createElement('span');
  mark.className = `event-mark ${tone}`.trim();
  mark.textContent = tone === 'orange' ? '♨' : tone === 'cyan' ? '≈' : '⌖';
  const copy = document.createElement('div');
  copy.className = 'event-copy';
  const heading = document.createElement('b');
  heading.textContent = title;
  const caption = document.createElement('small');
  caption.textContent = detail;
  copy.append(heading, caption);
  row.append(time, mark, copy);
  return row;
}

function addEvent(title, detail, tone = '') {
  const list = $('#eventList');
  if (!list) return;
  const row = createEventRow(title, detail, tone);
  list.prepend(row);
  const settingsList = $('#settingsEventList');
  settingsList?.querySelector('.empty-events')?.remove();
  settingsList?.prepend(row.cloneNode(true));
  const count = $('#dailyEventCount');
  if (count) count.textContent = list.querySelectorAll('.event-row').length;
}

function clearEvents() {
  $('#eventList')?.replaceChildren();
  const settingsList = $('#settingsEventList');
  if (settingsList) {
    settingsList.replaceChildren();
    const empty = document.createElement('div');
    empty.className = 'empty-events';
    empty.textContent = 'Событий пока нет';
    settingsList.append(empty);
  }
  const count = $('#dailyEventCount');
  if (count) count.textContent = '0';
}

// Переключение экранов приложения.
const navLinks = $$('.nav-item');
const homePanels = [$('.page-heading', $('#dashboard')), $('.camera-panel'), $('.side-stack')];
const viewScreens = {
  reports: $('#reports'),
  recordings: $('#recordings'),
  settings: $('#settings')
};

let reportTimer = null;

function setView(view) {
  homePanels.forEach(panel => { if (panel) panel.hidden = view !== 'home'; });
  Object.entries(viewScreens).forEach(([name, panel]) => {
    if (panel) panel.hidden = view !== name;
  });
  navLinks.forEach(link => link.classList.toggle('active', link.dataset.view === view));
  document.body.dataset.view = view;
  history.replaceState(null, '', `#${view === 'home' ? 'dashboard' : view}`);
  if (view === 'recordings' && typeof loadMediaGallery === 'function') loadMediaGallery();
  if (view !== 'recordings' && typeof closeMediaViewer === 'function') closeMediaViewer();
  // Reports polling is started later from ensureReportsForView() after helpers exist.
  if (typeof ensureReportsForView === 'function') ensureReportsForView(view);
}

navLinks.forEach(link => link.addEventListener('click', event => {
  event.preventDefault();
  setView(link.dataset.view);
}));

$('.brand')?.addEventListener('click', event => {
  event.preventDefault();
  setView('home');
});

window.addEventListener('hashchange', () => {
  const hashView = location.hash.replace('#', '');
  setView(['reports', 'recordings', 'settings'].includes(hashView) ? hashView : 'home');
});

function setSettingsPane(name) {
  $$('.settings-menu-item[data-settings]').forEach(item => {
    item.classList.toggle('active', item.dataset.settings === name);
  });
  $$('.settings-pane').forEach(pane => {
    const active = pane.dataset.pane === name;
    pane.classList.toggle('active', active);
    pane.hidden = !active;
  });
}

$$('.settings-menu-item[data-settings]').forEach(item => {
  if (item.disabled) return;
  item.addEventListener('click', event => {
    if (event.target.closest('.switch')) return;
    const name = item.dataset.settings;
    if (!name) return;
    setSettingsPane(name === 'autonight' ? 'autonight' : name);
    if (name === 'profile') loadProfile();
    if (name === 'lullaby') loadLullabyChoices();
    if (name === 'pin') loadPinStatus();
    if (name === 'developer') syncDeveloperPane();
  });
});

$('#clearEventsBtn')?.addEventListener('click', clearEvents);
setSettingsPane('profile');

function applyAutoNightlightState(enabled) {
  localStorage.setItem('radio-nanny-auto-nightlight', enabled ? '1' : '0');
  ['#autoNightlightBtn', '#autoNightlightBtnDetail'].forEach(selector => {
    const btn = $(selector);
    if (!btn) return;
    btn.setAttribute('aria-checked', String(enabled));
  });
}

async function setAutoNightlight(enabled, { persist = true } = {}) {
  applyAutoNightlightState(enabled);
  if (!persist) return;
  try {
    const response = await fetch('/api/autonight', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.saved) throw new Error(data.error || 'Автоночник не сохранён');
    if (typeof data.enabled === 'boolean') applyAutoNightlightState(data.enabled);
    if (Object.hasOwn(data, 'light')) {
      const lightBtn = $('.control-tile[data-action="light"]');
      if (lightBtn) {
        setControlState(lightBtn, Boolean(data.light));
        cameraStage?.classList.toggle('light-on', Boolean(data.light));
      }
    }
  } catch (error) {
    showToast(error.message || 'Не удалось сохранить автоночник на BabyBox.');
  }
}

async function loadAutoNightlight() {
  applyAutoNightlightState(localStorage.getItem('radio-nanny-auto-nightlight') === '1');
  try {
    const response = await fetch('/api/autonight', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось прочитать автоночник');
    if (typeof data.enabled === 'boolean') applyAutoNightlightState(data.enabled);
  } catch {
    // Локальный кэш уже применён.
  }
}

['#autoNightlightBtn', '#autoNightlightBtnDetail'].forEach(selector => {
  $(selector)?.addEventListener('click', event => {
    event.stopPropagation();
    const enabled = $(selector).getAttribute('aria-checked') !== 'true';
    setAutoNightlight(enabled);
    setSettingsPane('autonight');
  });
});

loadAutoNightlight();

// Тема сохраняется в этом браузере.
const savedTheme = localStorage.getItem('radio-nanny-theme');
if (savedTheme === 'light') document.body.dataset.theme = 'light';
$('#themeBtn').addEventListener('click', () => {
  const light = document.body.dataset.theme !== 'light';
  document.body.dataset.theme = light ? 'light' : 'dark';
  localStorage.setItem('radio-nanny-theme', light ? 'light' : 'dark');
});

function applySitePalette(palette) {
  const next = palette === 'graphite' ? 'graphite' : 'blue';
  if (next === 'blue') delete document.body.dataset.palette;
  else document.body.dataset.palette = next;
  localStorage.setItem('radio-nanny-palette', next);
  $$('.theme-choice').forEach(btn => {
    const active = btn.dataset.palette === next;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  });
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = next === 'graphite' ? '#14171b' : '#0b1423';
  return next;
}

async function setSitePalette(palette, { persist = true } = {}) {
  const next = applySitePalette(palette);
  if (!persist) return next;
  try {
    const response = await fetch('/api/theme', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ palette: next }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.saved) throw new Error(data.error || 'Тема не сохранена');
  } catch (error) {
    showToast(error.message || 'Не удалось сохранить тему на BabyBox.');
  }
  return next;
}

async function loadSitePalette() {
  // Локально по умолчанию чёрная тема; на BabyBox берём сохранённую из /api/theme.
  applySitePalette(localStorage.getItem('radio-nanny-palette') || 'graphite');
  try {
    const response = await fetch('/api/theme', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось прочитать тему');
    if (data.saved && data.palette) applySitePalette(data.palette);
  } catch {
    // Локальный кэш / graphite уже применён.
  }
}

$$('.theme-choice').forEach(btn => {
  btn.addEventListener('click', () => setSitePalette(btn.dataset.palette));
});
loadSitePalette();

// Локальный MJPEG с /stream (CSI-камера на устройстве) + USB-мик эфир.
const cameraStage = $('#cameraStage');
const streamPlaceholder = $('#streamPlaceholder');
const mjpegStream = $('#mjpegStream');
const videoStream = $('#videoStream');
const streamError = $('#streamError');
const cameraMicAudio = $('#cameraMicAudio');
const LOCAL_STREAM_URL = '/stream';
const LOCAL_MIC_URL = '/stream/audio';
const MIC_SAMPLE_RATE = 16000;
let streamType = 'mjpeg';
let streamConnected = false;
let mediaRecording = false;
let mediaBusy = false;
let micAvailable = false;
let micEnabled = false; // звук в панели включён пользователем
let micAudioCtx = null;
let micGainNode = null;
let micAbort = null;
let micPump = null;

function setCameraAudioEnabled(enabled) {
  const muteBtn = $('#cameraMuteBtn');
  const volume = $('#cameraVolume');
  if (muteBtn) muteBtn.disabled = !enabled;
  if (volume) volume.disabled = !enabled;
}

function applyCameraVolume() {
  const slider = $('#cameraVolume');
  if (!slider) return;
  const value = Number(slider.value);
  const vol = Math.max(0, Math.min(1, value / 100));
  if (micGainNode) micGainNode.gain.value = vol;
  if (cameraMicAudio) cameraMicAudio.volume = vol;
  const label = $('#cameraVolumeValue');
  if (label) label.textContent = `${value}%`;
}

function stopMicListen() {
  micEnabled = false;
  if (micAbort) {
    try { micAbort.abort(); } catch { /* ignore */ }
    micAbort = null;
  }
  micPump = null;
  if (micAudioCtx) {
    try { void micAudioCtx.close(); } catch { /* ignore */ }
    micAudioCtx = null;
  }
  micGainNode = null;
  if (!cameraMicAudio) return;
  try { cameraMicAudio.pause(); } catch { /* ignore */ }
  cameraMicAudio.removeAttribute('src');
  try { cameraMicAudio.load(); } catch { /* ignore */ }
}

function mergeBytes(a, b) {
  if (!a.length) return b;
  if (!b.length) return a;
  const out = new Uint8Array(a.length + b.length);
  out.set(a, 0);
  out.set(b, a.length);
  return out;
}

function pcm16ToFloat32(bytes) {
  const samples = Math.floor(bytes.length / 2);
  const view = new DataView(bytes.buffer, bytes.byteOffset, samples * 2);
  const out = new Float32Array(samples);
  for (let i = 0; i < samples; i += 1) {
    out[i] = view.getInt16(i * 2, true) / 32768;
  }
  return out;
}

async function startMicListen() {
  if (!micAvailable) return false;
  stopMicListen();

  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx || !window.fetch || !window.ReadableStream) {
    showToast('Браузер не умеет эфир микрофона.');
    return false;
  }

  const controller = new AbortController();
  micAbort = controller;
  try {
    const response = await fetch(`${LOCAL_MIC_URL}?t=${Date.now()}`, {
      cache: 'no-store',
      signal: controller.signal,
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || `Микрофон недоступен (HTTP ${response.status})`);
    }
    if (!response.body) throw new Error('Нет потока с микрофона');

    micAudioCtx = new AudioCtx();
    if (micAudioCtx.state === 'suspended') await micAudioCtx.resume();
    micGainNode = micAudioCtx.createGain();
    micGainNode.connect(micAudioCtx.destination);
    applyCameraVolume();

    const reader = response.body.getReader();
    let pending = new Uint8Array(0);
    let headerSkipped = false;
    let nextTime = micAudioCtx.currentTime + 0.08;
    micEnabled = true;

    micPump = (async () => {
      try {
        while (micEnabled) {
          const { done, value } = await reader.read();
          if (done) break;
          if (!value?.length) continue;
          pending = mergeBytes(pending, value);

          if (!headerSkipped) {
            if (pending.length < 44) continue;
            // Skip RIFF/WAV header from /stream/audio.
            pending = pending.subarray(44);
            headerSkipped = true;
          }

          // Play ~40ms chunks (16000 Hz * 0.04 * 2 bytes).
          const frameBytes = Math.floor(MIC_SAMPLE_RATE * 0.04) * 2;
          while (pending.length >= frameBytes) {
            const slice = pending.subarray(0, frameBytes);
            pending = pending.subarray(frameBytes);
            const samples = pcm16ToFloat32(slice);
            if (!micAudioCtx || !micGainNode) return;
            const buffer = micAudioCtx.createBuffer(1, samples.length, MIC_SAMPLE_RATE);
            buffer.copyToChannel(samples, 0);
            const src = micAudioCtx.createBufferSource();
            src.buffer = buffer;
            src.connect(micGainNode);
            const startAt = Math.max(nextTime, micAudioCtx.currentTime + 0.02);
            src.start(startAt);
            nextTime = startAt + buffer.duration;
          }
        }
      } catch (error) {
        if (error?.name === 'AbortError') return;
        if (micEnabled) {
          showToast(error?.message || 'Эфир микрофона оборвался.');
          setCameraMuted(true);
        }
      } finally {
        try { reader.releaseLock(); } catch { /* ignore */ }
      }
    })();

    return true;
  } catch (error) {
    if (error?.name === 'AbortError') return false;
    stopMicListen();
    showToast(error?.message || 'Не удалось включить звук микрофона.');
    return false;
  }
}

function setCameraMuted(muted) {
  const muteBtn = $('#cameraMuteBtn');
  if (muteBtn) {
    muteBtn.setAttribute('aria-pressed', String(muted));
    muteBtn.setAttribute('aria-label', muted ? 'Включить звук микрофона' : 'Выключить звук микрофона');
    muteBtn.title = muted ? 'Звук микрофона выключен' : 'Звук микрофона включён';
  }
  if (muted) {
    stopMicListen();
    return;
  }
  void startMicListen().then(ok => {
    if (!ok && muteBtn) {
      muteBtn.setAttribute('aria-pressed', 'true');
      muteBtn.setAttribute('aria-label', 'Включить звук микрофона');
      muteBtn.title = 'Звук микрофона выключен';
    }
  });
}

function setRecordButtons(recording) {
  const pressed = String(!!recording);
  const btn = $('#cameraRecordBtn');
  if (!btn) return;
  btn.setAttribute('aria-pressed', pressed);
  btn.classList.toggle('is-recording', !!recording);
  btn.setAttribute('aria-label', recording ? 'Остановить запись видео' : 'Начать запись видео');
  btn.title = recording ? 'Остановить запись' : 'Запись видео';
}

function setCameraStatus(state, live = false) {
  $('#cameraState').textContent = state;
  $('#cameraDot')?.classList.toggle('is-live', live);
  $('#qualityTag').textContent = live ? (mediaRecording ? 'Запись' : 'Прямой эфир') : 'Ожидание';
  $('#qualityTag').classList.toggle('is-live', live);
  $('#qualityTag').classList.toggle('is-recording', live && mediaRecording);
  $('#snapshotBtn').disabled = !live || mediaBusy;
  const canRecord = live || mediaRecording;
  $('#cameraRecordBtn').disabled = !canRecord || mediaBusy;
  setCameraAudioEnabled(micAvailable);
  streamConnected = live;
  setRecordButtons(mediaRecording);
}

function showCameraPlaceholder() {
  streamConnected = false;
  mjpegStream.hidden = true;
  if (videoStream) {
    videoStream.hidden = true;
    videoStream.pause();
    videoStream.removeAttribute('src');
    videoStream.load();
  }
  streamPlaceholder.hidden = false;
  streamError.hidden = true;
  setCameraStatus('Источник не подключён', false);
}

function startLocalStream() {
  streamType = 'mjpeg';
  streamError.hidden = true;
  setCameraStatus('Подключение…', false);
  if (videoStream) {
    videoStream.hidden = true;
    videoStream.pause();
    videoStream.removeAttribute('src');
    videoStream.load();
  }
  mjpegStream.hidden = false;
  mjpegStream.src = `${LOCAL_STREAM_URL}?t=${Date.now()}`;
}

mjpegStream.addEventListener('load', () => {
  streamPlaceholder.hidden = true;
  streamError.hidden = true;
  setCameraStatus('', true);
});
mjpegStream.addEventListener('error', () => {
  showCameraPlaceholder();
});

async function initMicAudio() {
  // Всегда после загрузки — звук выключен, захват на Pi не идёт.
  stopMicListen();
  micAvailable = false;
  try {
    const response = await fetch('/api/mic', { cache: 'no-store' });
    if (response.ok) {
      const payload = await response.json();
      micAvailable = Boolean(payload?.available);
      if (!micAvailable && payload?.error) {
        // Тихо: ползунок просто останется disabled.
      }
    }
  } catch {
    micAvailable = false;
  }
  setCameraAudioEnabled(micAvailable);
  applyCameraVolume();
  const muteBtn = $('#cameraMuteBtn');
  if (muteBtn) {
    muteBtn.setAttribute('aria-pressed', 'true');
    muteBtn.setAttribute('aria-label', 'Включить звук микрофона');
    muteBtn.title = micAvailable ? 'Звук микрофона выключен' : 'Микрофон не найден';
  }
}

async function initCamera() {
  showCameraPlaceholder();
  await initMicAudio();
  try {
    const response = await fetch('/api/camera', { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    if (payload?.available === false && payload?.error) {
      showCameraPlaceholder();
      return;
    }
    startLocalStream();
  } catch {
    // Нет API — всё равно пробуем локальный /stream; при ошибке останется картинка.
    startLocalStream();
  }
}

initCamera();

window.addEventListener('pagehide', () => { stopMicListen(); });

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen?.();
  else cameraStage.requestFullscreen?.().catch(() => showToast('Полный экран недоступен в этом браузере.'));
}
$('#cameraFullscreenBtn')?.addEventListener('click', toggleFullscreen);

$('#cameraMuteBtn')?.addEventListener('click', () => {
  if (!micAvailable) return;
  const muted = $('#cameraMuteBtn')?.getAttribute('aria-pressed') === 'true';
  if (muted) {
    const slider = $('#cameraVolume');
    if (slider && Number(slider.value) === 0) slider.value = '70';
    applyCameraVolume();
    setCameraMuted(false);
  } else {
    setCameraMuted(true);
  }
});

$('#cameraVolume')?.addEventListener('input', event => {
  const value = Number(event.currentTarget.value);
  $('#cameraVolumeValue').textContent = `${value}%`;
  if (!micAvailable) return;
  applyCameraVolume();
  const muteBtn = $('#cameraMuteBtn');
  const muted = muteBtn?.getAttribute('aria-pressed') === 'true';
  if (value === 0) {
    setCameraMuted(true);
  } else if (muted) {
    // Ползунок сам по себе не включает эфир — только громкость, когда уже слушаем.
  }
});

/* —— Голосовое сообщение родителю → динамики BabyBox —— */
const voiceCompose = $('#voiceCompose');
const voiceTimerEl = $('#voiceTimer');
const voiceMeter = $('#voiceMeter');
const voicePauseBtn = $('#voicePauseBtn');
const voicePreviewBtn = $('#voicePreviewBtn');
const voiceSendBtn = $('#voiceSendBtn');
const voiceCancelBtn = $('#voiceCancelBtn');
const voicePreviewAudio = $('#voicePreviewAudio');
const talkBtn = $('#talkBtn');

let voiceRecorder = null;
let voiceStream = null;
let voiceChunks = [];
let voiceBlob = null;
let voiceBlobUrl = null;
let voiceMime = 'audio/webm';
let voiceState = 'idle'; // idle | recording | ready
let voiceStartedAt = 0;
let voiceElapsedMs = 0;
let voiceTick = null;
let voiceSending = false;
let voiceCloseTimer = null;
let voiceAudioCtx = null;
let voiceAnalyser = null;
let voiceMeterRaf = 0;
let voiceLevels = [];

function voiceEndpoint() {
  return apiBase ? `${apiBase}/api/voice` : '/api/voice';
}

function formatVoiceTime(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function pickVoiceMime() {
  const types = [
    'audio/webm;codecs=opus',
    'audio/webm',
    'audio/ogg;codecs=opus',
    'audio/mp4',
  ];
  if (!window.MediaRecorder) return '';
  return types.find(type => MediaRecorder.isTypeSupported(type)) || '';
}

function clearVoiceMeterCanvas() {
  if (!voiceMeter) return;
  const ctx = voiceMeter.getContext('2d');
  if (!ctx) return;
  ctx.clearRect(0, 0, voiceMeter.width, voiceMeter.height);
}

function drawVoiceMeterFrame() {
  if (!voiceMeter || !voiceLevels.length) return;
  const ctx = voiceMeter.getContext('2d');
  if (!ctx) return;
  const w = voiceMeter.width;
  const h = voiceMeter.height;
  const bars = voiceLevels.length;
  const gap = 2;
  const barW = (w - gap * (bars - 1)) / bars;
  const light = document.body?.getAttribute('data-theme') === 'light';
  ctx.clearRect(0, 0, w, h);
  for (let i = 0; i < bars; i += 1) {
    const level = voiceLevels[i];
    const bh = Math.max(2.5, level * h * 0.9);
    const x = i * (barW + gap);
    const y = (h - bh) / 2;
    const radius = Math.min(2, barW / 2);
    const alpha = 0.35 + level * 0.55;
    ctx.fillStyle = light
      ? `rgba(90, 90, 90, ${alpha.toFixed(2)})`
      : `rgba(200, 200, 200, ${alpha.toFixed(2)})`;
    ctx.beginPath();
    if (typeof ctx.roundRect === 'function') {
      ctx.roundRect(x, y, barW, bh, radius);
    } else {
      ctx.rect(x, y, barW, bh);
    }
    ctx.fill();
  }
}

function stopVoiceMeter(freeze = false) {
  if (voiceMeterRaf) {
    cancelAnimationFrame(voiceMeterRaf);
    voiceMeterRaf = 0;
  }
  if (voiceAudioCtx) {
    try { void voiceAudioCtx.close(); } catch { /* ignore */ }
    voiceAudioCtx = null;
  }
  voiceAnalyser = null;
  if (!freeze) {
    voiceLevels = [];
    clearVoiceMeterCanvas();
  }
}

function startVoiceMeter(stream) {
  stopVoiceMeter();
  if (!voiceMeter || !stream) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    voiceAudioCtx = new Ctx();
    const source = voiceAudioCtx.createMediaStreamSource(stream);
    voiceAnalyser = voiceAudioCtx.createAnalyser();
    voiceAnalyser.fftSize = 256;
    voiceAnalyser.smoothingTimeConstant = 0.72;
    source.connect(voiceAnalyser);
    voiceLevels = Array.from({ length: 18 }, () => 0.08);
    const data = new Uint8Array(voiceAnalyser.frequencyBinCount);
    const tick = () => {
      voiceMeterRaf = requestAnimationFrame(tick);
      if (!voiceAnalyser) return;
      voiceAnalyser.getByteFrequencyData(data);
      const bars = voiceLevels.length;
      const step = Math.max(1, Math.floor(data.length / bars));
      const next = [];
      for (let i = 0; i < bars; i += 1) {
        let sum = 0;
        for (let j = 0; j < step; j += 1) sum += data[i * step + j] || 0;
        const raw = Math.min(1, (sum / step) / 165);
        next.push(Math.max(0.07, raw * 0.82 + voiceLevels[i] * 0.18));
      }
      voiceLevels = next;
      drawVoiceMeterFrame();
    };
    if (voiceAudioCtx.state === 'suspended') {
      void voiceAudioCtx.resume().catch(() => {});
    }
    tick();
  } catch {
    stopVoiceMeter();
  }
}

function setVoiceUi(state) {
  voiceState = state;
  if (!voiceCompose) return;
  if (voiceCloseTimer) {
    clearTimeout(voiceCloseTimer);
    voiceCloseTimer = null;
  }

  talkBtn?.classList.toggle('is-active', state !== 'idle');
  talkBtn?.setAttribute('aria-pressed', String(state !== 'idle'));
  voiceCompose.classList.toggle('is-ready', state === 'ready');
  voiceCompose.classList.remove('is-paused');

  if (state === 'idle') {
    voiceCompose.classList.remove('is-open');
    cameraStage?.classList.remove('is-voice-open');
    voiceCloseTimer = setTimeout(() => {
      if (voiceState === 'idle') voiceCompose.hidden = true;
    }, 300);
  } else {
    voiceCompose.hidden = false;
    voiceCompose.classList.remove('is-open');
    // force reflow so left→right open anim always plays
    void voiceCompose.offsetWidth;
    requestAnimationFrame(() => {
      voiceCompose.classList.add('is-open');
      cameraStage?.classList.add('is-voice-open');
    });
  }

  if (voicePauseBtn) {
    voicePauseBtn.hidden = state !== 'recording';
    voicePauseBtn.title = 'Стоп';
    voicePauseBtn.setAttribute('aria-label', 'Остановить запись');
  }
  if (voicePreviewBtn) voicePreviewBtn.hidden = state !== 'ready';
  if (voiceSendBtn) voiceSendBtn.hidden = state !== 'ready';
}

function clearVoiceBlob() {
  if (voiceBlobUrl) {
    URL.revokeObjectURL(voiceBlobUrl);
    voiceBlobUrl = null;
  }
  voiceBlob = null;
  voiceChunks = [];
  if (voicePreviewAudio) {
    try { voicePreviewAudio.pause(); } catch { /* ignore */ }
    voicePreviewAudio.removeAttribute('src');
  }
}

function stopVoiceTicker() {
  clearInterval(voiceTick);
  voiceTick = null;
}

function startVoiceTicker() {
  stopVoiceTicker();
  voiceStartedAt = Date.now() - voiceElapsedMs;
  voiceTick = setInterval(() => {
    voiceElapsedMs = Date.now() - voiceStartedAt;
    if (voiceTimerEl) voiceTimerEl.textContent = formatVoiceTime(voiceElapsedMs);
  }, 200);
}

function releaseVoiceStream() {
  if (!voiceStream) return;
  voiceStream.getTracks().forEach(track => track.stop());
  voiceStream = null;
}

async function resetVoiceCompose() {
  stopVoiceTicker();
  stopVoiceMeter();
  voiceState = 'idle';
  if (voiceRecorder && voiceRecorder.state !== 'inactive') {
    try { voiceRecorder.stop(); } catch { /* ignore */ }
  }
  voiceRecorder = null;
  releaseVoiceStream();
  clearVoiceBlob();
  voiceElapsedMs = 0;
  if (voiceTimerEl) voiceTimerEl.textContent = '0:00';
  setVoiceUi('idle');
}

function finalizeVoiceBlob() {
  if (!voiceChunks.length) return null;
  voiceBlob = new Blob(voiceChunks, { type: voiceMime || 'audio/webm' });
  if (voiceBlobUrl) URL.revokeObjectURL(voiceBlobUrl);
  voiceBlobUrl = URL.createObjectURL(voiceBlob);
  if (voicePreviewAudio) {
    voicePreviewAudio.src = voiceBlobUrl;
    voicePreviewAudio.load();
  }
  return voiceBlob;
}

async function startVoiceRecording() {
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    showToast(
      !window.isSecureContext
        ? `Chrome блокирует микрофон на http://. В chrome://flags добавь ${location.origin} в Insecure origins treated as secure.`
        : 'Запись голоса недоступна в этом браузере.'
    );
    return;
  }
  const mime = pickVoiceMime();
  if (!mime) {
    showToast('Этот браузер не умеет записывать голосовые.');
    return;
  }
  await resetVoiceCompose();
  try {
    voiceStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
      video: false,
    });
  } catch {
    showToast('Нет доступа к микрофону. Разрешите его в браузере.');
    return;
  }
  voiceMime = mime;
  voiceChunks = [];
  voiceRecorder = new MediaRecorder(voiceStream, { mimeType: mime });
  voiceRecorder.addEventListener('dataavailable', event => {
    if (event.data && event.data.size > 0) voiceChunks.push(event.data);
  });
  voiceRecorder.addEventListener('stop', () => {
    if (voiceState === 'idle') return;
    finalizeVoiceBlob();
    stopVoiceMeter(true);
    releaseVoiceStream();
    if (voiceState === 'recording') setVoiceUi('ready');
  });
  voiceRecorder.start(250);
  voiceElapsedMs = 0;
  startVoiceTicker();
  startVoiceMeter(voiceStream);
  setVoiceUi('recording');
}

function finishVoiceRecording() {
  if (!voiceRecorder || voiceState !== 'recording') return;
  stopVoiceTicker();
  voiceElapsedMs = Date.now() - voiceStartedAt;
  if (voiceTimerEl) voiceTimerEl.textContent = formatVoiceTime(voiceElapsedMs);
  if (voiceRecorder.state !== 'inactive') {
    try { voiceRecorder.stop(); } catch { /* ignore */ }
  }
}

async function previewVoiceNote() {
  if (!voiceBlob && voiceChunks.length) finalizeVoiceBlob();
  if (!voicePreviewAudio || !voiceBlobUrl) {
    showToast('Сначала остановите запись.');
    return;
  }
  try {
    voicePreviewAudio.currentTime = 0;
    await voicePreviewAudio.play();
  } catch {
    showToast('Не удалось прослушать запись.');
  }
}

async function sendVoiceNote() {
  if (voiceSending) return;
  if (voiceRecorder && voiceRecorder.state !== 'inactive') {
    await new Promise(resolve => {
      const done = () => resolve();
      voiceRecorder.addEventListener('stop', done, { once: true });
      try { voiceRecorder.stop(); } catch { done(); }
      setTimeout(done, 800);
    });
  }
  if (!voiceBlob && voiceChunks.length) finalizeVoiceBlob();
  if (!voiceBlob || voiceBlob.size < 64) {
    showToast('Запишите голосовое перед отправкой.');
    return;
  }
  voiceSending = true;
  if (voiceSendBtn) voiceSendBtn.disabled = true;
  try {
    const ext = voiceMime.includes('mp4') ? 'm4a' : voiceMime.includes('ogg') ? 'ogg' : 'webm';
    const form = new FormData();
    form.append('file', voiceBlob, `voice.${ext}`);
    const response = await fetch(voiceEndpoint(), { method: 'POST', body: form });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || data.voice_error || `HTTP ${response.status}`);
    showToast('Голосовое играет на BabyBox');
    addEvent('Голосовое сообщение', 'Воспроизведение на динамиках BabyBox', 'green');
    await resetVoiceCompose();
  } catch (error) {
    showToast(error.message || 'Не удалось отправить голосовое.');
  } finally {
    voiceSending = false;
    if (voiceSendBtn) voiceSendBtn.disabled = false;
  }
}

talkBtn?.addEventListener('click', async () => {
  if (voiceState === 'idle') {
    await startVoiceRecording();
    return;
  }
  if (voiceState === 'recording') {
    finishVoiceRecording();
  }
});

voicePauseBtn?.addEventListener('click', () => { finishVoiceRecording(); });
voicePreviewBtn?.addEventListener('click', () => { void previewVoiceNote(); });
voiceSendBtn?.addEventListener('click', () => { void sendVoiceNote(); });
voiceCancelBtn?.addEventListener('click', () => { void resetVoiceCompose(); });

function formatBytes(size) {
  if (!Number.isFinite(size) || size < 0) return '';
  if (size < 1024) return `${size} Б`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} КБ`;
  return `${(size / (1024 * 1024)).toFixed(1)} МБ`;
}

function formatMediaDate(value) {
  const date = new Date(typeof value === 'number' ? value * 1000 : value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString('ru-RU', {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit'
  });
}

function emptyMediaState() {
  const empty = document.createElement('div');
  empty.className = 'empty-state';
  empty.innerHTML = `
    <span aria-hidden="true"><svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="3"/><path d="m10 9 5 3-5 3z"/></svg></span>
    <b>Записей пока нет</b>
    <small>Сделайте снимок или запись с камеры — файлы появятся здесь.</small>
  `;
  return empty;
}

let currentMediaItem = null;

function mediaActionIcon(kind) {
  if (kind === 'download') {
    return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v12m0 0 4-4m-4 4-4-4M5 19h14"/></svg>';
  }
  return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2m-9 0 1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M10 11v6M14 11v6"/></svg>';
}

function createMediaActionButton(kind, label, onClick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = `media-icon-btn ${kind === 'download' ? 'download' : 'danger'}`;
  button.setAttribute('aria-label', label);
  button.title = label;
  button.innerHTML = mediaActionIcon(kind);
  button.addEventListener('click', event => {
    event.stopPropagation();
    onClick();
  });
  return button;
}

async function downloadMediaItem(item) {
  if (!item?.url) return;
  try {
    const response = await fetch(item.url, { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = objectUrl;
    link.download = item.name || (item.kind === 'photo' ? 'babybox-photo.jpg' : 'babybox-video.mp4');
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
    showToast('Файл скачивается на устройство');
  } catch (error) {
    showToast(error.message || 'Не удалось скачать файл');
  }
}

function closeMediaViewer() {
  const viewer = $('#mediaViewer');
  const stage = $('#mediaViewerStage');
  if (!viewer || !stage) return;
  stage.querySelectorAll('video').forEach(video => {
    try {
      video.pause();
      video.removeAttribute('src');
      video.load();
    } catch {}
  });
  stage.replaceChildren();
  viewer.hidden = true;
  currentMediaItem = null;
  document.body.classList.remove('media-viewer-open');
}

function openMediaViewer(item) {
  const viewer = $('#mediaViewer');
  const stage = $('#mediaViewerStage');
  if (!viewer || !stage) return;

  closeMediaViewer();
  currentMediaItem = item;

  const title = $('#mediaViewerTitle');
  const meta = $('#mediaViewerMeta');
  if (title) title.textContent = item.kind === 'photo' ? 'Снимок' : 'Видео';
  if (meta) {
    meta.textContent = [formatMediaDate(item.created_at || item.mtime), formatBytes(item.size), item.name]
      .filter(Boolean)
      .join(' · ');
  }

  if (item.kind === 'photo') {
    const image = document.createElement('img');
    image.className = 'media-viewer-media';
    image.src = item.url;
    image.alt = item.name || 'Снимок';
    stage.append(image);
  } else {
    const video = document.createElement('video');
    video.className = 'media-viewer-media';
    video.src = item.url;
    video.controls = true;
    video.playsInline = true;
    video.autoplay = true;
    stage.append(video);
  }

  viewer.hidden = false;
  document.body.classList.add('media-viewer-open');
}

$('#mediaViewerClose')?.addEventListener('click', closeMediaViewer);
$('#mediaViewerBackdrop')?.addEventListener('click', closeMediaViewer);
$('#mediaViewerDownload')?.addEventListener('click', () => {
  if (currentMediaItem) downloadMediaItem(currentMediaItem);
});
$('#mediaViewerDelete')?.addEventListener('click', () => {
  if (currentMediaItem?.name) deleteMediaItem(currentMediaItem.name);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !$('#mediaViewer')?.hidden) closeMediaViewer();
});

function renderMediaItem(item) {
  const article = document.createElement('article');
  article.className = `recording-item is-${item.kind}`;
  article.dataset.name = item.name;
  article.tabIndex = 0;
  article.setAttribute('role', 'button');
  article.setAttribute('aria-label', `${item.kind === 'photo' ? 'Снимок' : 'Видео'}: открыть`);

  const previewWrap = document.createElement('div');
  previewWrap.className = 'recording-preview-wrap';
  const preview = document.createElement(item.kind === 'photo' ? 'img' : 'video');
  preview.className = 'recording-preview';
  preview.src = item.url;
  if (item.kind === 'photo') {
    preview.alt = item.name;
    preview.loading = 'lazy';
  } else {
    preview.muted = true;
    preview.playsInline = true;
    preview.preload = 'metadata';
    preview.removeAttribute('controls');
  }
  const playMark = document.createElement('span');
  playMark.className = 'recording-play-mark';
  playMark.hidden = item.kind === 'photo';
  playMark.setAttribute('aria-hidden', 'true');
  playMark.textContent = '▶';
  previewWrap.append(preview, playMark);

  const footer = document.createElement('div');
  footer.className = 'recording-footer';

  const meta = document.createElement('div');
  meta.className = 'recording-meta';
  const title = document.createElement('b');
  title.textContent = item.kind === 'photo' ? 'Снимок' : 'Видео';
  const details = document.createElement('small');
  details.textContent = [formatMediaDate(item.created_at || item.mtime), formatBytes(item.size)]
    .filter(Boolean)
    .join(' · ');
  meta.append(title, details);

  const actions = document.createElement('div');
  actions.className = 'recording-actions';
  actions.append(
    createMediaActionButton('download', 'Скачать', () => downloadMediaItem(item)),
    createMediaActionButton('delete', 'Удалить', () => deleteMediaItem(item.name)),
  );
  footer.append(meta, actions);

  const open = () => openMediaViewer(item);
  article.addEventListener('click', open);
  article.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      open();
    }
  });

  article.append(previewWrap, footer);
  return article;
}

function renderMediaGallery(items) {
  const list = $('#recordingList');
  if (!list) return;
  list.replaceChildren();
  if (!items.length) {
    list.append(emptyMediaState());
    return;
  }
  items.forEach(item => list.append(renderMediaItem(item)));
}

async function loadMediaGallery(showFailure = false) {
  try {
    const response = await fetch('/api/media', { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    renderMediaGallery(payload.items || []);
    return true;
  } catch {
    if (showFailure) showToast('Не удалось загрузить галерею записей.');
    return false;
  }
}

async function deleteMediaItem(name) {
  if (!name) return;
  if (!window.confirm('Удалить этот файл из записей?')) return;
  try {
    const response = await fetch(`/api/media/${encodeURIComponent(name)}`, { method: 'DELETE' });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    if (!$('#mediaViewer')?.hidden) closeMediaViewer();
    showToast('Файл удалён');
    addEvent('Файл удалён', name, '');
    await loadMediaGallery();
  } catch (error) {
    showToast(error.message || 'Не удалось удалить файл');
  }
}

async function saveSnapshot() {
  if (!streamConnected || mediaBusy) return;
  mediaBusy = true;
  setCameraStatus($('#cameraState').textContent, streamConnected);
  try {
    const response = await fetch('/api/media/snapshot', { method: 'POST' });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    showToast('Снимок сохранён во вкладке «Записи»');
    addEvent('Снимок сохранён', 'Файл в галерее BabyBox', 'cyan');
    await loadMediaGallery();
  } catch (error) {
    showToast(error.message || 'Не удалось сохранить снимок');
  } finally {
    mediaBusy = false;
    setCameraStatus($('#cameraState').textContent, streamConnected);
  }
}

async function toggleMediaRecording() {
  if (mediaBusy) return;
  mediaBusy = true;
  setCameraStatus($('#cameraState').textContent, streamConnected);
  try {
    if (mediaRecording) {
      const response = await fetch('/api/media/record/stop', { method: 'POST' });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      mediaRecording = false;
      showToast('Видео сохранено во вкладке «Записи»');
      addEvent('Запись сохранена', 'Видео в галерее BabyBox', 'green');
      await loadMediaGallery();
    } else {
      if (!streamConnected) {
        showToast('Сначала дождитесь прямого эфира камеры');
        return;
      }
      const response = await fetch('/api/media/record/start', { method: 'POST' });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      mediaRecording = true;
      showToast('Идёт запись видео…');
      addEvent('Началась запись видео', 'Сохранение на BabyBox', 'orange');
    }
  } catch (error) {
    showToast(error.message || 'Ошибка записи видео');
  } finally {
    mediaBusy = false;
    setCameraStatus(mediaRecording ? 'Идёт запись…' : (streamConnected ? '' : 'Источник не подключён'), streamConnected);
  }
}

$('#snapshotBtn').addEventListener('click', saveSnapshot);
$('#cameraRecordBtn')?.addEventListener('click', toggleMediaRecording);
$('#refreshMediaBtn')?.addEventListener('click', () => {
  loadMediaGallery(true).then(ok => {
    if (ok) showToast('Галерея обновлена');
  });
});
loadMediaGallery();

const DEFAULT_VOLUME = 0.35;
let audioContext = null;
let masterGain = null;
let audioNodes = [];
let audioTimer = null;

function prepareAudio() {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) throw new Error('Web Audio is unavailable');
  if (!audioContext) {
    audioContext = new AudioContextClass();
    masterGain = audioContext.createGain();
    masterGain.gain.value = DEFAULT_VOLUME;
    masterGain.connect(audioContext.destination);
  }
  if (audioContext.state === 'suspended') audioContext.resume();
  return audioContext;
}

function stopPreview() {
  clearInterval(audioTimer);
  audioTimer = null;
  const localAudio = $('#lullabyAudio');
  if (localAudio && !localAudio.paused) localAudio.pause();
  audioNodes.forEach(node => { try { node.stop(); } catch {} });
  audioNodes = [];
}

function playLullaby() {
  const context = prepareAudio();
  const oscillator = context.createOscillator();
  const envelope = context.createGain();
  const notes = [261.63, 329.63, 392, 329.63, 293.66, 349.23, 392, 349.23];
  const noteDuration = .62;
  const sequenceDuration = notes.length * noteDuration;
  oscillator.type = 'sine';
  oscillator.connect(envelope).connect(masterGain);
  const scheduleSequence = () => {
    const startAt = context.currentTime + .04;
    notes.forEach((note, index) => {
      const at = startAt + index * noteDuration;
      oscillator.frequency.setValueAtTime(note, at);
      envelope.gain.setValueAtTime(0, at);
      envelope.gain.linearRampToValueAtTime(.32, at + .07);
      envelope.gain.linearRampToValueAtTime(0, at + .52);
    });
  };
  scheduleSequence();
  oscillator.start();
  audioTimer = setInterval(scheduleSequence, sequenceDuration * 1000);
  audioNodes.push(oscillator);
}

let apiBase = localStorage.getItem('radio-nanny-api-url') || '';
let apiOnline = false;
let apiTimer = null;
let pollFails = 0;

function normalizeApiBase(value) {
  const trimmed = (value || '').trim().replace(/\/+$/, '');
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    if (!['http:', 'https:'].includes(parsed.protocol)) return '';
    // Тот же хост, что и страница — всегда ходим относительным /api/status
    if (parsed.origin === window.location.origin) return '';
    return trimmed;
  } catch {
    return '';
  }
}

apiBase = normalizeApiBase(apiBase);
if (apiBase) {
  localStorage.setItem('radio-nanny-api-url', apiBase);
  if ($('#apiUrl')) $('#apiUrl').value = apiBase;
} else {
  localStorage.removeItem('radio-nanny-api-url');
  if ($('#apiUrl')) $('#apiUrl').value = '';
}

function setDeviceConnection(online) {
  apiOnline = online;
  // Карточка в сайдбаре — постоянная заглушка «Устройство 1 / Онлайн».
  $('#deviceDot')?.classList.add('online');
  if ($('#deviceState')) $('#deviceState').textContent = 'Онлайн';
}

function applyDevicePayload(payload) {
  const aliases = {
    temp_c: ['temp_c', 'temperature', 'temperature_c'],
    humidity_pct: ['humidity_pct', 'humidity'],
    co2_ppm: ['co2_ppm', 'co2']
  };
  Object.entries(aliases).forEach(([key, possibleKeys]) => {
    const foundKey = possibleKeys.find(name => Object.hasOwn(payload, name));
    if (!foundKey) return;
    const raw = payload[foundKey];
    if (raw === undefined || raw === null || raw === '') return;
    if (typeof raw === 'number' && !Number.isFinite(raw)) return;
    setReading(key, raw, true);
  });

  if (Object.hasOwn(payload, 'light')) {
    const lightBtn = $('.control-tile[data-action="light"]');
    if (lightBtn) {
      const on = Boolean(payload.light);
      setControlState(lightBtn, on);
      cameraStage?.classList.toggle('light-on', on);
    }
  }
  if (Object.hasOwn(payload, 'autonight_enabled')) {
    applyAutoNightlightState(Boolean(payload.autonight_enabled));
  }
  if (Object.hasOwn(payload, 'lullaby')) {
    const lullabyBtn = $('.control-tile[data-action="lullaby"]');
    if (lullabyBtn) setControlState(lullabyBtn, Boolean(payload.lullaby));
  }
  if (
    Object.hasOwn(payload, 'alarm_enabled')
    || Object.hasOwn(payload, 'alarm_time')
    || Object.hasOwn(payload, 'alarm_ringing')
  ) {
    applyAlarmClockState(payload);
    if (payload.alarm_ringing) {
      showAlarmRingModal(payload);
    } else {
      alarmRingUiHidden = false;
      hideAlarmRingModal();
    }
  }

  const live = {};
  Object.keys(SENSOR_LIMITS).forEach(key => {
    const aliasesForKey = {
      temp_c: ['temp_c', 'temperature', 'temperature_c'],
      humidity_pct: ['humidity_pct', 'humidity'],
      co2_ppm: ['co2_ppm', 'co2']
    }[key];
    const foundKey = aliasesForKey.find(name => Object.hasOwn(payload, name));
    if (!foundKey) return;
    const raw = Number(payload[foundKey]);
    if (Number.isFinite(raw)) live[key] = raw;
  });
  evaluateSensorAlarms(live);
}

function statusEndpoint() {
  // Пустой apiBase = тот же хост, с которого открыт сайт (Raspberry Pi).
  return apiBase ? `${apiBase}/api/status` : '/api/status';
}

function reportEndpoint() {
  return apiBase ? `${apiBase}/api/reports/today` : '/api/reports/today';
}

function formatReportValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

function drawReportChart(key, series) {
  const path = $(`[data-report-chart="${key}"]`);
  if (!path) return;
  const values = (series || [])
    .map(point => Number(point?.v))
    .filter(value => Number.isFinite(value));
  const span = key === 'humidity_pct' ? 2 : key === 'co2_ppm' ? 80 : 0.6;
  path.setAttribute('d', linePathFromValues(values, 640, 120, span));
}

function applyDayReport(payload) {
  if (!payload || typeof payload !== 'object') return;
  const label = $('#reportDateLabel');
  if (label && payload.date) {
    try {
      const date = new Date(`${payload.date}T12:00:00`);
      label.textContent = date.toLocaleDateString('ru-RU', {
        day: 'numeric',
        month: 'long',
        year: 'numeric'
      });
    } catch {
      label.textContent = payload.date;
    }
  }

  const reportLive = {};
  ['temp_c', 'humidity_pct', 'co2_ppm'].forEach(key => {
    const block = payload[key] || {};
    const current = $(`[data-report="${key}"]`);
    const min = $(`[data-report-min="${key}"]`);
    const max = $(`[data-report-max="${key}"]`);
    if (current) current.textContent = formatReportValue(block.current);
    if (min) min.textContent = formatReportValue(block.min);
    if (max) max.textContent = formatReportValue(block.max);
    drawReportChart(key, block.series || []);
    if (block.current != null && Number.isFinite(Number(block.current))) {
      reportLive[key] = Number(block.current);
    } else {
      setMetricAlarmVisual(key, Boolean(alarmActive[key]));
    }
  });
  if (Object.keys(reportLive).length) evaluateSensorAlarms(reportLive);
}

async function loadDayReport() {
  try {
    const response = await fetch(reportEndpoint(), { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    applyDayReport(await response.json());
  } catch {
    // keep previous report values
  }
}

function startReportPolling() {
  clearInterval(reportTimer);
  loadDayReport();
  reportTimer = setInterval(loadDayReport, 30000);
}

function stopReportPolling() {
  clearInterval(reportTimer);
  reportTimer = null;
}

function ensureReportsForView(view) {
  if (view === 'reports') startReportPolling();
  else stopReportPolling();
}

const hashView = location.hash.replace('#', '');
setView(['reports', 'recordings', 'settings'].includes(hashView) ? hashView : 'home');

async function pollDevice(showFailure = false) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 4500);
  try {
    const response = await fetch(statusEndpoint(), { cache: 'no-store', signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    applyDevicePayload(payload);
    pollFails = 0;
    setDeviceConnection(true);
    return true;
  } catch {
    pollFails += 1;
    setDeviceConnection(false);
    // Не мигаем «нет данных» на каждом сбое — только после нескольких подряд.
    if (pollFails >= 3) restoreEmptyReadings();
    if (showFailure) showToast('Не получилось получить /api/status. Проверь адрес, работу программы и доступ браузера к API.');
    return false;
  } finally {
    clearTimeout(timeout);
  }
}

function startPolling(announce = false) {
  clearInterval(apiTimer);
  pollFails = 0;
  pollDevice(announce).then(connected => {
    if (announce && connected) showToast('Показания устройства подключены.');
  });
  apiTimer = setInterval(() => pollDevice(false), 4000);
}

$('#deviceForm').addEventListener('submit', event => {
  event.preventDefault();
  const value = $('#apiUrl').value.trim().replace(/\/+$/, '');
  if (!value) {
    apiBase = '';
    localStorage.removeItem('radio-nanny-api-url');
    startPolling(true);
    showToast('Показания с этого устройства.');
    return;
  }
  try {
    const parsed = new URL(value);
    if (!['http:', 'https:'].includes(parsed.protocol)) throw new Error('Unsupported protocol');
  } catch {
    showToast('Укажи полный адрес API, например http://192.168.4.1:5000');
    return;
  }
  apiBase = normalizeApiBase(value);
  if (apiBase) localStorage.setItem('radio-nanny-api-url', apiBase);
  else localStorage.removeItem('radio-nanny-api-url');
  startPolling(true);
  showToast(apiBase ? 'Подключено к удалённому API.' : 'Показания с этого устройства.');
});

function controlEndpoint() {
  return apiBase ? `${apiBase}/api/control` : '/api/control';
}

async function sendCommand(action, enabled, extra = {}) {
  try {
    const response = await fetch(controlEndpoint(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, enabled, ...extra })
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return true;
  } catch {
    showToast('Не удалось отправить команду. Проверь подключение к контроллеру.');
    return false;
  }
}

function setControlState(button, enabling) {
  button.setAttribute('aria-pressed', String(enabling));
  const state = button.querySelector('.control-state');
  if (!state) return;
  const action = button.dataset.action;
  if (action === 'lullaby') state.textContent = enabling ? 'Играет' : 'Выключена';
  else if (action === 'light') state.textContent = enabling ? 'Включён' : 'Выключен';
  else if (action === 'alarm') state.textContent = enabling ? (button.dataset.alarmTime || 'Включён') : 'Выключен';
  else state.textContent = enabling ? 'Включён' : 'Выключен';
}

function alarmEndpoint() {
  return apiBase ? `${apiBase}/api/alarm` : '/api/alarm';
}

function formatAlarmClock(hour, minute) {
  if (!Number.isFinite(Number(hour)) || !Number.isFinite(Number(minute))) return '';
  return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`;
}

function applyAlarmClockState(payload = {}) {
  const button = $('.control-tile[data-action="alarm"]');
  if (!button) return;
  const enabled = Boolean(payload.alarm_enabled);
  const time = payload.alarm_time || formatAlarmClock(payload.alarm_hour, payload.alarm_minute);
  button.dataset.alarmTime = time || '';
  setControlState(button, enabled);
  if (enabled && time) {
    const state = button.querySelector('.control-state');
    if (state) state.textContent = time;
  }
}

async function loadAlarmClock() {
  try {
    const response = await fetch(alarmEndpoint(), { cache: 'no-store' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'Не удалось прочитать будильник');
    applyAlarmClockState(data);
    return data;
  } catch {
    return null;
  }
}

function openAlarmSetupDialog(data = {}) {
  const dialog = $('#alarmSetupDialog');
  const input = $('#alarmTimeInput');
  const deleteBtn = $('#alarmDeleteBtn');
  const hint = $('#alarmSetupHint');
  if (!dialog || !input) return;
  const enabled = Boolean(data.alarm_enabled);
  const time = data.alarm_time || formatAlarmClock(data.alarm_hour, data.alarm_minute) || '07:30';
  input.value = time;
  if (deleteBtn) deleteBtn.hidden = !enabled;
  if (hint) {
    hint.textContent = enabled
      ? `Сейчас заведён на ${time}. Можно изменить или удалить.`
      : 'Выберите время сигнала на BabyBox.';
  }
  if (typeof dialog.showModal === 'function') dialog.showModal();
  else dialog.setAttribute('open', '');
}

function closeAlarmSetupDialog() {
  const dialog = $('#alarmSetupDialog');
  if (!dialog) return;
  if (typeof dialog.close === 'function') dialog.close();
  else dialog.removeAttribute('open');
}

let alarmRingUiHidden = false;

function showAlarmRingModal(payload = {}) {
  const modal = $('#alarmRingModal');
  if (!modal || alarmRingUiHidden) return;
  const time = payload.alarm_time || formatAlarmClock(payload.alarm_hour, payload.alarm_minute) || '--:--';
  const timeEl = $('#alarmRingTime');
  if (timeEl) timeEl.textContent = time;
  modal.hidden = false;
}

function hideAlarmRingModal({ remember = false } = {}) {
  const modal = $('#alarmRingModal');
  if (modal) modal.hidden = true;
  if (remember) alarmRingUiHidden = true;
}

async function postAlarmAction(body) {
  const response = await fetch(alarmEndpoint(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  applyAlarmClockState(data);
  return data;
}

$$('.control-tile:not(:disabled)').forEach(button => {
  button.addEventListener('click', async () => {
    const action = button.dataset.action;
    if (action === 'alarm') {
      const data = await loadAlarmClock();
      openAlarmSetupDialog(data || {});
      return;
    }
    const enabling = button.getAttribute('aria-pressed') !== 'true';

    if (action === 'light') {
      try {
        const response = await fetch(controlEndpoint(), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action, enabled: enabling })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        const on = Object.hasOwn(data, 'light') ? Boolean(data.light) : enabling;
        setControlState(button, on);
        cameraStage?.classList.toggle('light-on', on);
        if (Object.hasOwn(data, 'autonight_enabled')) {
          applyAutoNightlightState(Boolean(data.autonight_enabled));
        }
        addEvent(`Ночник: ${on ? 'включено' : 'выключено'}`, 'Команда отправлена устройству', on ? 'green' : '');
      } catch (error) {
        showToast(error.message || 'Не удалось переключить ночник.');
      }
      return;
    }

    if (action === 'lullaby') {
      // Sound plays on Raspberry Pi speakers — not in this browser.
      stopPreview();
      try { lullabyAudio?.pause(); } catch { /* ignore */ }
      try {
        const response = await fetch(controlEndpoint(), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'lullaby', enabled: enabling })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || data.lullaby_error || `HTTP ${response.status}`);
        const on = Object.hasOwn(data, 'lullaby') ? Boolean(data.lullaby) : Boolean(data.enabled);
        setControlState(button, on);
        addEvent(
          `Колыбельная: ${on ? 'играет' : 'выключено'}`,
          on ? 'Воспроизведение на BabyBox (динамики)' : 'Остановлено на BabyBox',
          on ? 'green' : ''
        );
      } catch (error) {
        showToast(error.message || 'Не удалось управлять колыбельной на BabyBox.');
      }
      return;
    }

    if (apiOnline) {
      const accepted = await sendCommand(action, enabling, { volume: Math.round(DEFAULT_VOLUME * 100) });
      if (!accepted) return;
    }

    setControlState(button, enabling);
    addEvent(`Ночник: ${enabling ? 'включено' : 'выключено'}`, apiOnline ? 'Команда отправлена устройству' : 'Изменение в интерфейсе', enabling ? 'green' : '');
  });
});

setDeviceConnection(false);
startPolling(false);

// Настройки владельца, выбранной мелодии и локальная блокировка панели.
const profileForm = $('#profileForm');
const profileAvatarInput = $('#profileAvatar');
const profileAvatarPreview = $('#profileAvatarPreview');
const profileAvatarFallback = $('#profileAvatarFallback');
const profileEditBtn = $('#profileEditBtn');
const profileCancelBtn = $('#profileCancelBtn');
const profileSaveBtn = $('#profileSaveBtn');
let selectedAvatarFile = null;
let profileSnapshot = null;
let profileEditing = true;

function setFormStatus(id, message, error = false) {
  const target = $(id);
  if (!target) return;
  const text = message || '';
  target.textContent = text;
  target.hidden = !text;
  target.classList.toggle('is-error', error);
}

function profileHasContent(profile = {}) {
  return Boolean(
    String(profile.first_name || '').trim()
    || String(profile.last_name || '').trim()
    || String(profile.email || '').trim()
    || profile.avatar_url
    || profile.avatar
  );
}

function applyProfileFields(profile = {}) {
  $('#profileFirstName').value = profile.first_name || '';
  $('#profileLastName').value = profile.last_name || '';
  $('#profileEmail').value = profile.email || '';
  if (profile.avatar_url) {
    profileAvatarPreview.src = `${profile.avatar_url}${profile.avatar_url.includes('?') ? '&' : '?'}t=${Date.now()}`;
    profileAvatarPreview.hidden = false;
    profileAvatarFallback.hidden = true;
  } else {
    profileAvatarPreview.removeAttribute('src');
    profileAvatarPreview.hidden = true;
    profileAvatarFallback.hidden = false;
  }
}

function setProfileEditing(enabled, { hasSaved = Boolean(profileSnapshot) } = {}) {
  profileEditing = enabled;
  profileForm?.classList.toggle('is-readonly', !enabled);
  ['#profileFirstName', '#profileLastName', '#profileEmail'].forEach(selector => {
    const input = $(selector);
    if (!input) return;
    input.readOnly = !enabled;
    input.disabled = false;
  });
  if (profileAvatarInput) profileAvatarInput.disabled = !enabled;
  if (profileSaveBtn) profileSaveBtn.hidden = !enabled;
  if (profileCancelBtn) profileCancelBtn.hidden = !enabled || !hasSaved;
  if (profileEditBtn) profileEditBtn.hidden = enabled || !hasSaved;
}

async function loadProfile() {
  try {
    const response = await fetch('/api/profile', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось прочитать профиль');
    const profile = data.profile || {};
    selectedAvatarFile = null;
    if (profileAvatarInput) profileAvatarInput.value = '';
    const hasContent = data.saved === true || profileHasContent(profile);
    profileSnapshot = hasContent ? {
      first_name: profile.first_name || '',
      last_name: profile.last_name || '',
      email: profile.email || '',
      avatar_url: profile.avatar_url || null,
    } : null;
    applyProfileFields(profileSnapshot || {});
    // Пустой профиль сразу открыт для ввода; заполненный — через «Редактировать».
    setProfileEditing(!hasContent, { hasSaved: hasContent });
    setFormStatus('#profileSaveStatus', '');
  } catch (error) {
    profileSnapshot = null;
    setProfileEditing(true, { hasSaved: false });
    setFormStatus('#profileSaveStatus', error.message || 'Папка профиля недоступна — данные не сохранены.', true);
  }
}

profileEditBtn?.addEventListener('click', () => {
  setProfileEditing(true, { hasSaved: Boolean(profileSnapshot) });
  setFormStatus('#profileSaveStatus', '');
  $('#profileFirstName')?.focus();
});

profileCancelBtn?.addEventListener('click', () => {
  selectedAvatarFile = null;
  if (profileAvatarInput) profileAvatarInput.value = '';
  applyProfileFields(profileSnapshot || {});
  setProfileEditing(false, { hasSaved: Boolean(profileSnapshot) });
  setFormStatus('#profileSaveStatus', '');
});

profileAvatarInput?.addEventListener('change', () => {
  if (!profileEditing) return;
  selectedAvatarFile = profileAvatarInput.files?.[0] || null;
  if (!selectedAvatarFile) return;
  if (selectedAvatarFile.size > 4 * 1024 * 1024) {
    selectedAvatarFile = null;
    profileAvatarInput.value = '';
    showToast('Размер фото не должен превышать 4 МБ.');
    return;
  }
  profileAvatarPreview.src = URL.createObjectURL(selectedAvatarFile);
  profileAvatarPreview.hidden = false;
  profileAvatarFallback.hidden = true;
});

profileForm?.addEventListener('submit', async event => {
  event.preventDefault();
  if (!profileEditing) return;
  const body = new FormData(profileForm);
  if (selectedAvatarFile) body.set('avatar', selectedAvatarFile);
  profileSaveBtn.disabled = true;
  try {
    const response = await fetch('/api/profile', { method: 'POST', body });
    const data = await response.json();
    if (!response.ok || !data.saved) throw new Error(data.error || 'Профиль не сохранён');
    selectedAvatarFile = null;
    if (profileAvatarInput) profileAvatarInput.value = '';
    const profile = data.profile || {};
    profileSnapshot = {
      first_name: profile.first_name || '',
      last_name: profile.last_name || '',
      email: profile.email || '',
      avatar_url: profile.avatar_url || null,
    };
    applyProfileFields(profileSnapshot);
    const hasContent = profileHasContent(profileSnapshot);
    setProfileEditing(!hasContent, { hasSaved: hasContent });
    setFormStatus('#profileSaveStatus', '');
    showToast('Данные владельца сохранены на BabyBox.');
  } catch (error) {
    setFormStatus('#profileSaveStatus', error.message || 'Не удалось сохранить профиль.', true);
  } finally {
    profileSaveBtn.disabled = false;
  }
});

let lullabyChoices = [];
let defaultLullaby = null;
const lullabyAudio = $('#lullabyAudio');

function setDefaultLullaby(filename) {
  defaultLullaby = filename;
  const selected = lullabyChoices.find(item => item.name === filename) || lullabyChoices[0];
  if (selected && lullabyAudio) {
    lullabyAudio.src = selected.url;
    lullabyAudio.load();
  }
  $$('.lullaby-choice').forEach(card => {
    const isDefault = card.dataset.file === filename;
    card.classList.toggle('is-default', isDefault);
    const badge = $('.lullaby-default-badge', card);
    if (badge) badge.hidden = !isDefault;
  });
}

async function loadLullabyChoices() {
  const list = $('#lullabyList');
  if (!list) return;
  try {
    const response = await fetch('/api/sounds', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось загрузить мелодии');
    lullabyChoices = data.sounds || [];
    list.replaceChildren();
    if (!lullabyChoices.length) {
      list.innerHTML = '<div class="empty-state">Аудиофайлы не найдены в папке sounds.</div>';
      return;
    }
    lullabyChoices.forEach((sound) => {
      const card = document.createElement('article');
      card.className = 'lullaby-choice';
      card.dataset.file = sound.name;
      const top = document.createElement('div');
      top.className = 'lullaby-choice-top';
      const title = document.createElement('b');
      const titles = {
        'lullaby-stars.wav': 'Звёзды',
        'lullaby-moon.wav': 'Лунный свет',
        'lullaby-dream.wav': 'Тихий сон',
        'lullaby-angels.mp3': 'Ангелы',
        'lullaby-clouds.mp3': 'Облака',
        'lullaby-sleep.mp3': 'Сон',
      };
      title.textContent = titles[sound.name] || sound.name.replace(/[-_.]/g, ' ');
      const badge = document.createElement('small');
      badge.className = 'lullaby-default-badge';
      badge.textContent = 'По умолчанию';
      badge.hidden = true;
      top.append(title, badge);
      const preview = document.createElement('button');
      preview.type = 'button'; preview.className = 'button button-secondary'; preview.textContent = 'Прослушать';
      preview.addEventListener('click', async () => {
        lullabyAudio.src = sound.url;
        try { lullabyAudio.currentTime = 0; await lullabyAudio.play(); }
        catch { showToast('Не удалось воспроизвести аудиофайл.'); }
      });
      const makeDefault = document.createElement('button');
      makeDefault.type = 'button'; makeDefault.className = 'button button-primary'; makeDefault.textContent = 'Выбрать по умолчанию';
      makeDefault.addEventListener('click', async () => {
        try {
          const saved = await fetch('/api/sounds', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file: sound.name }) });
          const result = await saved.json();
          if (!saved.ok || !result.saved) throw new Error(result.error || 'Не удалось сохранить мелодию');
          setDefaultLullaby(sound.name);
          showToast('Мелодия сохранена по умолчанию.');
        } catch (error) { showToast(error.message || 'Не удалось сохранить мелодию.'); }
      });
      card.append(top, preview, makeDefault);
      list.append(card);
    });
    defaultLullaby = data.default || lullabyChoices[0].name;
    setDefaultLullaby(defaultLullaby);
  } catch (error) {
    list.innerHTML = '';
    const message = document.createElement('div');
    message.className = 'empty-state'; message.textContent = error.message || 'Не удалось загрузить аудиофайлы.';
    list.append(message);
  }
}

lullabyAudio?.addEventListener('ended', () => {
  // Settings preview only — main-screen lullaby plays on the Pi.
  stopPreview();
});

function applyNotificationsState(enabled) {
  localStorage.setItem('radio-nanny-security-notifications', enabled ? '1' : '0');
  ['#securityNotificationsBtn', '#securityNotificationsBtnDetail'].forEach(selector => {
    const btn = $(selector);
    if (!btn) return;
    btn.setAttribute('aria-checked', String(enabled));
  });
  if (!enabled) {
    clearAlarmPopups();
  } else {
    Object.keys(SENSOR_LIMITS).forEach(key => {
      if (!alarmActive[key] || alarmDismissed[key]) return;
      const value = latestSensorValues[key];
      if (!Number.isFinite(value)) return;
      const kind = alarmKindFor(key, value);
      if (kind) showAlarmPopup(key, kind, value);
    });
  }
}

async function setSecurityNotifications(enabled, { persist = true } = {}) {
  applyNotificationsState(enabled);
  if (!persist) return;
  try {
    const response = await fetch('/api/notifications', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.saved) throw new Error(data.error || 'Уведомления не сохранены');
    if (typeof data.enabled === 'boolean') applyNotificationsState(data.enabled);
  } catch (error) {
    showToast(error.message || 'Не удалось сохранить уведомления на BabyBox.');
  }
}

async function loadNotifications() {
  applyNotificationsState(localStorage.getItem('radio-nanny-security-notifications') === '1');
  try {
    const response = await fetch('/api/notifications', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось прочитать уведомления');
    if (typeof data.enabled === 'boolean') applyNotificationsState(data.enabled);
  } catch {
    // Локальный кэш уже применён.
  }
}

['#securityNotificationsBtn', '#securityNotificationsBtnDetail'].forEach(selector => {
  $(selector)?.addEventListener('click', event => {
    event.stopPropagation();
    const enabled = $(selector).getAttribute('aria-checked') !== 'true';
    setSecurityNotifications(enabled);
    setSettingsPane('notifications');
  });
});

loadNotifications();
loadAlarmClock();

$('#alarmSetupClose')?.addEventListener('click', () => closeAlarmSetupDialog());
$('#alarmSetupDialog')?.addEventListener('cancel', event => {
  event.preventDefault();
  closeAlarmSetupDialog();
});
$('#alarmSaveBtn')?.addEventListener('click', async () => {
  const input = $('#alarmTimeInput');
  const value = (input?.value || '').trim();
  if (!/^\d{2}:\d{2}$/.test(value)) {
    showToast('Укажите время будильника.');
    return;
  }
  const [hour, minute] = value.split(':').map(Number);
  try {
    await postAlarmAction({ action: 'set', hour, minute, enabled: true });
    closeAlarmSetupDialog();
    showToast(`Будильник на ${value}`);
    addEvent('Будильник заведён', `Сигнал в ${value}`, 'green');
  } catch (error) {
    showToast(error.message || 'Не удалось сохранить будильник.');
  }
});
$('#alarmDeleteBtn')?.addEventListener('click', async () => {
  try {
    await postAlarmAction({ action: 'delete' });
    closeAlarmSetupDialog();
    showToast('Будильник удалён');
    addEvent('Будильник удалён', 'Сигнал отключён');
  } catch (error) {
    showToast(error.message || 'Не удалось удалить будильник.');
  }
});
$('#alarmDismissBtn')?.addEventListener('click', async () => {
  try {
    await postAlarmAction({ action: 'dismiss' });
    alarmRingUiHidden = false;
    hideAlarmRingModal();
    showToast('Будильник отключён');
    addEvent('Будильник отключён', 'Сигнал остановлен, будильник снят');
  } catch (error) {
    showToast(error.message || 'Не удалось отключить будильник.');
  }
});
$('#alarmSnoozeBtn')?.addEventListener('click', async () => {
  try {
    await postAlarmAction({ action: 'snooze', minutes: 5 });
    alarmRingUiHidden = false;
    hideAlarmRingModal();
    showToast('Отложено на 5 минут');
    addEvent('Будильник отложен', 'Повтор через 5 минут', 'green');
  } catch (error) {
    showToast(error.message || 'Не удалось отложить будильник.');
  }
});
$('#alarmRingClose')?.addEventListener('click', () => hideAlarmRingModal({ remember: true }));
$('#alarmRingBackdrop')?.addEventListener('click', () => hideAlarmRingModal({ remember: true }));

async function loadPinStatus() {
  try {
    const response = await fetch('/api/pin/status', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'PIN-хранилище недоступно');
    $('#currentPinField').hidden = !data.configured;
    setFormStatus('#pinSaveStatus', data.configured ? 'PIN настроен. Для замены укажите текущий код.' : 'Задайте PIN из 4–8 цифр для блокировки панели.');
  } catch (error) {
    setFormStatus('#pinSaveStatus', error.message || 'Папка безопасности недоступна.', true);
  }
}

$('#pinForm')?.addEventListener('submit', async event => {
  event.preventDefault();
  const pin = $('#newPin').value;
  if (pin !== $('#confirmPin').value) {
    setFormStatus('#pinSaveStatus', 'PIN-коды не совпадают.', true);
    return;
  }
  try {
    const response = await fetch('/api/pin/set', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pin, current_pin: $('#currentPin').value }) });
    const data = await response.json();
    if (!response.ok || !data.saved) throw new Error(data.error || 'Не удалось сохранить PIN');
    $('#pinForm').reset();
    await loadPinStatus();
    showToast('PIN-код сохранён.');
  } catch (error) { setFormStatus('#pinSaveStatus', error.message || 'Не удалось сохранить PIN.', true); }
});

const lockScreen = $('#lockScreen');
let lockPurpose = 'panel';
let developerEnabled = false;
let developerStatsTimer = null;
let developerSshTimer = null;
let developerSshHistory = [];
let developerSshHistoryIndex = -1;
let developerSshHistoryDraft = '';
let developerVncUrl = null;
let developerDeviceIp = null;

function openLockScreen({ purpose = 'panel', title, subtitle, submitLabel, cancellable = false } = {}) {
  lockPurpose = purpose;
  $('#lockTitle').textContent = title || (purpose === 'developer' ? 'Режим разработчика' : 'Панель заблокирована');
  $('#lockSubtitle').textContent = subtitle || (purpose === 'developer'
    ? 'Введите пароль разработчика, чтобы продолжить.'
    : 'Введите PIN-код, чтобы продолжить.');
  $('#unlockSubmitBtn').textContent = submitLabel || (purpose === 'developer' ? 'Подтвердить' : 'Разблокировать');
  $('#unlockCancelBtn').hidden = !cancellable;
  lockScreen.hidden = false;
  if (purpose === 'panel') document.body.dataset.locked = 'true';
  $('#unlockPin').value = '';
  $('#unlockStatus').textContent = '';
  $('#unlockPin').focus();
}

function closeLockScreen({ unlockPanel = false } = {}) {
  lockScreen.hidden = true;
  $('#unlockPin').value = '';
  $('#unlockStatus').textContent = '';
  $('#unlockCancelBtn').hidden = true;
  if (unlockPanel || lockPurpose === 'panel') document.body.dataset.locked = 'false';
  lockPurpose = 'panel';
}

$('#lockBtn')?.addEventListener('click', async () => {
  try {
    const response = await fetch('/api/pin/status', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok || !data.configured) {
      showToast(data.error || 'Сначала задайте PIN в Настройках.');
      setView('settings'); setSettingsPane('pin'); await loadPinStatus();
      return;
    }
    openLockScreen({ purpose: 'panel' });
  } catch { showToast('PIN-хранилище недоступно на устройстве.'); }
});

$('#unlockCancelBtn')?.addEventListener('click', () => {
  if (lockPurpose === 'panel') return;
  closeLockScreen();
});

$('#unlockForm')?.addEventListener('submit', async event => {
  event.preventDefault();
  const pin = $('#unlockPin').value;
  try {
    if (lockPurpose === 'developer-enable') {
      const response = await fetch('/api/developer', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: true, password: pin }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.saved || !data.enabled) throw new Error(data.error || 'Пароль не подошёл');
      closeLockScreen();
      applyDeveloperState(true);
      setSettingsPane('developer');
      syncDeveloperPane();
      showToast('Режим разработчика включён.');
      return;
    }
    if (lockPurpose === 'developer-shutdown') {
      const response = await fetch('/api/developer/shutdown', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: pin }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось выключить устройство');
      closeLockScreen();
      showToast(data.message || 'Выключение начато…');
      return;
    }
    const response = await fetch('/api/pin/verify', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pin }) });
    const data = await response.json();
    if (!response.ok || !data.unlocked) throw new Error(data.error || 'PIN-код не подошёл');
    closeLockScreen({ unlockPanel: true });
  } catch (error) {
    $('#unlockStatus').textContent = error.message || 'PIN-код не подошёл.';
    $('#unlockPin').value = '';
    $('#unlockPin').focus();
  }
});

$('#unlockPin')?.addEventListener('keydown', event => {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  $('#unlockForm')?.requestSubmit();
});

$$('.pin-pad [data-pin-digit]').forEach(button => button.addEventListener('click', () => {
  const input = $('#unlockPin');
  if (input.value.length < 8) input.value += button.dataset.pinDigit;
  input.focus();
}));
$$('.pin-pad [data-pin-action="clear"]').forEach(button => button.addEventListener('click', () => {
  $('#unlockPin').value = '';
  $('#unlockPin').focus();
}));
$$('.pin-pad [data-pin-action="backspace"]').forEach(button => button.addEventListener('click', () => {
  $('#unlockPin').value = $('#unlockPin').value.slice(0, -1);
  $('#unlockPin').focus();
}));

function applyDeveloperState(enabled) {
  developerEnabled = !!enabled;
  localStorage.setItem('radio-nanny-developer-mode', developerEnabled ? '1' : '0');
  ['#developerModeBtn'].forEach(selector => {
    const btn = $(selector);
    if (!btn) return;
    btn.setAttribute('aria-checked', String(developerEnabled));
  });
  syncDeveloperPane();
}

function stopDeveloperStats() {
  if (developerStatsTimer) {
    clearInterval(developerStatsTimer);
    developerStatsTimer = null;
  }
  stopDeveloperSshPolling();
}

function stopDeveloperSshPolling() {
  if (developerSshTimer) {
    clearInterval(developerSshTimer);
    developerSshTimer = null;
  }
}

function setDeveloperSshConnected(connected) {
  const input = $('#developerSshInput');
  const send = $('#developerSshSendBtn');
  const connectBtn = $('#developerSshConnectBtn');
  const disconnectBtn = $('#developerSshDisconnectBtn');
  if (input) input.disabled = !connected;
  if (send) send.disabled = !connected;
  if (connectBtn) connectBtn.hidden = !!connected;
  if (disconnectBtn) disconnectBtn.hidden = !connected;
  if (!connected) stopDeveloperSshPolling();
}

function appendDeveloperSshOutput(text) {
  if (!text) return;
  const out = $('#developerSshOut');
  if (!out) return;
  out.textContent += text;
  if (out.textContent.length > 20000) out.textContent = out.textContent.slice(-16000);
  out.scrollTop = out.scrollHeight;
}

async function pollDeveloperSsh() {
  if (!developerEnabled) return;
  try {
    const response = await fetch('/api/developer/ssh', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'SSH недоступен');
    appendDeveloperSshOutput(data.output || '');
    setDeveloperSshConnected(!!data.connected);
    if (!data.connected) stopDeveloperSshPolling();
  } catch {
    stopDeveloperSshPolling();
  }
}

function startDeveloperSshPolling() {
  stopDeveloperSshPolling();
  developerSshTimer = setInterval(() => { void pollDeveloperSsh(); }, 700);
  void pollDeveloperSsh();
}

function syncDeveloperPane() {
  const locked = $('#developerLocked');
  const body = $('#developerBody');
  const shutdownBtn = $('#developerShutdownBtn');
  if (locked) locked.hidden = developerEnabled;
  if (body) body.hidden = !developerEnabled;
  if (shutdownBtn) shutdownBtn.hidden = !developerEnabled;
  if (!developerEnabled) {
    stopDeveloperStats();
    setDeveloperSshConnected(false);
    void fetch('/api/developer/ssh', { method: 'DELETE' }).catch(() => {});
    return;
  }
  const pane = $('.settings-pane[data-pane="developer"]');
  if (pane?.classList.contains('active')) {
    void loadDeveloperSystem();
    if (!developerStatsTimer) {
      developerStatsTimer = setInterval(() => {
        if (!$('.settings-pane[data-pane="developer"]')?.classList.contains('active')) {
          stopDeveloperStats();
          return;
        }
        void loadDeveloperSystem();
      }, 2500);
    }
  } else {
    stopDeveloperStats();
  }
}

function setMeter(barId, labelId, pct, labelText) {
  const bar = $(barId);
  const label = $(labelId);
  const value = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
  if (bar) bar.style.width = `${value}%`;
  if (label) label.textContent = labelText;
}

async function loadDeveloperSystem() {
  if (!developerEnabled) return;
  try {
    const response = await fetch('/api/developer/system', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось получить состояние системы');

    const temp = data.cpu_temp_c;
    $('#developerCpuTemp').textContent = Number.isFinite(temp) ? temp.toFixed(1) : '—';
    $('#developerCpuTempNote').textContent = Number.isFinite(temp)
      ? (temp >= 75 ? 'Горячо' : temp >= 60 ? 'Тёпло' : 'Норма')
      : 'Нет данных';

    const cpu = data.cpu_usage_pct;
    setMeter('#developerCpuUsageBar', '#developerCpuUsageLabel', cpu, Number.isFinite(cpu) ? `${cpu.toFixed(0)}%` : '—');

    const ram = data.ram || {};
    setMeter('#developerRamBar', '#developerRamLabel', ram.used_pct, Number.isFinite(ram.used_pct) ? `${ram.used_pct.toFixed(0)}%` : '—');
    $('#developerRamNote').textContent = ram.used_label && ram.total_label
      ? `${ram.used_label} из ${ram.total_label} · свободно ${ram.free_label || '—'}`
      : 'Нет данных';

    const disk = data.disk || {};
    setMeter('#developerDiskBar', '#developerDiskLabel', disk.used_pct, Number.isFinite(disk.used_pct) ? `${disk.used_pct.toFixed(0)}%` : '—');
    $('#developerDiskNote').textContent = disk.free_label && disk.total_label
      ? `Свободно ${disk.free_label} из ${disk.total_label}`
      : 'Нет данных';

    const pageIp = /^\d{1,3}(?:\.\d{1,3}){3}$/.test(location.hostname) ? location.hostname : null;
    developerDeviceIp = pageIp || data.ip || null;
    developerVncUrl = data.vnc_url
      || (developerDeviceIp ? `http://${developerDeviceIp}:6080/vnc.html?autoconnect=1&resize=scale` : null);
    $('#developerDeviceIp').textContent = developerDeviceIp || '—';
    $('#developerSshTarget').textContent = `admin@${developerDeviceIp || '—'}`;
    const vncBtn = $('#developerVncBtn');
    if (vncBtn && developerVncUrl) vncBtn.setAttribute('href', developerVncUrl);
    if (data.ssh) setDeveloperSshConnected(!!data.ssh.connected);
    if (typeof data.cooler_on === 'boolean') applyCoolerState(data.cooler_on);
    else if (typeof data.cooler === 'boolean') applyCoolerState(data.cooler);
    if (typeof data.sensors_exceed === 'boolean') applySensorsExceedState(data.sensors_exceed);
  } catch (error) {
    $('#developerCpuTempNote').textContent = error.message || 'Ошибка чтения';
  }
}

function applyCoolerState(enabled) {
  const btn = $('#developerCoolerBtn');
  if (!btn) return;
  btn.setAttribute('aria-checked', String(!!enabled));
}

async function setCoolerEnabled(enabled) {
  applyCoolerState(enabled);
  try {
    const response = await fetch('/api/developer/cooler', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      throw new Error(data.error || data.cooler_error || 'Кулер не переключился');
    }
    const on = typeof data.enabled === 'boolean' ? data.enabled
      : typeof data.cooler_on === 'boolean' ? data.cooler_on
      : enabled;
    applyCoolerState(on);
  } catch (error) {
    applyCoolerState(!enabled);
    showToast(error.message || 'Не удалось управлять кулером.');
  }
}

async function setDeveloperMode(enabled) {
  if (enabled) {
    openLockScreen({
      purpose: 'developer-enable',
      title: 'Тестирование',
      subtitle: 'Введите пароль, чтобы включить режим разработчика.',
      submitLabel: 'Включить',
      cancellable: true,
    });
    return;
  }
  applyDeveloperState(false);
  try {
    const response = await fetch('/api/developer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: false }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.saved) throw new Error(data.error || 'Режим разработчика не сохранён');
    if (typeof data.enabled === 'boolean') applyDeveloperState(data.enabled);
  } catch (error) {
    showToast(error.message || 'Не удалось сохранить режим разработчика на BabyBox.');
  }
}

async function loadDeveloperMode() {
  applyDeveloperState(localStorage.getItem('radio-nanny-developer-mode') === '1');
  try {
    const response = await fetch('/api/developer', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Не удалось прочитать режим разработчика');
    if (typeof data.enabled === 'boolean') applyDeveloperState(data.enabled);
  } catch {
    // Локальный кэш уже применён.
  }
}

$('#developerModeBtn')?.addEventListener('click', event => {
  event.stopPropagation();
  const enabled = $('#developerModeBtn').getAttribute('aria-checked') !== 'true';
  setDeveloperMode(enabled);
  if (!enabled) setSettingsPane('developer');
});

$('#developerShutdownBtn')?.addEventListener('click', () => {
  if (!developerEnabled) return;
  openLockScreen({
    purpose: 'developer-shutdown',
    title: 'Выключение устройства',
    subtitle: 'Введите пароль разработчика, чтобы выключить Raspberry Pi.',
    submitLabel: 'Выключить',
    cancellable: true,
  });
});

$('#developerSpeedBtn')?.addEventListener('click', async () => {
  if (!developerEnabled) return;
  const button = $('#developerSpeedBtn');
  const note = $('#developerSpeedNote');
  const value = $('#developerSpeedValue');
  if (!button || button.disabled) return;
  button.disabled = true;
  button.textContent = 'Замер…';
  if (note) note.textContent = 'Скачиваем тестовый файл…';
  try {
    const response = await fetch('/api/developer/speed', { method: 'POST' });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok || !Number.isFinite(data.mbps)) {
      throw new Error(data.error || 'Не удалось замерить скорость');
    }
    if (value) value.textContent = data.mbps.toFixed(1);
    if (note) note.textContent = `Загрузка · ${data.seconds} с`;
  } catch (error) {
    if (note) note.textContent = error.message || 'Ошибка замера';
  } finally {
    button.disabled = false;
    button.textContent = 'Замерить';
  }
});

$('#developerCoolerBtn')?.addEventListener('click', event => {
  event.stopPropagation();
  if (!developerEnabled) return;
  const enabled = $('#developerCoolerBtn').getAttribute('aria-checked') !== 'true';
  void setCoolerEnabled(enabled);
});

function applySensorsExceedState(enabled) {
  const btn = $('#developerSensorsExceedBtn');
  if (!btn) return;
  btn.setAttribute('aria-checked', String(!!enabled));
}

async function setSensorsExceedEnabled(enabled) {
  applySensorsExceedState(enabled);
  try {
    const response = await fetch('/api/developer/sensors-exceed', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!enabled }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось переключить тест датчиков');
    applySensorsExceedState(typeof data.enabled === 'boolean' ? data.enabled : enabled);
    // Reset dismiss flags so popups appear again on next status poll.
    Object.keys(SENSOR_LIMITS).forEach(key => { alarmDismissed[key] = false; });
    if (enabled) {
      showToast(data.mail_error
        ? `Датчики завышены, письмо не ушло: ${data.mail_error}`
        : 'Тест: датчики завышены. Три письма ушли на почту из профиля.');
    } else {
      clearAlarmPopups();
      showToast('Тест выключен — снова реальные значения.');
    }
  } catch (error) {
    applySensorsExceedState(!enabled);
    showToast(error.message || 'Не удалось переключить тест датчиков.');
  }
}

$('#developerSensorsExceedBtn')?.addEventListener('click', event => {
  event.stopPropagation();
  if (!developerEnabled) return;
  const enabled = $('#developerSensorsExceedBtn').getAttribute('aria-checked') !== 'true';
  void setSensorsExceedEnabled(enabled);
});

$('#developerVncBtn')?.addEventListener('click', event => {
  if (!developerEnabled) {
    event.preventDefault();
    return;
  }
  const hostIp = developerDeviceIp || (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(location.hostname) ? location.hostname : null);
  if (!hostIp) {
    event.preventDefault();
    showToast('Не удалось определить IP устройства.');
    return;
  }
  // Отдельный сервис noVNC на :6080 — панель :5000 не затрагивается.
  const url = `http://${hostIp}:6080/vnc.html?autoconnect=1&resize=scale`;
  developerVncUrl = url;
  event.currentTarget.setAttribute('href', url);
});

$('#developerSshConnectBtn')?.addEventListener('click', async () => {
  if (!developerEnabled) return;
  const out = $('#developerSshOut');
  if (out) out.textContent = '';
  try {
    const response = await fetch('/api/developer/ssh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'connect', host: developerDeviceIp || location.hostname }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось подключить SSH');
    appendDeveloperSshOutput(data.output || '');
    setDeveloperSshConnected(true);
    startDeveloperSshPolling();
    $('#developerSshInput')?.focus();
  } catch (error) {
    showToast(error.message || 'SSH не подключился.');
  }
});

$('#developerSshDisconnectBtn')?.addEventListener('click', async () => {
  try {
    await fetch('/api/developer/ssh', { method: 'DELETE' });
  } catch { /* ignore */ }
  setDeveloperSshConnected(false);
  appendDeveloperSshOutput('\n[отключено]\n');
});

function pushDeveloperSshHistory(command) {
  const value = String(command || '').trimEnd();
  if (!value) return;
  if (developerSshHistory[developerSshHistory.length - 1] !== value) {
    developerSshHistory.push(value);
    if (developerSshHistory.length > 200) developerSshHistory.shift();
  }
  developerSshHistoryIndex = -1;
  developerSshHistoryDraft = '';
}

function moveDeveloperSshHistory(direction) {
  const input = $('#developerSshInput');
  if (!input || input.disabled || !developerSshHistory.length) return;
  if (developerSshHistoryIndex === -1) {
    developerSshHistoryDraft = input.value;
    developerSshHistoryIndex = developerSshHistory.length;
  }
  const next = developerSshHistoryIndex + direction;
  if (next < 0) {
    developerSshHistoryIndex = 0;
    input.value = developerSshHistory[0] || '';
  } else if (next >= developerSshHistory.length) {
    developerSshHistoryIndex = -1;
    input.value = developerSshHistoryDraft;
  } else {
    developerSshHistoryIndex = next;
    input.value = developerSshHistory[developerSshHistoryIndex];
  }
  const end = input.value.length;
  input.setSelectionRange(end, end);
}

async function completeDeveloperSshInput() {
  const input = $('#developerSshInput');
  if (!input || input.disabled) return;
  try {
    const response = await fetch('/api/developer/ssh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'complete', input: input.value }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Автодополнение недоступно');
    const matches = Array.isArray(data.matches) ? data.matches : [];
    if (typeof data.completed === 'string' && data.completed !== input.value) {
      input.value = data.completed;
      const end = input.value.length;
      input.setSelectionRange(end, end);
    }
    if (matches.length > 1) {
      appendDeveloperSshOutput(`\n${matches.join('  ')}\n`);
    } else if (matches.length === 0) {
      appendDeveloperSshOutput('\n[нет совпадений]\n');
    }
  } catch (error) {
    appendDeveloperSshOutput(`\n[tab] ${error.message || 'сбой автодополнения'}\n`);
  }
}

$('#developerSshInput')?.addEventListener('keydown', event => {
  if (event.key === 'ArrowUp') {
    event.preventDefault();
    moveDeveloperSshHistory(-1);
    return;
  }
  if (event.key === 'ArrowDown') {
    event.preventDefault();
    moveDeveloperSshHistory(1);
    return;
  }
  if (event.key === 'Tab') {
    event.preventDefault();
    void completeDeveloperSshInput();
  }
});

$('#developerSshForm')?.addEventListener('submit', async event => {
  event.preventDefault();
  const input = $('#developerSshInput');
  if (!input || input.disabled) return;
  const command = input.value;
  pushDeveloperSshHistory(command);
  input.value = '';
  developerSshHistoryIndex = -1;
  developerSshHistoryDraft = '';
  try {
    const response = await fetch('/api/developer/ssh', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'input', input: command }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Команда не отправлена');
    startDeveloperSshPolling();
  } catch (error) {
    appendDeveloperSshOutput(`\n[ошибка] ${error.message || 'сбой ввода'}\n`);
  }
});

loadDeveloperMode();

loadLullabyChoices();
loadProfile();
loadPinStatus();
