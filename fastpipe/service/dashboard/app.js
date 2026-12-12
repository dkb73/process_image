'use strict';

import { VideoPlayer } from './fp-video.js';
import { DeviceCamera, deviceCameraProblem, listDeviceCameras } from './device-camera.js';

const DEVICE_CAM_ID = 'device-camera';      // the name of this device's camera in the session and in GET /presence
const SLOTS = 8;                            // camera slots of a session this page starts
const DEVICE_SLOT = 0;                      // the slot kept for this device's camera; the others take IP cameras and clips
const COLORS = ['#3b82f6', '#22a565', '#f08c2e', '#a855f7', '#e5484d', '#0fb5ae', '#d4a700', '#e0457b'];

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const esc = (t) => String(t).replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);

function toast(msg, ms = 3500) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast._h);
  toast._h = setTimeout(() => t.classList.remove('show'), ms);
}

const CLOCK = { hour: '2-digit', minute: '2-digit', second: '2-digit' };

// The zone times are shown in: fp_site_tz when someone set it, else this browser's own.
function siteTz() {
  return localStorage.getItem('fp_site_tz') || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

function fmtTime(isoOrDate, opts = {}) {
  const d = isoOrDate instanceof Date ? isoOrDate : new Date(isoOrDate);
  return new Intl.DateTimeFormat(undefined, { timeZone: siteTz(), ...opts }).format(d);
}

function todayLocal() {
  const now = new Date();
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: siteTz(), year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now);
  const y = parts.find((p) => p.type === 'year').value;
  const m = parts.find((p) => p.type === 'month').value;
  const d = parts.find((p) => p.type === 'day').value;
  return `${y}-${m}-${d}`;
}

let reportControls = null;

let config = { video: 'drawn', uploads: false, upload_max_mb: 512, standing: false };
let configReady = fetch('/config').then((r) => (r.ok ? r.json() : null)).then((c) => {
  if (c) config = { ...config, ...c };
}).catch(() => {});

class Hub {
  constructor() {
    this.ws = null;
    this.session = null;
    this.names = new Map();
    this.zones = {};
    this.cameras = [];
    this.connected = false;
    this.resultsOn = true;
    this.videoOn = new Set();
    this.lastByCam = new Map();
    this.liveSample = { known: null, unknown: null, at: null, partial: true, cameras: '' };
    this.listeners = new Set();
    this.enrollWs = null;
    this.uploadSession = null;
    this.device = null;           // this device's camera while it is a camera of a session this page started
    this.deviceSeq = 0;           // the next frame number of its slot: the numbers go on when it is used again
    this.pending = [];            // commands for a session of this page that is still starting
    this.videoPaused = false;     // the tab is out of view: no video is asked for until it is back
    this.deviceQuiet = false;     // the next "stopped" answers this page's own "stop": no message for it
  }

  on(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }
  emit() {
    for (const fn of this.listeners) fn();
  }

  connect() {
    if (this.ws && (this.ws.readyState === 0 || this.ws.readyState === 1)) return;
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    this.ws = new WebSocket(`${proto}://${location.host}/ws`);
    this.ws.binaryType = 'arraybuffer';
    this.ws.onopen = () => {
      this.connected = true;
      this.emit();
      this.setResults(this.resultsOn);
    };
    this.ws.onclose = () => {
      this.connected = false;
      this.session = null;
      if (this.ownSession() || this.device) {       // the session went with the socket
        this._dropOwn();
        toast('The connection to the service was lost; the cameras this page added were stopped.', 5000);
      }
      this.emit();
      setTimeout(() => this.connect(), 2000);
    };
    this.ws.onerror = () => { /* reconnect via onclose */ };
    this.ws.onmessage = (ev) => {
      if (typeof ev.data === 'string') this._text(JSON.parse(ev.data));
      else this._binary(ev.data);
    };
  }

