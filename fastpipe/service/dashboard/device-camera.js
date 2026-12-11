'use strict';

// This device's camera as a camera of the service: capture it, fit each picture into 1280x720, encode H.264 and
// send one message per frame (an 8-byte header, then the frame: "A video frame" in docs/api.md). These are the
// steps of the camera test page (../index.html), which is the only sender this was compared with.

export const W = 1280;
export const H = 720;
export const FPS = 30;
const USPF = Math.round(1e6 / FPS);     // microseconds per frame: the encoder's clock
const KEY_EVERY = 60;                   // a key frame every two seconds, as the test page sends

/** Why this browser cannot send its camera, or '' when it can. */
export function deviceCameraProblem() {
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return 'A browser gives a page the camera only over https or on localhost. Open this page that way.';
  }
  if (!('VideoEncoder' in window)) return 'This browser has no video encoder (WebCodecs). Use Chrome or Edge.';
  return '';
}

/** The cameras of this device. Their names are empty until the user has allowed the camera once. */
export async function listDeviceCameras() {
  try {
    const all = await navigator.mediaDevices.enumerateDevices();
    return all.filter((d) => d.kind === 'videoinput')
      .map((d, i) => ({ id: d.deviceId, label: d.label || `Camera ${i + 1}` }));
  } catch (e) {
    return [];
  }
}

async function encoderConfig() {
  const base = { width: W, height: H, bitrate: 3_500_000, framerate: FPS, latencyMode: 'realtime', avc: { format: 'annexb' } };
  for (const codec of ['avc1.42E01F', 'avc1.4D401F', 'avc1.64001F']) {
    for (const hardwareAcceleration of ['prefer-software', 'no-preference', 'prefer-hardware']) {
      const c = { ...base, codec, hardwareAcceleration };
      try { if ((await VideoEncoder.isConfigSupported(c)).supported) return c; } catch (e) { /* try the next */ }
    }
  }
  throw new Error('This browser cannot encode H.264 video.');
}

export class DeviceCamera {
  constructor() {
    this.stream = null;
    this.enc = null;
    this.sending = false;
    this.cam = 0;
    this.seq = 0;               // the next frame number of the slot
    this.first = 0;             // the number this run of frames began at: every KEY_EVERY from there is a key frame
    this.gen = 0;               // raised by close(): a read loop of an earlier open() then ends
    this.lastCap = 0;
    this.sent = 0;
    this.send = null;           // (Uint8Array) => void
    this.backlog = null;        // () => bytes the socket has not sent yet
    this.onEnded = null;        // the camera was unplugged, or the user took the permission back
    this.onError = null;        // (message) => void: the encoder failed
    this.work = 'OffscreenCanvas' in window ? new OffscreenCanvas(W, H) : Object.assign(document.createElement('canvas'), { width: W, height: H });
    this.wctx = this.work.getContext('2d', { alpha: false });
    this.video = null;
  }

  /** Ask for the camera. The browser shows its permission question here; a refusal throws. */
  async open(deviceId) {
    const video = { width: { ideal: W }, height: { ideal: H }, frameRate: { ideal: FPS } };
    if (deviceId) video.deviceId = { exact: deviceId };
    this.stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
    const track = this.stream.getVideoTracks()[0];
    track.addEventListener('ended', () => { if (this.stream && this.onEnded) this.onEnded(); });
    this.label = track.label || '';
    this._read(track);
  }