  send(obj) {
    if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(obj));
  }

  setResults(on) {
    this.resultsOn = on;
    if (this.connected) this.send({ op: 'results', on });
  }

  setVideo(cam, on) {
    if (on) this.videoOn.add(cam);
    else this.videoOn.delete(cam);
    if (this.connected && !(on && this.videoPaused)) this.send({ op: 'video', cam, on });
  }

  syncVideoWants() {
    if (!this.connected || this.videoPaused) return;
    for (const cam of this.videoOn) this.send({ op: 'video', cam, on: true });
  }

  // The tab went out of view and stayed there: stop the video, which costs the GPU an encoder per watched camera
  // and nobody sees it. The wishes are kept, and asked for again when the tab is back.
  pauseVideo() {
    if (this.videoPaused) return;
    this.videoPaused = true;
    if (this.connected) for (const cam of this.videoOn) this.send({ op: 'video', cam, on: false });
  }

  resumeVideo() {
    if (!this.videoPaused) return;
    this.videoPaused = false;
    this.syncVideoWants();
  }

  _text(m) {
    if (m.event === 'session') this._session(m);
    else if (m.event === 'camera') this._camera(m);
    else if (m.event === 'zones_set') this._zonesSet(m);
    else if (m.event === 'name') { if (m.name) this.names.set(String(m.label), m.name); else this.names.delete(String(m.label)); }
    else if (m.event === 'results') { /* ack */ }
    else if (m.cam !== undefined && m.b !== undefined) this._result(m);
    else if (m.event === 'ready') this._ready(m);
    else if (m.event === 'error') {
      if (this.ownSession() && !this.session.ready) this._dropOwn();                  // the start was refused
      toast(m.message || 'Service error', 6000);
    }
    else if (m.event === 'enrolled' || m.event === 'enroll_failed') {
      let taken = false;
      for (const fn of this._enrollListeners) taken = fn(m) || taken;      // a screen that asked for it answers itself
      if (!taken) toast(m.event === 'enrolled' ? `Enrolled label ${m.label}` : `Enroll failed for label ${m.label}`, 5000);
    }
    else if (m.event === 'cameras_saved') toast('Camera list saved; pipeline restarting…');
    else if (m.event === 'stopped') {
      if (this.deviceQuiet) this.deviceQuiet = false;
      else {
        if (this.ownSession() || this.device) this._dropOwn();     // another page's start, or the pipeline ended
        toast('Pipeline stopped' + (m.reason ? ': ' + m.reason : m.code ? ` (exit code ${m.code})` : ''), 5000);
      }
    }
    this.emit();
  }

  _binListeners = new Set();
  _resultListeners = new Set();
  _enrollListeners = new Set();
  onEnroll(fn) {
    this._enrollListeners.add(fn);
    return () => this._enrollListeners.delete(fn);
  }
  onBinary(fn) {
    this._binListeners.add(fn);
    return () => this._binListeners.delete(fn);
  }
  onResult(fn) {
    this._resultListeners.add(fn);
    return () => this._resultListeners.delete(fn);
  }
  _binary(buf) {
    for (const fn of this._binListeners) fn(buf);
  }

  // ---------- cameras this page adds itself: a session it starts and owns, with SLOTS camera slots. Slot 0 is kept
  // for this device's camera (pushed video); an IP camera or a clip is attached to one of the others ("camera").
  // The session ends when this page closes. Not with a camera list (FP_CAMERAS): the service then runs its own
  // cameras and takes no other session.
  ownSession() {
    return !!(this.session && this.session.own);
  }

  _needOwn() {
    if (config.standing) throw new Error('The service runs a fixed list of cameras and takes no other session.');
    if (!this.connected) throw new Error('Not connected to the service.');
  }

  // `first`: the source of slot 1, when the first camera is not this device's
  _startOwn(first) {
    const sources = Array.from({ length: SLOTS }, () => null);
    sources[DEVICE_SLOT] = { id: DEVICE_CAM_ID };
    if (first) sources[1] = first;
    this.session = { own: true, ready: false };
    this.cameras = first ? [{ cam: 1, id: first.id, kind: first.clip ? 'clip' : 'rtsp', state: 'connecting' }] : [];
    this.pending = [];
    this.deviceSeq = 0;
    this.lastByCam.clear();
    this.names.clear();
    this.zones = {};
    // zoom belongs to the session and is fixed here. 0.5 when it starts with this device's camera: a face at
    // arm's length fills the picture, and the detector misses faces that wide (docs/api.md)
    this.send({ op: 'start', sources, zoom: first ? 1 : 0.5 });
  }

  // a command for this page's session: kept until the session is ready
  _own(msg) {
    if (this.ownSession() && !this.session.ready) this.pending.push(msg);
    else this.send(msg);
  }

  async addDevice(deviceId) {
    this._needOwn();
    const why = deviceCameraProblem();
    if (why) throw new Error(why);
    if (this.device) throw new Error('This device\'s camera is already in use.');
    const dev = new DeviceCamera();
    this.device = dev;                  // set before the question: a second click starts nothing
    this.emit();
    try {
      await dev.open(deviceId);         // the browser asks for the camera here; nothing starts if it is refused
    } catch (e) {
      if (this.device === dev) this.device = null;
      dev.close();
      this.emit();
      throw new Error(e && e.name === 'NotAllowedError' ? 'The camera was not allowed.'
        : e && e.name === 'NotFoundError' ? 'This device has no camera.'
          : 'Could not open the camera: ' + (e && e.message ? e.message : e));
    }
    if (this.device !== dev || !this.connected) {
      dev.close();
      if (this.device === dev) this.device = null;
      this.emit();
      throw new Error('Not connected to the service.');
    }
    dev.onEnded = () => { if (this.device === dev) { toast('The camera stopped.', 5000); this.removeCamera(DEVICE_SLOT); } };
    dev.onError = (msg) => { if (this.device === dev) { toast(msg, 8000); this.removeCamera(DEVICE_SLOT); } };
    if (!this.ownSession()) this._startOwn(null);              // "ready" then starts the sending
    else if (this.session.ready) await this._beginDevice();
    this.emit();
  }

  async _beginDevice() {
    const dev = this.device;
    if (!dev || dev.sending || dev.beginning) return;
    dev.beginning = true;
    try {
      await dev.begin(DEVICE_SLOT, (buf) => { if (this.ws && this.ws.readyState === 1) this.ws.send(buf); },
        () => (this.ws ? this.ws.bufferedAmount : 0), this.deviceSeq);
    } catch (e) {
      if (this.device === dev) { toast(e.message, 8000); this.removeCamera(DEVICE_SLOT); }
      return;
    } finally {
      dev.beginning = false;
    }
    if (this.device !== dev) return;
    if (!this.cameras.some((c) => c.cam === DEVICE_SLOT)) {
      this.cameras.unshift({ cam: DEVICE_SLOT, id: DEVICE_CAM_ID, kind: 'device', state: 'online' });
    }
    this.syncVideoWants();
    this.emit();
  }

  // src: { url, id } for an IP camera, { clip, id } for a test clip on the server
  addSource(src) {
    this._needOwn();
    if (this.cameras.some((c) => String(c.id) === String(src.id))) throw new Error(`There is a camera named "${src.id}" already.`);
    if (!this.ownSession()) { this._startOwn(src); this.emit(); return; }
    let k = 1;
    while (k < SLOTS && this.cameras.some((c) => c.cam === k)) k++;
    if (k >= SLOTS) throw new Error(`This page runs at most ${SLOTS - 1} cameras besides this device's.`);
    this.cameras.push({ cam: k, id: src.id, kind: src.clip ? 'clip' : 'rtsp', state: 'connecting' });
    this.cameras.sort((a, b) => a.cam - b.cam);
    this._own({ op: 'camera', cam: k, ...src });
    this.emit();
  }

  removeCamera(cam) {
    if (cam === DEVICE_SLOT) this._closeDevice();
    if (!this.ownSession()) { this.emit(); return; }
    if (this.cameras.some((c) => c.cam === cam)) {
      this._own({ op: 'zones', cam, zones: [] });               // the zones were this camera's, not the slot's
      if (cam !== DEVICE_SLOT) this._own({ op: 'camera', cam, url: null });
    }
    this.cameras = this.cameras.filter((c) => c.cam !== cam);
    this.lastByCam.delete(cam);
    this.videoOn.delete(cam);
    delete this.zones[String(cam)];
    if (!this.cameras.length && !this.device) this.stopOwn();   // nothing left to watch: free the GPU
    else this.emit();
  }

  // the service has loaded its models: frames and commands sent before this are dropped
  async _ready(m) {
    if (!this.ownSession()) return;
    this.session = { own: true, ready: true, detect_fps: m.detect_fps };
    for (const msg of this.pending.splice(0)) this.send(msg);
    this.syncVideoWants();
    if (this.device) await this._beginDevice();
    this.emit();
  }

  stopOwn() {
    if (!this.ownSession() && !this.device) return;
    this._dropOwn();
    if (this.connected) { this.deviceQuiet = true; this.send({ op: 'stop' }); }
    this.emit();
  }

  _closeDevice() {
    const dev = this.device;
    this.device = null;
    if (dev) { this.deviceSeq = Math.max(this.deviceSeq, dev.seq); dev.close(); }
  }

  _dropOwn() {
    this._closeDevice();
    if (this.ownSession()) this.session = null;
    this.cameras = [];
    this.pending = [];
    this.lastByCam.clear();
    this.videoOn.clear();
    this.names.clear();           // the names were this session's; with a database they are sent again at the next start
    this.zones = {};
  }

  // the zones of one camera, all of them: the service replaces the list it had
  setZones(cam, zones) {
    const list = zones.map((z) => ({ id: z.id, name: z.name, pts: z.pts }));
    this._own({ op: 'zones', cam, zones: list });
    this.zones[String(cam)] = list;     // with a camera list the service's "zones_set" says the same to every viewer
    this.emit();
  }

  _session(m) {
    this.session = m;
    this.cameras = m.cameras || [];
    this.zones = m.zones || {};
    this.names = new Map(Object.entries(m.names || {}).map(([k, v]) => [String(k), v]));
    this.syncVideoWants();
    this.emit();
  }

  _camera(m) {
    const i = this.cameras.findIndex((c) => c.cam === m.cam);
    if (this.ownSession()) {
      if (i < 0) return;                // a slot this page has taken off its list: its last events are no camera
      if (m.state === 'rejected') {
        this.cameras.splice(i, 1);
        toast(`The camera was refused${m.detail ? ': ' + m.detail : ''}.`, 7000);
      } else if (m.state === 'offline' && m.detail === 'detached') this.cameras.splice(i, 1);
      else this.cameras[i] = { ...this.cameras[i], ...m };
      if (!this.cameras.length && !this.device) { this.stopOwn(); return; }
    } else if (i >= 0) this.cameras[i] = { ...this.cameras[i], ...m };
    else this.cameras.push(m);
    if (m.state === 'online') this.syncVideoWants();    // a slot's video ends when its camera changes: ask again
    this.emit();
  }

  _zonesSet(m) {
    const key = String(m.cam);
    this.zones[key] = m.zones || [];
    this.emit();
  }

  _result(m) {
    const sec = Math.floor(Date.now() / 1000);
    this.lastByCam.set(m.cam, { ...m, sec });
    this._recomputeLive(sec);
    for (const fn of this._resultListeners) fn(m);
  }

  _recomputeLive(sec) {
    const cams = this.cameras.length ? this.cameras : [];
    if (!cams.length) {
      this.liveSample = { known: null, unknown: null, at: sec, partial: true, cameras: this.session ? '0 of 0 online' : 'No data' };
      return;
    }
    const online = cams.filter((c) => c.state === 'online').length;
    const inScope = cams;
    let anyData = false;
    let partial = false;
    const labels = new Set();
    let unknown = 0;
    for (const c of inScope) {
      const r = this.lastByCam.get(c.cam);
      if (!r || r.sec !== sec) { partial = true; continue; }
      anyData = true;
      for (const b of r.b || []) {
        const recognised = b[5];
        const label = b[6];
        if (recognised === 1 && label >= 0 && this.names.has(String(label))) labels.add(String(label));
        else unknown += 1;
      }
    }
    this.liveSample = {
      known: anyData ? labels.size : null,
      unknown: anyData ? unknown : null,
      at: sec,
      partial: partial || !anyData,
      cameras: `${online} of ${cams.length} online`,
    };
  }

  camLabel(c) {
    return c.id != null && c.id !== '' ? String(c.id) : `Camera ${c.cam}`;
  }

  zonesForCam(cam) {
    return this.zones[String(cam)] || [];
  }
}

const hub = new Hub();
let route = parseRoute();
let animId = 0;
const players = new Map();
const cleanups = [];        // run when the screen changes: each takes back a listener the screen added

function parseRoute() {
  const h = location.hash || '#/';
  const parts = h.replace(/^#\/?/, '').split('/').filter(Boolean);
  return { parts, raw: h };
}

function setStatus() {
  const el = $('#status');
  if (!hub.connected) { el.textContent = 'Disconnected'; el.className = 'status bad'; return; }
  if (!hub.session) { el.textContent = 'Connected'; el.className = 'status'; return; }
  const ready = hub.session.ready !== false;
  const n = hub.cameras.length;
  if (hub.session.own) el.textContent = ready ? `Connected, ${n} camera${n === 1 ? '' : 's'} live` : 'Connected, starting the pipeline…';
  else el.textContent = ready ? 'Connected · session live' : 'Connected · starting…';
  el.className = 'status ' + (ready ? 'ok' : '');
}

function wireSkipLink() {
  $('.skip').addEventListener('click', (e) => {
    e.preventDefault();
    $('#main').focus();
  });
}

function wireMenu() {
  const toggle = $('.nav-toggle');
  const close = () => toggle.setAttribute('aria-expanded', 'false');
  toggle.onclick = () => toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
  $('#nav').addEventListener('click', e => {
    if (e.target.closest('a') && toggle.getAttribute('aria-expanded') === 'true') {
      close();
      $('#main').focus({ preventScroll: true });
    }
  });
  $('.rail').addEventListener('keydown', e => {
    if (e.key === 'Escape' && toggle.getAttribute('aria-expanded') === 'true') {
      close();
      toggle.focus();
    }
  });
  window.addEventListener('hashchange', close);
}

function paintNav() {
  const id = route.parts[0] || 'home';
  for (const a of $$('#nav a')) {
    a.setAttribute('aria-current', a.dataset.nav === id ? 'page' : 'false');
  }
}

function attachPlayer(key, canvas, cam) {
  let p = players.get(key);
  if (!p) {
    p = { vp: new VideoPlayer(canvas, cam), off: null };
    players.set(key, p);
    p.off = hub.onBinary((data) => {
      if (data instanceof ArrayBuffer) p.vp.onBinary(data);
    });
  } else {
    p.vp.canvas = canvas;
    p.vp.ctx = canvas.getContext('2d');
  }
  const loop = (t) => {
    p.vp.tick(t);
    p._raf = requestAnimationFrame(loop);
  };
  cancelAnimationFrame(p._raf);
  p._raf = requestAnimationFrame(loop);
  return p.vp;
}

function releasePlayers(keep = new Set()) {
  for (const [k, p] of players) {
    if (keep.has(k)) continue;
    if (p.off) p.off();
    p.vp.close();
    cancelAnimationFrame(p._raf);
    players.delete(k);
  }
}

function liveBlockHtml() {
  const s = hub.liveSample;
  const ts = s.known !== null ? fmtTime(new Date(s.at * 1000), CLOCK) : '';
  const missing = '<abbr title="No data" aria-label="No data">—</abbr>';
  const known = s.known ?? missing;
  const unk = s.unknown ?? missing;
  return `
    <header class="snapshot-head"><h2 id="live-h">Live snapshot</h2>
      <p>${ts ? `As of ${ts}${s.partial ? ' (partial coverage)' : ''}` : 'No camera data yet'}</p></header>
    <dl class="stats-live">
      <dt>Known</dt><dd>${known}</dd>
      <dt>Unknown</dt><dd>${unk}</dd>
      <dt>Camera coverage</dt><dd>${s.cameras && s.cameras !== 'No data' ? s.cameras : missing}</dd>
    </dl>`;
}

// ---------- person search: GET /search/people/<term> answers with one person's stays, or says why it cannot
const REFRESH_MS = 10000;       // a report of now is asked for again this often, so that "Here now" stays true
let stopReport = () => {};      // ends the report on screen: its request in flight and its refresh

const reportNote = (html) => `<p class="report-note">${html}</p>`;
const reportDown = (why) => `${reportNote(`Reporting unavailable. ${why}`)}<button type="button" class="report-retry">Retry</button>`;
const reportUnusable = (r) => reportDown(`The service’s answer could not be used (HTTP ${r.status}).`);
const headRow = (names) => `<thead><tr>${names.map((n) => `<th scope="col">${n}</th>`).join('')}</tr></thead>`;
const bodyRow = (cells) => `<tr>${cells.map((c) => `<td>${c}</td>`).join('')}</tr>`;
// A person's page, for the day shown ("YYYY-MM-DD") or for now (no day)
const personHref = (id, day) => `#/people/${esc(encodeURIComponent(id))}${day ? `/${day}` : ''}`;
const isDay = (text) => /^\d{4}-\d{2}-\d{2}$/.test(text) && !Number.isNaN(Date.parse(text));
// "5 Dec 2026" for the day "2026-12-05": a day of the service's calendar, written as it is
const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const fmtDay = (day) => DAY.format(new Date(day));

function fmtDur(ms) {
  const s = Math.round(ms / 1000);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : m ? `${m} min ${s % 60} s` : `${s} s`;
}

function fmtAgo(then) {
  const s = Math.max(0, (Date.now() - then) / 1000);
  const [n, unit] = s < 3600 ? [s / 60, 'minute'] : s < 86400 ? [s / 3600, 'hour'] : [s / 86400, 'day'];
  return n < 1 ? 'less than a minute ago' : new Intl.RelativeTimeFormat('en').format(-Math.floor(n), unit);
}

// Where a sighting `s` was. `region` is the number of the zone drawn in the camera's picture (0: none), and `zone`
// the room, when the service names one.
const roomText = (s) => (s.zone != null ? ` (${esc(s.zone)})` : '');
const zoneCell = (s) => (s.region ? `Zone ${esc(s.region)}` : '<abbr title="No drawn zone">—</abbr>') + roomText(s);
const placeText = (s) => `camera ${esc(s.cam_id)}${s.region ? `, zone ${esc(s.region)}` : ''}${roomText(s)}`;

// The zone a report's times are shown in: the one the search counts its days in, so that a day's stays fall
// inside that day. This browser's zone when the answer names none, or one the browser does not know.
function reportTz(d) {
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: d.time_zone });
    return d.time_zone || siteTz();
  } catch (e) {
    return siteTz();
  }
}

// Where a person is now, or was seen last. No history.
function seenHtml(d, tz) {
  const seen = d.last_seen;
  let status = 'Never seen';
  if (seen && d.here_now) status = `Here now: ${placeText(seen)}`;
  else if (seen) {
    const at = new Date(seen.last_seen);
    const when = fmtTime(at, { dateStyle: 'medium', timeStyle: 'long', timeZone: tz });
    status = `Last seen: ${placeText(seen)}, ${esc(when)} (${fmtAgo(at)})`;
  }
  return `<p><strong>${status}</strong></p>
    ${reportNote('For where this person was during a day, pick the day with the Now button.')}`;
}

// The stays of the day that was asked for
function staysHtml(d, tz) {
  const day = esc(fmtDay(d.date));
  if (!d.stays?.length) return `<h4>${day}</h4>${reportNote(`No stays recorded on ${day} (${esc(tz)} time).`)}`;
  const clock = new Intl.DateTimeFormat(undefined, { ...CLOCK, timeZone: tz });     // one for the whole table
  let total = 0;
  let counted = 0;      // the time up to which `total` has counted
  const rows = d.stays.map((s) => {
    const from = new Date(s.first_seen);
    const to = new Date(s.last_seen);
    total += Math.max(0, to - Math.max(from, counted));     // oldest first: time two cameras both saw counts once
    counted = Math.max(counted, to);
    return bodyRow([esc(s.cam_id), zoneCell(s), esc(clock.format(from)), esc(clock.format(to)), fmtDur(to - from)]);
  });
  return `<h4>${day}</h4>
    <table class="data"><caption>Stays on ${day}. Times in ${esc(tz)}.</caption>
      ${headRow(['Camera', 'Zone', 'From', 'To', 'Duration'])}
      <tbody>${rows.join('')}</tbody></table>
    <p>Estimated time spent: <strong>${fmtDur(total)}</strong></p>
    ${d.has_more ? reportNote(`Only the first ${rows.length} stays are shown, and the total counts only these.`) : ''}`;
}

// One person, for now (`day` null) or for a day. `detail`: on the person's own page, which needs no link to itself.
function personHtml(d, day, detail) {
  const p = d.person;
  const tz = reportTz(d);
  return `<h3>${esc(p.name || p.employee_id)}</h3>
    <p class="muted">Employee ID ${esc(p.employee_id)}</p>
    ${day ? staysHtml(d, tz) : seenHtml(d, tz)}
    ${detail ? '' : `<p><a class="link" href="${personHref(p.employee_id, day)}">Open this person’s page</a></p>`}`;
}

function matchesHtml(b, term, day) {
  const rows = b.matches.map((m) => bodyRow([
    `<a class="link" href="${personHref(m.employee_id, day)}">${esc(m.name || m.employee_id)}</a>`,
    esc(m.employee_id),
  ]));
  return `<table class="data"><caption>Several people match “${esc(term)}”. Choose one.</caption>
    ${headRow(['Name', 'Employee ID'])}
    <tbody>${rows.join('')}</tbody></table>
    ${b.has_more ? reportNote('More people match than are listed. Type more of the name, or the employee ID.') : ''}`;
}

// What the search answered, as HTML: `r` is the response and `b` its JSON (null when it was not JSON)
function answerHtml(r, b, term, day, detail) {
  const err = b?.error;
  if (r.ok && b?.person) return personHtml(b, day, detail);
  if (b?.matches) return matchesHtml(b, term, day);
  if (err === 'person_not_found') {
    return reportNote(`No person matches “${esc(term)}”. Check the spelling, or search by employee ID.`);
  }
  if (err === 'invalid_date') return reportNote('That day cannot be searched. Pick another one.');
  if (r.status === 400) return reportNote('That search cannot be used. Type a name or an employee ID.');
  if (err === 'search_unavailable') return reportDown('Person search is not connected to this service.');
  if (err === 'database_unavailable') return reportDown('The history database did not answer.');
  return reportUnusable(r);
}