  // Chrome hands out the frames themselves (MediaStreamTrackProcessor). Elsewhere a <video> plays the stream and
  // its frames are taken as they are shown.
  async _read(track) {
    const gen = ++this.gen;
    if ('MediaStreamTrackProcessor' in window) {
      const reader = new MediaStreamTrackProcessor({ track, maxBufferSize: 2 }).readable.getReader();
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (done || gen !== this.gen) { if (value) value.close(); break; }
          try { this._frame(value, value.displayWidth, value.displayHeight); } finally { value.close(); }
        }
      } catch (e) { /* the camera was closed */ }
      try { reader.cancel(); } catch (e) { /* */ }
      return;
    }
    const v = Object.assign(document.createElement('video'), { muted: true, playsInline: true, srcObject: this.stream });
    this.video = v;
    try { await v.play(); } catch (e) { /* frames come once it plays */ }
    const step = () => {
      if (gen !== this.gen) return;
      if (v.readyState >= 2 && v.videoWidth) this._frame(v, v.videoWidth, v.videoHeight);
      if (v.requestVideoFrameCallback) v.requestVideoFrameCallback(step); else setTimeout(step, 1000 / FPS);
    };
    step();
  }

  // One picture from the camera: black bars where its shape is not 16:9, then to the encoder.
  _frame(src, sw, sh) {
    if (!this.sending || !this.enc || this.enc.state !== 'configured') return;
    const now = performance.now();
    if (now - this.lastCap < 1000 / FPS - 6) return;                 // a camera faster than 30 frames a second
    if (this.enc.encodeQueueSize > 4) return;                        // the encoder is behind: skip, do not queue
    if (this.backlog && this.backlog() > 1_500_000) return;          // the link is behind: skip before encoding
    this.lastCap = now;
    const s = Math.min(W / sw, H / sh);
    const dw = sw * s;
    const dh = sh * s;
    if (dw < W - 1 || dh < H - 1) { this.wctx.fillStyle = '#000'; this.wctx.fillRect(0, 0, W, H); }
    this.wctx.drawImage(src, (W - dw) / 2, (H - dh) / 2, dw, dh);
    let vf = null;
    try {
      vf = new VideoFrame(this.work, { timestamp: this.seq * USPF, duration: USPF });
      this.enc.encode(vf, { keyFrame: (this.seq - this.first) % KEY_EVERY === 0 });
      this.seq++;                                                    // frame numbers have no gaps
    } catch (e) {
      this._fail('Video encoder: ' + (e && e.message ? e.message : e));
    } finally {
      if (vf) try { vf.close(); } catch (e) { /* */ }
    }
  }

  _fail(message) {
    if (!this.sending) return;
    this.sending = false;
    if (this.onError) this.onError(message);
  }

  /**
   * Start encoding and sending as camera slot `cam`. Call it after the service's `ready`: earlier frames are dropped.
   * `firstSeq` is the slot's next frame number: 0 in a new session, and where the last run stopped when the camera
   * is used again in the same session, because a slot's numbers have no gaps. The run begins with a key frame.
   */
  async begin(cam, send, backlog, firstSeq = 0) {
    const cfg = await encoderConfig();
    this.cam = cam;
    this.send = send;
    this.backlog = backlog || null;
    this.seq = firstSeq;
    this.first = firstSeq;
    this.sent = 0;
    const enc = new VideoEncoder({
      output: (chunk) => {
        if (!this.sending || this.enc !== enc) return;
        const buf = new Uint8Array(8 + chunk.byteLength);
        const dv = new DataView(buf.buffer);
        dv.setUint8(0, this.cam);
        dv.setUint8(1, chunk.type === 'key' ? 1 : 0);
        dv.setUint32(4, Math.round(chunk.timestamp / USPF), true);
        chunk.copyTo(buf.subarray(8));
        this.sent++;
        this.send(buf);
      },
      error: (e) => { if (this.enc === enc) this._fail('Video encoder error: ' + e.message); },
    });
    enc.configure(cfg);
    this.enc = enc;
    this.sending = true;
  }

  /** Stop sending and give the camera back (its light goes out). */
  close() {
    this.sending = false;
    this.gen++;
    if (this.enc) { try { this.enc.close(); } catch (e) { /* */ } this.enc = null; }
    const stream = this.stream;
    this.stream = null;
    if (stream) for (const t of stream.getTracks()) t.stop();
    if (this.video) { this.video.srcObject = null; this.video = null; }
  }
}