// The report for what is searched, `f` = { employee, date }, in `host`: under the form on Home, and on a person's
// page (`detail`), where both come from the address. No date is now.
function showReport(host, f, detail = false) {
  stopReport();
  const ctl = new AbortController();
  let timer = 0;
  stopReport = () => { ctl.abort(); clearTimeout(timer); };
  let shown = null;
  // The keyboard stays where it was: on the first control of the new content, or on the report itself. A refresh
  // that still shows the person (`quiet`) is not read out, or a screen reader would say the whole report again
  // every few seconds.
  const put = (html, quiet) => {
    if (html === shown) return;
    shown = html;
    const el = document.activeElement;
    const had = el !== host && host.contains(el);
    host.setAttribute('aria-live', quiet ? 'off' : 'polite');
    host.innerHTML = html;
    if (had) ($('a, button', host) || host).focus({ preventScroll: true });
  };
  let term = String(f.employee || '').trim();
  if (!term) return put(reportNote('Type a name or an employee ID, then press Enter.'));
  const day = isDay(f.date) ? f.date : null;
  const load = async (quiet) => {
    if (!quiet) put(reportNote('Searching…'));
    let html = reportDown('The service did not answer.');
    let live = false;       // a person is shown for now: asked for again after REFRESH_MS
    try {
      const url = `/search/people/${encodeURIComponent(term)}${day ? `?day=${day}` : ''}`;
      const r = await fetch(url, { signal: ctl.signal });
      html = reportUnusable(r);       // stays when the answer cannot be read or shown
      const b = await r.json().catch(() => null);
      html = answerHtml(r, b, term, day, detail);
      if (r.ok && b?.person) {
        term = b.person.employee_id;        // a refresh asks for the person shown, not for the name typed
        live = !day;
      }
    } catch (e) { /* `html` says what went wrong */ }
    if (ctl.signal.aborted) return;       // the operator asked for something else meanwhile
    put(html, quiet && live);
    const retry = $('.report-retry', host);
    if (retry) retry.onclick = () => load();
    if (live) timer = setTimeout(refresh, REFRESH_MS);
  };
  const refresh = () => {
    if (document.hidden) timer = setTimeout(refresh, REFRESH_MS);      // nobody is looking: ask later
    else load(true);
  };
  load();
}

const REPORT_HOST = '<section class="report" aria-label="Report results" aria-live="polite" tabindex="-1"></section>';

function viewHome(main, title) {
  title.textContent = 'Overview';
  hub.setResults(true);
  hub.videoOn.clear();
  releasePlayers();
  main.innerHTML = `
    <section class="snapshot" aria-labelledby="live-h">
      <section id="live-snapshot">${liveBlockHtml()}</section>
      <a class="link" href="#/cameras">View live cameras</a>
    </section>
    <section id="report-controls" aria-label="Search reports">Loading report controls…</section>
    ${REPORT_HOST}`;
  const host = $('#report-controls', main);
  const results = $('.report', main);
  import('./report-controls.js').then(({ mountReportControls }) => {
    if (!host.isConnected) return;
    const onApply = (f) => showReport(results, f);
    reportControls = mountReportControls(host, { today: todayLocal(), fmtDay, isDay, onApply });
  }).catch(() => { host.textContent = 'Report controls could not load. Refresh the page to retry.'; });
}

// #/people/<employee ID>, or #/people/<employee ID>/<day>
function viewPerson(main, title, part, day) {
  title.textContent = 'Person detail';
  main.innerHTML = `<p><a class="link" href="#/">Back to search</a></p>
    <div class="panel">${REPORT_HOST}
    <h3 style="margin-top:16px">Registered photos</h3>
    <div class="photos"><div class="photo-slot">Photo API unavailable</div></div></div>`;
  let id = part;
  try { id = decodeURIComponent(part); } catch (e) { /* not an encoded ID: ask for it as it is */ }
  showReport($('.report', main), { employee: id, date: day }, true);
}

const badgeClass = (c) => (c.state === 'online' ? 'ok' : c.state === 'offline' ? 'bad' : 'warn');
// may this page add a camera: always to a session of its own, and to a camera list only when the service allows it
const canAddCameras = () => !config.standing || !!(hub.session && hub.session.editable);

function viewCamerasGrid(main, title) {
  title.textContent = 'Cameras';
  hub.setResults(false);
  releasePlayers();
  const cams = hub.cameras;
  const add = canAddCameras() ? '<a class="link" href="#/configure">Add a camera</a>' : '<a class="link" href="#/configure">View camera configuration</a>';
  if (!cams.length) {
    const starting = hub.ownSession() || !!hub.device;
    main.innerHTML = starting
      ? '<section class="panel empty-state"><h2>Starting the camera</h2><p>The service is loading its models. This takes about 10 seconds.</p></section>'
      : `<section class="panel empty-state"><h2>No live cameras</h2><p>Feeds appear here when a camera is running.</p>${add}</section>`;
    return;
  }
  hub.videoOn.clear();
  for (const c of cams) hub.videoOn.add(c.cam);
  hub.syncVideoWants();
  main.innerHTML = `<div class="row spread toolbar">
      <span class="muted">${hub.ownSession() ? 'These cameras run for as long as this page stays open.' : ''}</span>${add}</div>
    <div class="grid-cams" role="list">${cams.map((c) => `
    <article class="tile" role="listitem" tabindex="0" data-cam="${c.cam}" aria-label="Camera ${esc(hub.camLabel(c))}">
      <div class="feed"><canvas width="640" height="360"></canvas></div>
      <div class="meta"><span class="cid">${esc(hub.camLabel(c))}</span>
        <span class="badge ${badgeClass(c)}" data-badge="${c.cam}">${esc(c.state || 'connecting')}</span>
      </div>
    </article>`).join('')}</div>`;
  for (const tile of $$('.tile', main)) {
    const cam = +tile.dataset.cam;
    const canvas = $('canvas', tile);
    attachPlayer('tile-' + cam, canvas, cam);
    const open = () => { location.hash = `/cameras/${cam}`; };
    tile.addEventListener('click', open);
    tile.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
  }
}

// a camera connected or dropped: the grid's badges follow without the pictures starting again
function paintCamStates() {
  for (const c of hub.cameras) {
    const b = $(`[data-badge="${c.cam}"]`);
    if (b) { b.textContent = c.state || 'connecting'; b.className = 'badge ' + badgeClass(c); }
  }
}

// ---------- "Use this device's camera" on Register faces, shown while that camera is not live
function deviceCameraPanelHtml() {
  if (config.standing) return '';      // the service runs its own camera list and takes no other session
  const why = deviceCameraProblem();
  const head = '<section class="panel" id="dev-cam" aria-labelledby="dev-h"><h2 id="dev-h">This device\'s camera</h2>';
  if (why) return `${head}<p class="muted">${why}</p></section>`;
  const starting = !!hub.device;
  return `${head}
    <p class="muted">Send this device's camera to the service as a live camera (1280×720, H.264). It runs for as long as this page stays open.</p>
    <div class="row end" style="margin-top:12px">
      <label class="field">Camera <select id="dev-pick" ${starting ? 'disabled' : ''}><option value="">Default camera</option></select></label>
      <button type="button" class="primary" id="dev-start" ${starting ? 'disabled' : ''}>${starting ? 'Starting…' : 'Use this camera'}</button>
      ${starting ? '<button type="button" id="dev-cancel">Cancel</button>' : ''}
    </div>
    <p class="muted" id="dev-status" role="status" style="margin-top:10px">${starting ? 'Waiting for the camera and for the service to load its models (about 10 seconds).' : ''}</p></section>`;
}

async function fillDeviceCameras(pick) {
  const cams = await listDeviceCameras();
  if (!pick.isConnected) return;
  const keep = pick.value;
  pick.length = 1;                      // "Default camera" stays
  for (const c of cams) if (c.id) pick.add(new Option(c.label, c.id));
  pick.value = [...pick.options].some((o) => o.value === keep) ? keep : '';
}

function wireDeviceCameraPanel(main) {
  const start = $('#dev-start', main);
  if (!start) return;
  const pick = $('#dev-pick', main);
  const status = $('#dev-status', main);
  fillDeviceCameras(pick);
  const cancel = $('#dev-cancel', main);
  if (cancel) cancel.onclick = () => hub.removeCamera(DEVICE_SLOT);
  start.onclick = async () => {
    try {
      await hub.addDevice(pick.value);
    } catch (e) {
      if (!status.isConnected) { const again = $('#dev-status'); if (again) again.textContent = e.message; return; }
      status.textContent = e.message;
      fillDeviceCameras(pick);          // after a first "allow" the cameras have their names
    }
  };
}

function cameraStatsHtml(cam) {
  const r = hub.lastByCam.get(cam);
  let known = 0; let unk = 0;
  if (r && r.b) {
    const labels = new Set();
    for (const b of r.b) {
      if (b[5] === 1 && b[6] >= 0 && hub.names.has(String(b[6]))) labels.add(b[6]);
      else unk++;
    }
    known = labels.size;
  } else return '<p class="muted">Live · latest snapshot: No data for this camera</p>';
  return `<p class="muted">Live · latest snapshot for this camera: Known ${known} · Unknown ${unk}</p>`;
}

function viewCameraLive(main, title, cam) {
  const c = hub.cameras.find((x) => x.cam === cam);
  if (!c) {
    main.innerHTML = '<p class="callout bad">Unknown camera slot. <a class="link" href="#/cameras">Back to cameras</a></p>';
    return;
  }
  title.textContent = hub.camLabel(c);
  hub.setResults(config.video === 'raw');
  hub.videoOn.clear();
  hub.videoOn.add(cam);
  hub.syncVideoWants();
  releasePlayers(new Set(['live-' + cam]));
  main.innerHTML = `
    <p><a class="link" href="#/cameras">Back to cameras</a></p>
    ${cameraStatsHtml(cam)}
    <div class="feed-stage"><canvas id="live-canvas" width="1280" height="720"></canvas>
      <div class="feed-placeholder" id="live-ph">Waiting for video…</div></div>
    <div class="row" style="margin-top:12px">
      <button type="button" class="primary" id="btn-zone">Draw Zone</button>
    </div>`;
  const canvas = $('#live-canvas', main);
  const vp = attachPlayer('live-' + cam, canvas, cam);
  vp.onFirstFrame = () => { const ph = $('#live-ph'); if (ph) ph.hidden = true; };
  cleanups.push(hub.onResult((m) => { if (m.cam === cam) vp.setResult(m); }));
  $('#btn-zone', main).onclick = () => { location.hash = `/cameras/${cam}/zones`; };
}

// ---------- zones. A zone is a rectangle on the picture (owner's rule, 11 December 2026), sent to the service as
// its four corners. Zones of one camera may not overlap. A zone made elsewhere with another shape is shown as it
// is, counts by the rectangle around it, and can be removed.
const Z_MIN = 0.02;                   // a zone is at least 2% of the picture each way
const zBox = (pts) => {
  const xs = pts.map((q) => q[0]);
  const ys = pts.map((q) => q[1]);
  return { x1: Math.min(...xs), y1: Math.min(...ys), x2: Math.max(...xs), y2: Math.max(...ys) };
};
const zOverlap = (a, b) => a.x1 < b.x2 - 1e-6 && a.x2 > b.x1 + 1e-6 && a.y1 < b.y2 - 1e-6 && a.y2 > b.y1 + 1e-6;
const zRound = (v) => Math.round(Math.max(0, Math.min(1, v)) * 1e4) / 1e4;
const zName = (z) => z.name || 'Zone ' + z.id;

function viewDrawZone(main, title, cam) {
  const c = hub.cameras.find((x) => x.cam === cam);
  if (!c) {
    main.innerHTML = '<p class="callout bad">Unknown camera. <a class="link" href="#/cameras">Back</a></p>';
    return;
  }
  title.textContent = `Zones of ${hub.camLabel(c)}`;
  hub.setResults(false);
  hub.videoOn.clear();
  hub.videoOn.add(cam);
  hub.syncVideoWants();
  releasePlayers(new Set(['zone-' + cam]));
  main.innerHTML = `
    <p><a class="link" href="#/cameras/${cam}">Back to ${esc(hub.camLabel(c))}</a></p>
    <p class="muted">A zone is a rectangle on the picture. Zones of one camera cannot overlap.${hub.ownSession() ? ' They last until the camera is removed.' : ''}</p>
    <div class="feed-stage drawing"><canvas id="zone-canvas" width="1280" height="720"></canvas>
      <svg class="zone-layer" id="zone-svg" viewBox="0 0 1 1" preserveAspectRatio="none" role="img" aria-label="Zones on the camera picture"></svg>
      <div id="zone-tags"></div></div>
    <form id="zone-form" class="zone-form">
      <div class="row end">
        <label class="field">Name <input type="text" id="z-name" maxlength="60" placeholder="Door"></label>
        <label class="field num">Left % <input type="number" id="z-x" min="0" max="100" step="1"></label>
        <label class="field num">Top % <input type="number" id="z-y" min="0" max="100" step="1"></label>
        <label class="field num">Width % <input type="number" id="z-w" min="2" max="100" step="1"></label>
        <label class="field num">Height % <input type="number" id="z-h" min="2" max="100" step="1"></label>
        <button type="submit" class="primary" id="z-save" disabled>Save zone</button>
        <button type="button" id="z-clear" disabled>Clear</button>
      </div>
      <p id="z-hint" role="status" class="muted"></p>
    </form>
    <section class="panel"><h2>Zones of this camera</h2>
      <table class="data"><thead><tr><th>Zone</th><th>Position</th><th>Action</th></tr></thead><tbody id="z-rows"></tbody></table></section>`;
  attachPlayer('zone-' + cam, $('#zone-canvas', main), cam);
  const svg = $('#zone-svg', main);
  const tags = $('#zone-tags', main);
  const hint = $('#z-hint', main);
  const save = $('#z-save', main);
  const clear = $('#z-clear', main);
  const num = { x: $('#z-x', main), y: $('#z-y', main), w: $('#z-w', main), h: $('#z-h', main) };
  const IDLE = 'Drag on the picture to draw a zone, or type its position.';
  const zones = () => hub.zonesForCam(cam);
  let draft = null;                   // { x1, y1, x2, y2 } as fractions of the picture
  let from = null;                    // where the drag began
  let note = '';

  // what is wrong with the rectangle being drawn, or '' when it can be saved
  const problem = () => {
    if (!draft) return '';
    if (draft.x2 - draft.x1 < Z_MIN || draft.y2 - draft.y1 < Z_MIN) return 'Too small: make it at least 2% of the picture each way.';
    const hit = zones().find((z) => zOverlap(draft, zBox(z.pts)));
    return hit ? `Overlaps "${zName(hit)}". Zones cannot overlap: move it or make it smaller.` : '';
  };
  const el = (name, attrs) => {
    const n = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };
  const paint = (fromInputs) => {
    const bad = problem();
    svg.replaceChildren();
    tags.replaceChildren();
    for (const z of zones()) {
      svg.append(el('polygon', { class: 'z', points: z.pts.map((q) => q.join(',')).join(' ') }));
      const b = zBox(z.pts);
      const tag = document.createElement('span');
      tag.className = 'zone-tag';
      tag.textContent = zName(z);
      tag.style.left = (b.x1 * 100) + '%';
      tag.style.top = (b.y1 * 100) + '%';
      tags.append(tag);
    }
    if (draft) {
      svg.append(el('rect', { class: 'z draft' + (bad ? ' bad' : ''), x: draft.x1, y: draft.y1, width: draft.x2 - draft.x1, height: draft.y2 - draft.y1 }));
    }
    if (!fromInputs) {
      num.x.value = draft ? Math.round(draft.x1 * 100) : '';
      num.y.value = draft ? Math.round(draft.y1 * 100) : '';
      num.w.value = draft ? Math.round((draft.x2 - draft.x1) * 100) : '';
      num.h.value = draft ? Math.round((draft.y2 - draft.y1) * 100) : '';
    }
    save.disabled = !draft || !!bad || !!from;
    clear.disabled = !draft;
    hint.textContent = bad || note || IDLE;
    hint.className = bad ? 'zone-bad' : 'muted';
  };
  const rows = () => {
    const body = $('#z-rows', main);
    body.replaceChildren();
    if (!zones().length) {
      const tr = body.insertRow();
      const td = tr.insertCell();
      td.colSpan = 3;
      td.className = 'muted';
      td.textContent = 'No zones yet.';
      return;
    }
    for (const z of zones()) {
      const b = zBox(z.pts);
      const tr = body.insertRow();
      tr.insertCell().textContent = zName(z);
      tr.insertCell().textContent = `Left ${Math.round(b.x1 * 100)}%, top ${Math.round(b.y1 * 100)}%, ${Math.round((b.x2 - b.x1) * 100)}% wide, ${Math.round((b.y2 - b.y1) * 100)}% high`;
      const rm = document.createElement('button');
      rm.type = 'button';
      rm.textContent = 'Remove';
      rm.setAttribute('aria-label', `Remove zone ${zName(z)}`);
      rm.onclick = () => {
        if (!confirm(`Remove the zone "${zName(z)}"?`)) return;
        hub.setZones(cam, zones().filter((x) => x.id !== z.id));
        note = `Removed "${zName(z)}".`;
      };
      tr.insertCell().append(rm);
    }
  };
  const at = (e) => {
    const r = svg.getBoundingClientRect();
    return [Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)), Math.max(0, Math.min(1, (e.clientY - r.top) / r.height))];
  };
  const span = (a, b) => ({ x1: Math.min(a[0], b[0]), y1: Math.min(a[1], b[1]), x2: Math.max(a[0], b[0]), y2: Math.max(a[1], b[1]) });
  svg.addEventListener('pointerdown', (e) => {
    if (e.button) return;
    e.preventDefault();
    from = at(e);
    draft = span(from, from);
    note = '';
    try { svg.setPointerCapture(e.pointerId); } catch (err) { /* */ }
    paint();
  });
  svg.addEventListener('pointermove', (e) => {
    if (!from) return;
    draft = span(from, at(e));
    paint();
  });
  const drop = (e) => {
    if (!from) return;
    draft = span(from, at(e));
    from = null;
    paint();
  };
  svg.addEventListener('pointerup', drop);
  svg.addEventListener('pointercancel', drop);
  for (const input of Object.values(num)) {
    input.addEventListener('input', () => {
      const v = (i, d) => (i.value === '' ? d : Math.max(0, Math.min(100, +i.value)) / 100);
      const x = v(num.x, 0);
      const y = v(num.y, 0);
      draft = { x1: x, y1: y, x2: Math.min(1, x + v(num.w, 0.2)), y2: Math.min(1, y + v(num.h, 0.2)) };
      note = '';
      paint(true);
    });
  }
  clear.onclick = () => { draft = null; note = ''; paint(); };
  $('#zone-form', main).onsubmit = (e) => {
    e.preventDefault();
    if (!draft || problem()) return;
    let id = 1;
    while (id <= 255 && zones().some((z) => z.id === id)) id++;
    if (id > 255) { note = 'This camera has 255 zones, the most the service takes.'; paint(); return; }
    const name = $('#z-name', main).value.trim() || `Zone ${id}`;
    const r = { x1: zRound(draft.x1), y1: zRound(draft.y1), x2: zRound(draft.x2), y2: zRound(draft.y2) };
    draft = null;
    note = `Saved "${name}".`;
    $('#z-name', main).value = '';
    hub.setZones(cam, [...zones(), { id, name, pts: [[r.x1, r.y1], [r.x2, r.y1], [r.x2, r.y2], [r.x1, r.y2]] }]);
  };
  // the list changes here and, with a camera list, when another viewer changes it
  let shown = null;
  const follow = () => {
    const now = JSON.stringify(zones());
    if (now === shown) return;
    shown = now;
    rows();
    paint();
  };
  cleanups.push(hub.on(follow));
  follow();
}

// ---------- Configure: the cameras, and "Add a camera". With a camera list (FP_CAMERAS) the list is the service's:
// it takes IP cameras only, saves them and starts the pipeline again. Without one the cameras are this page's own
// session: an IP camera, this device's camera or a test clip, for as long as the page stays open.
const sourceWord = (c) => (c.kind === 'device' ? 'This device' : c.kind === 'clip' ? 'Test clip' : 'IP camera');

function viewConfigure(main, title) {
  title.textContent = 'Configure';
  hub.setResults(false);
  hub.videoOn.clear();
  releasePlayers();
  const standing = config.standing;
  const editable = canAddCameras();
  const lead = standing
    ? (editable ? 'Manage the cameras used for live monitoring.' : 'Camera configuration is read-only.')
    : 'Add the cameras to monitor. They run for as long as this page stays open and are not saved.';
  main.innerHTML = `
    <p class="muted">${lead} RTSP addresses are never displayed.</p>
    <section class="panel"><table class="data"><thead><tr><th>Camera ID</th>${standing ? '' : '<th>Source</th>'}<th>Status</th>${editable ? '<th>Action</th>' : ''}</tr></thead>
    <tbody id="cfg-body"></tbody></table></section>
    ${editable ? `<form class="panel" id="add-form" aria-labelledby="add-h">
      <h2 id="add-h">Add a camera</h2>
      <div class="row end" style="margin-top:12px">
        <label class="field">Source <select id="add-kind">
          <option value="rtsp">IP camera (RTSP address)</option>
          ${standing ? '' : '<option value="device">This device\'s camera</option><option value="clip" hidden disabled>Test clip on the server</option>'}
        </select></label>
        <label class="field" data-for="rtsp clip">Camera ID <input type="text" id="add-id" maxlength="64" placeholder="gate" autocomplete="off"></label>
        <label class="field grow" data-for="rtsp">RTSP address <input type="text" id="add-url" maxlength="487" placeholder="rtsp://camera-address/stream" spellcheck="false" autocomplete="off"></label>
        <label class="field" data-for="device" hidden>Camera <select id="dev-pick"><option value="">Default camera</option></select></label>
        <label class="field" data-for="clip" hidden>Clip <select id="add-clip"></select></label>
        <button type="submit" class="primary" id="add-go">Add camera</button>
      </div>
      <p class="muted" id="add-status" role="status" style="margin-top:10px">${standing ? 'Adding or removing a camera restarts the pipeline for all viewers.' : ''}</p>
    </form>` : ''}`;
  paintConfigRows();
  if (editable) wireAddCamera(main, standing);
}

// the table's rows, again whenever a camera is added, removed, connects or drops
function paintConfigRows() {
  const body = $('#cfg-body');
  if (!body) return;
  const standing = config.standing;
  const editable = canAddCameras();
  body.replaceChildren();
  const opening = hub.device && !hub.cameras.some((c) => c.kind === 'device');
  const list = opening ? [{ cam: DEVICE_SLOT, id: DEVICE_CAM_ID, kind: 'device', state: 'starting' }, ...hub.cameras] : hub.cameras;
  if (!list.length) {
    const td = body.insertRow().insertCell();
    td.colSpan = 4;
    td.className = 'muted';
    td.textContent = 'No cameras yet.';
    return;
  }
  for (const c of list) {
    const tr = body.insertRow();
    tr.insertCell().textContent = hub.camLabel(c);
    if (!standing) tr.insertCell().textContent = sourceWord(c);
    const state = tr.insertCell();
    const badge = document.createElement('span');
    badge.className = 'badge ' + badgeClass(c);
    badge.textContent = c.state || 'connecting';
    state.append(badge);
    if (c.state === 'offline' && c.detail) state.append(` ${c.detail}`);
    if (!editable) continue;
    const rm = document.createElement('button');
    rm.type = 'button';
    rm.textContent = 'Remove';
    rm.setAttribute('aria-label', `Remove camera ${hub.camLabel(c)}`);
    rm.onclick = () => {
      if (standing) {
        if (!confirm('Remove this camera? The pipeline will restart for everyone.')) return;
        hub.send({ op: 'camera_remove', cam: c.cam, ...(c.id ? { id: c.id } : {}) });
      } else {
        if (!confirm(`Remove the camera "${hub.camLabel(c)}"? Its zones go with it.`)) return;
        hub.removeCamera(c.cam);
      }
    };
    tr.insertCell().append(rm);
  }
  // "Add camera" for this device's camera is open again once that camera is free
  const kind = $('#add-kind');
  const go = $('#add-go');
  if (kind && go && kind.value === 'device') go.disabled = !!(deviceCameraProblem() || hub.device);
}

function wireAddCamera(main, standing) {
  const form = $('#add-form', main);
  const kind = $('#add-kind', main);
  const status = $('#add-status', main);
  const idIn = $('#add-id', main);
  const urlIn = $('#add-url', main);
  const pick = $('#dev-pick', main);
  const clips = $('#add-clip', main);
  const go = $('#add-go', main);
  const say = (text, bad) => { status.textContent = text; status.className = bad ? 'zone-bad' : 'muted'; };
  const show = () => {
    for (const f of $$('[data-for]', form)) f.hidden = !f.dataset.for.split(' ').includes(kind.value);
    if (kind.value === 'device') {
      const why = deviceCameraProblem() || (hub.device ? 'This device\'s camera is already in use.' : '');
      go.disabled = !!why;
      say(why, !!why);
      fillDeviceCameras(pick);
    } else {
      go.disabled = false;
      say(standing ? 'Adding or removing a camera restarts the pipeline for all viewers.' : '');
    }
  };
  kind.onchange = show;
  if (!standing) {
    // the test clips the server holds: a camera without a camera, for trying the screens
    fetch('/clips').then((r) => (r.ok ? r.json() : [])).then((names) => {
      if (!clips.isConnected || !Array.isArray(names) || !names.length) return;
      for (const n of names) clips.add(new Option(n, n));
      const o = $('option[value="clip"]', kind);
      o.hidden = false;
      o.disabled = false;
    }).catch(() => {});
  }
  show();
  form.onsubmit = async (e) => {
    e.preventDefault();
    const used = new Set(hub.cameras.map((c) => String(c.id)));
    let id = idIn.value.trim();
    if (id && !/^[\x21-\x7e][\x20-\x7e]{0,63}$/.test(id)) { say('A camera ID is 1 to 64 plain characters.', true); return; }
    if (!id && kind.value !== 'device') {
      let n = hub.cameras.length + 1;
      while (used.has(`camera-${n}`)) n++;
      id = `camera-${n}`;
    }
    try {
      if (kind.value === 'device') {
        go.disabled = true;
        say('Waiting for the camera and for the service to load its models (about 10 seconds).');
        await hub.addDevice(pick.value);
        say('This device\'s camera was added.');
        return;
      }
      if (kind.value === 'clip') {
        if (!clips.value) { say('The server has no test clips.', true); return; }
        hub.addSource({ clip: clips.value, id });
      } else {
        const url = urlIn.value.trim();
        if (!/^rtsps?:\/\/[\x21-\x7e]{1,480}$/.test(url)) {
          say(/^[a-z][a-z0-9+.-]*:\/\//i.test(url) && !/^rtsps?:/i.test(url)
            ? 'The service reads rtsp:// and rtsps:// addresses only. Other kinds of stream are not supported.'
            : 'Type the camera\'s address, starting with rtsp:// or rtsps://, without blanks.', true);
          return;
        }
        if (standing) {
          if (!confirm('Add this camera? The pipeline will restart for everyone.')) return;
          hub.send({ op: 'camera_add', url, id });
        } else hub.addSource({ url, id });
      }
      idIn.value = '';
      urlIn.value = '';
      say(standing ? 'Sent. The camera list is saved and the pipeline starts again.' : `Added "${id}". It shows on the Cameras screen when it connects.`);
    } catch (err) {
      say(err.message, true);
      if (kind.value === 'device') { go.disabled = false; fillDeviceCameras(pick); }
    }
  };
}

function viewRegister(main, title) {
  title.textContent = 'Register faces';
  hub.setResults(true);
  releasePlayers();
  if (!config.standing) {
    // registration uses this device's camera (owner's decision, 11 December 2026)
    const dev = hub.cameras.find((c) => c.kind === 'device');
    if (dev) { viewRegisterDevice(main, dev.cam); return; }
    main.innerHTML = '<section class="panel empty-state"><h2>Register with this device\'s camera</h2><p>The person sits in front of this device. Start its camera below; the capture follows.</p></section>'
      + deviceCameraPanelHtml();
    wireDeviceCameraPanel(main);
    return;
  }
  if (!hub.cameras.length) {
    main.innerHTML = '<section class="panel empty-state"><h2>A live camera is needed</h2><p>Start a camera session to select a face for enrollment.</p><a class="link" href="#/cameras">View live cameras</a></section>';
    return;
  }
  main.innerHTML = `
    <div class="callout">Pick a camera, click a face on the current frame, confirm employee ID, then enroll. Names persist only when <code>FP_DB</code> is configured.</div>
    <label class="muted">Camera <select id="reg-cam"></select></label>
    <div class="feed-stage" style="margin-top:12px"><canvas id="reg-canvas" width="1280" height="720"></canvas></div>
    <form class="row" id="reg-form" style="margin-top:12px" hidden>
      <span>Track <b id="reg-track"></b></span>
      <input type="text" id="reg-id" placeholder="Employee ID" maxlength="40" required>
      <input type="text" id="reg-name" placeholder="Display name" maxlength="40">
      <button type="submit" class="primary">Enroll</button>
    </form>`;
  const sel = $('#reg-cam', main);
  sel.innerHTML = hub.cameras.map((c) => `<option value="${c.cam}">${hub.camLabel(c)}</option>`).join('');
  let cam = +sel.value;
  let track = null;
  let label = 1;
  const canvas = $('#reg-canvas', main);
  const vp = attachPlayer('reg-' + cam, canvas, cam);
  const wireCam = () => {
    cam = +sel.value;
    hub.videoOn.clear();
    hub.videoOn.add(cam);
    hub.syncVideoWants();
    releasePlayers(new Set(['reg-' + cam]));
    attachPlayer('reg-' + cam, canvas, cam);
    $('#reg-form', main).hidden = true;
  };
  sel.onchange = wireCam;
  hub.videoOn.clear();
  hub.videoOn.add(cam);
  hub.syncVideoWants();
  vp.onFrameClick = (x, y, results) => {
    const r = hub.lastByCam.get(cam);
    if (!r || !r.b) return;
    const cw = canvas.width; const ch = canvas.height;
    for (const b of r.b) {
      if (x * cw >= b[0] && x * cw <= b[2] && y * ch >= b[1] && y * ch <= b[3]) {
        track = b[4];
        $('#reg-track', main).textContent = track;
        $('#reg-form', main).hidden = false;
        return;
      }
    }
    toast('No face at that point on the displayed frame');
  };
  cleanups.push(hub.onResult((m) => {
    if (m.cam === cam) vp.setResult(m);
  }));
  $('#reg-form', main).onsubmit = (e) => {
    e.preventDefault();
    if (!track) return;
    const emp = $('#reg-id', main).value.trim();
    const name = $('#reg-name', main).value.trim() || emp;
    if (!emp) return;
    if (!confirm(`Enroll track ${track} as ${emp}? May replace an existing gallery label.`)) return;
    label = (label % 9000) + 1;
    hub.send({ op: 'enroll', cam, track, label, name: emp });
    toast('Enrollment sent…');
  };
}

// ---------- Register faces with this device's camera: the capture of the camera test page's "Add a person"
// (../index.html, /enroll). One person looks into the camera; up to G_ROWS faces are taken while the head turns,
// each sent with "combine": true, and the service keeps their mean as the person's one row. A further face is
// taken when the face in view scores under G_NEW against the row (it adds something) and over G_FLOOR (it is
// still a clear face). The numbers are the test page's, set with the default recogniser.
const G_ROWS = 8;
const G_NEW = 0.70;
const G_FLOOR = 0.30;
const G_GAP_MS = 1200;
const G_MAX_MS = 60000;

function viewRegisterDevice(main, cam) {
  hub.videoOn.clear();
  hub.videoOn.add(cam);
  hub.syncVideoWants();
  main.innerHTML = `
    <div class="callout">The person looks into this device's camera, alone in the picture. Up to ${G_ROWS} faces are taken while the head turns and kept as one person. Registering an employee ID again replaces its face. Names persist only when <code>FP_DB</code> is configured.</div>
    <div class="feed-stage" style="margin-top:12px"><canvas id="reg-canvas" width="1280" height="720"></canvas>
      <div class="feed-placeholder" id="reg-ph">Waiting for video…</div></div>
    <form class="row" id="reg-form" style="margin-top:12px">
      <input type="text" id="reg-id" placeholder="Employee ID" maxlength="60" required aria-label="Employee ID">
      <input type="text" id="reg-name" placeholder="Name" maxlength="200" aria-label="Name">
      <button type="submit" class="primary" id="reg-begin">Start capture</button>
      <button type="button" id="reg-done" hidden>Done</button>
      <button type="button" id="reg-stop">Stop this device's camera</button>
    </form>
    <p id="reg-say" role="status" style="margin-top:10px"></p>
    <progress id="reg-prog" max="${G_ROWS}" value="0" hidden aria-label="Faces taken"></progress>`;
  const vp = attachPlayer('reg-' + cam, $('#reg-canvas', main), cam);
  vp.onFirstFrame = () => { const ph = $('#reg-ph'); if (ph) ph.hidden = true; };
  const sayEl = $('#reg-say', main);
  const prog = $('#reg-prog', main);
  const g = { on: false, id: '', person: '', label: -1, spare: -1, pending: -1, n: 0, last: 0, t0: 0, said: '' };
  const say = (text) => { if (text !== g.said) { g.said = text; sayEl.textContent = text; } };
  const end = (why) => {
    if (!g.on) return;
    g.on = false;
    $('#reg-done', main).hidden = true;
    $('#reg-begin', main).disabled = false;
    $('#reg-id', main).disabled = false;
    $('#reg-name', main).disabled = false;
    say(g.n ? `${g.id}: stored from ${g.n} face${g.n > 1 ? 's' : ''}${why ? ' (' + why + ')' : ''}.` : `Nothing stored${why ? ': ' + why : ''}.`);
  };
  const freeLabel = () => {
    let label = 0;
    while (hub.names.has(String(label))) label++;
    return label;
  };
  $('#reg-form', main).onsubmit = (e) => {
    e.preventDefault();
    const id = $('#reg-id', main).value.trim();
    if (!id || g.on) return;
    for (const [l, n] of [...hub.names]) {            // the same employee ID again: the old face goes first
      if (n === id) { hub.send({ op: 'forget', label: +l }); hub.names.delete(l); }
    }
    Object.assign(g, { on: true, id, person: $('#reg-name', main).value.trim(), label: -1, spare: -1, pending: -1, n: 0, last: 0, t0: performance.now() });
    prog.value = 0;
    prog.hidden = false;
    $('#reg-done', main).hidden = false;
    $('#reg-begin', main).disabled = true;
    $('#reg-id', main).disabled = true;
    $('#reg-name', main).disabled = true;
    say('Look at the camera.');
  };
  $('#reg-done', main).onclick = () => end('');
  $('#reg-stop', main).onclick = () => { end('the camera was stopped'); hub.removeCamera(cam); };
  cleanups.push(hub.onEnroll((m) => {
    if (!g.on || m.label !== g.pending) return false;
    if (m.event === 'enrolled') {
      g.n++;
      g.last = performance.now();
      prog.value = g.n;
      if (g.label < 0) g.label = m.label; else g.spare = m.label;
    } else if (g.label < 0) hub.names.delete(String(m.label));     // the person's row was not made after all
    g.pending = -1;
    if (g.n >= G_ROWS) end('');
    return true;
  }));
  cleanups.push(hub.onResult((m) => {
    if (m.cam !== cam) return;
    vp.setResult(m);
    if (!g.on) return;
    const now = performance.now();
    if (now - g.t0 > G_MAX_MS) { end('time is up'); return; }
    const boxes = m.b || [];
    if (boxes.length !== 1) { say(boxes.length ? 'One person only, please.' : 'No face in view.'); return; }
    const b = boxes[0];
    const mine = b[6] < 0 || b[6] === g.label || b[6] === g.spare || b[6] === g.pending;
    if (!mine) say('This face is already stored under another name.');
    else if (g.pending >= 0) say('Storing…');
    else if (!b[5]) say('Hold still…');
    else if (g.n && !(b[8] > G_FLOOR && b[8] < G_NEW && now - g.last > G_GAP_MS)) say(`${g.n} of ${G_ROWS}. Turn your head slowly: left, up, right, down.`);
    else {
      const label = freeLabel();                       // the person's row first, then a spare one each time
      if (label >= 300) { end('the name list is full'); return; }
      if (!g.n) hub.names.set(String(label), g.id);
      g.pending = label;
      const msg = { op: 'enroll', cam, track: b[4], label, name: g.id, combine: true };
      if (!g.n && g.person) msg.person_name = g.person;
      hub.send(msg);
    }
  }));
  cleanups.push(() => { g.on = false; });
}

function viewUploads(main, title) {
  title.textContent = 'Video uploads';
  hub.setResults(false);
  hub.videoOn.clear();
  releasePlayers();
  const blocked = config.standing || !config.uploads;
  main.innerHTML = `
    ${blocked ? '<div class="callout bad"><strong>Unavailable while fixed cameras are running</strong> (standing session). Uploads need a client-owned session.</div>' : ''}
    <div class="panel">
      <p class="muted">Accepted formats: mp4, m4v, mov, mkv, webm, ts, h264, h265. Max ${config.upload_max_mb} MB.</p>
      <input type="file" id="up-file" accept="video/*" ${blocked ? 'disabled' : ''}>
      <p id="up-status" class="muted" style="margin-top:10px"></p>
      <button type="button" class="primary" id="up-start" disabled>Start playback / analysis</button>
      <button type="button" id="up-stop" disabled>Stop</button>
    </div>`;
  let uploadId = null;
  const status = $('#up-status', main);
  $('#up-file', main).onchange = async (ev) => {
    const f = ev.target.files[0];
    if (!f || blocked) return;
    if (f.size > config.upload_max_mb * 1048576) { status.textContent = 'File too large'; return; }
    status.textContent = 'Uploading…';
  const xhr = new XMLHttpRequest();
    xhr.open('POST', '/upload');
    xhr.setRequestHeader('X-FP-Upload', '1');
    xhr.setRequestHeader('X-FP-Name', f.name.replace(/[^\x20-\x7e]/g, '_'));
    xhr.onload = () => {
      let j = null;
      try { j = JSON.parse(xhr.responseText); } catch (e) { /* */ }
      if (xhr.status === 200 && j && j.upload) {
        uploadId = j.upload;
        status.textContent = `Uploaded ${f.name} (${j.bytes} bytes). Start when ready.`;
        $('#up-start', main).disabled = false;
      } else status.textContent = (j && j.message) || `Upload failed (${xhr.status})`;
    };
    xhr.onerror = () => { status.textContent = 'Upload failed: no response'; };
    xhr.send(f);
  };
  $('#up-start', main).onclick = () => {
    if (!uploadId) return;
    if (!confirm('Starting a session replaces any existing client-owned run.')) return;
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss' : 'ws') + '://' + location.host + '/ws');
    ws.onopen = () => {
      ws.send(JSON.stringify({ op: 'start', sources: [{ upload: uploadId }] }));
      status.textContent = 'Starting session…';
      $('#up-stop', main).disabled = false;
    };
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.event === 'ready') status.textContent = 'Playing / analyzing (loops until stop).';
      if (m.event === 'error') status.textContent = m.message || 'Error';
    };
    hub.uploadSession = ws;
  };
  $('#up-stop', main).onclick = () => {
    if (hub.uploadSession) {
      try { hub.uploadSession.send(JSON.stringify({ op: 'stop' })); hub.uploadSession.close(); } catch (e) { /* */ }
      hub.uploadSession = null;
    }
    status.textContent = 'Stopped.';
    $('#up-stop', main).disabled = true;
  };
}

function render() {
  for (const fn of cleanups.splice(0)) fn();
  reportControls?.unmount();
  reportControls = null;
  stopReport();               // after the form is gone: its last word can be a search
  route = parseRoute();
  paintNav();
  setStatus();
  const main = $('#main');
  const title = $('#route-title');
  const p = route.parts;
  const seg = p[0] || 'home';
  if (seg === 'home' || seg === '') viewHome(main, title);
  else if (seg === 'cameras' && p.length === 1) viewCamerasGrid(main, title);
  else if (seg === 'cameras' && p.length === 3 && p[2] === 'zones') viewDrawZone(main, title, +p[1]);
  else if (seg === 'cameras' && p.length >= 2) viewCameraLive(main, title, +p[1]);
  else if (seg === 'configure') viewConfigure(main, title);
  else if (seg === 'register') viewRegister(main, title);
  else if (seg === 'uploads') viewUploads(main, title);
  else if (seg === 'people' && p[1]) viewPerson(main, title, p[1], p[2]);
  else {
    title.textContent = 'Not found';
    main.innerHTML = '<div class="empty-state"><a class="link" href="#/">Go home</a></div>';
  }
}

async function boot() {
  wireSkipLink();
  wireMenu();
  await configReady;
  hub.connect();
  // The cameras change under the screens: a camera is added, connects, drops, or the session ends. Each screen
  // follows what it shows, and no more: a redraw would end a capture or throw away what is being typed.
  let seen = { set: '', states: '', dev: false, phase: '' };
  hub.on(() => {
    setStatus();
    const now = {
      set: hub.cameras.map((c) => c.cam).join(','),
      states: hub.cameras.map((c) => `${c.cam}:${c.state || ''}:${c.detail || ''}`).join(','),
      dev: hub.cameras.some((c) => c.kind === 'device'),
      phase: hub.session ? (hub.session.ready === false ? 'starting' : 'live') : (hub.device ? 'opening' : 'idle'),
    };
    const p = route.parts;
    const seg = p[0] || 'home';
    const moved = now.set !== seen.set || now.phase !== seen.phase;
    let again = false;
    if (seg === 'cameras' && p.length === 1) {
      again = moved;
      if (!again && now.states !== seen.states) paintCamStates();
    } else if (seg === 'cameras') again = now.set !== seen.set && !hub.cameras.some((c) => c.cam === +p[1]);
    else if (seg === 'configure') { if (moved || now.states !== seen.states || !!hub.device !== seen.opening) paintConfigRows(); }
    else if (seg === 'register') again = now.dev !== seen.dev || now.phase !== seen.phase || (config.standing && now.set !== seen.set);
    seen = { ...now, opening: !!hub.device };
    if (again) render();
  });
  // A tab that is not in view is not drawn, but its video keeps coming. The players keep two seconds of it at
  // most and go on at the newest picture when the tab is back (fp-video.js). After HIDE_MS out of view the video
  // is stopped altogether; results, counts and this device's camera go on.
  const HIDE_MS = 15000;
  let hideTimer = 0;
  document.addEventListener('visibilitychange', () => {
    clearTimeout(hideTimer);
    if (document.hidden) {
      hideTimer = setTimeout(() => {
        hub.pauseVideo();
        for (const pl of players.values()) pl.vp.drop();
      }, HIDE_MS);
    } else hub.resumeVideo();
  });
  window.addEventListener('hashchange', () => {
    render();
    $('#main').focus({ preventScroll: true });
  });
  setInterval(() => {
    hub._recomputeLive(Math.floor(Date.now() / 1000));
    const live = $('#live-snapshot');
    if (live) live.innerHTML = liveBlockHtml();
  }, 1000);
  render();
}

boot();