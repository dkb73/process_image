'use strict';

function findNal(au, hevc, want) {
  for (let i = 0; i + 4 < au.length; i++) {
    if (au[i] || au[i + 1] || au[i + 2] !== 1) continue;
    const t = hevc ? (au[i + 3] >> 1) & 63 : au[i + 3] & 31;
    if (want(t)) {
      let j = i + 3;
      while (j + 2 < au.length && !(au[j] === 0 && au[j + 1] === 0 && (au[j + 2] === 1 || au[j + 2] === 0))) j++;
      return au.subarray(i + 3, j + 2 < au.length ? j : au.length);
    }
    if (hevc ? t < 32 : t >= 1 && t <= 5) return null;
    i += 2;
  }
  return null;
}

function codecOf(codec, au) {
  if (codec === 1) {
    const sps = findNal(au, false, (t) => t === 7);
    return 'avc1.' + (sps && sps.length > 3
      ? [sps[1], sps[2], sps[3]].map((b) => b.toString(16).padStart(2, '0')).join('')
      : '64001f');
  }
  const sps = findNal(au, true, (t) => t === 33);
  if (!sps) return 'hev1.1.6.L153.B0';
  const p = (sps[3] >> 4) & 7;
  const p2 = ((sps[3] & 15) << 2) | ((sps[4] >> 6) & 3);
  return `hvc1.1.${p}.L${p2 === 0 ? 93 : p2 * 10}.B0`;
}

/** Decode one camera's FPV1 video messages from the bridge into a canvas (the layout is in docs/api.md). */
export class VideoPlayer {
  // cam: the camera slot to show. Every camera's video comes over the one socket; null shows whatever arrives.
  constructor(canvas, cam = null) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.cam = cam;
    this.vdec = null;
    this.vcodec = '';
    this.vstarted = false;          // a key frame has gone to the decoder: the frames after it can follow
    this.verr = 0;
    this.vts = 0;
    this.vwt = 0;                   // drawn video: start of the second its frame rate is measured over
    this.vwn = 0;
    this.onFirstFrame = null;
    this.vdrawn = false;
    this.vfail = false;
    this.vq = [];
    this.vchunks = [];
    this.vfps = 25;
    this.vnext = 0;
    this.vlast = 0;                 // when the last video message came, by this page's clock
    this.vrush = false;             // behind: only the newest decoded frame is shown until nothing waits
    this.shown = null;
    this.results = new Map();
    this.onFrameClick = null;
    this.w = 1280;
    this.h = 720;
    canvas.addEventListener('click', (e) => this._click(e));
  }

  close() {
    if (this.vdec) try { this.vdec.close(); } catch (e) { /* */ }
    this.vdec = null;
    this.vcodec = '';
    this.vstarted = false;
    this.vwt = 0;
    this.vnext = 0;
    this.vq.forEach((f) => f.close());
    this.vq = [];
    this.vchunks = [];
    if (this.shown) try { this.shown.close(); } catch (e) { /* */ }
    this.shown = null;
    this.results.clear();
  }

  // Forget the video that waits and go on at the next key frame; the picture shown stays. For a break in the video:
  // the page stopped asking for it, or nothing came for a while.
  drop() {
    this.vq.forEach((f) => f.close());
    this.vq = [];
    this.vchunks = [];
    this.vstarted = false;
    this.vrush = false;
    this.vnext = 0;
    this.vlast = 0;
  }

  // This page fell behind: a tab that is not in view is not drawn (the browser stops its animation frames) while
  // the video keeps coming, and a slow link delivers late. A decoder cannot leave frames out between key frames,
  // so what waits is cut at the newest key frame and the decoder starts again there. Without this every frame that
  // came while the tab was away was decoded and shown in a rush when it came back.
  _catchUp() {
    let k = 0;
    for (let i = this.vchunks.length - 1; i > 0; i--) if (this.vchunks[i].type === 'key') { k = i; break; }
    if (!k) return;                   // no later key frame waits: these frames can only be decoded in order
    const rest = this.vchunks.slice(k);
    const codec = this.vcodec;
    this.vq.forEach((f) => f.close());
    this.vq = [];
    this.openDecoder(codec);          // the frames the old decoder still held go with it
    if (!this.vdec) return;
    this.vchunks = rest;
    this.vstarted = true;
  }

  setResult(msg) {
    if (!msg || msg.b === undefined) return;
    this.results.set(msg.seq, msg.b);
    while (this.results.size > 120) {
      const k = this.results.keys().next().value;
      this.results.delete(k);
    }
  }

  feedDecoder() {
    const d = this.vdec;
    while (d && d.state === 'configured' && this.vchunks.length && this.vq.length + d.decodeQueueSize < 8) {
      try { d.decode(this.vchunks.shift()); } catch (e) { this.vstarted = false; this.vchunks = []; }
    }
  }

  openDecoder(codec) {
    if (this.vdec) try { this.vdec.close(); } catch (e) { /* */ }
    const dec = new VideoDecoder({
      output: (f) => {
        if (this.vdec !== dec) { f.close(); return; }
        this.vq.push(f);
        this.verr = 0;
      },
      // one bad frame is not the end: a new decoder is set up at the next key frame. Three in a row, or a codec
      // this browser does not have, and the picture is given up.
      error: (e) => {
        if (this.vdec !== dec) return;
        this.vdec = null;
        this.vcodec = '';
        this.vstarted = false;
        this.vchunks = [];
        if (++this.verr >= 3 || (e && e.name === 'NotSupportedError')) this.vfail = true;
      },
    });
    this.vdec = null;
    this.vcodec = '';
    this.vstarted = false;
    this.vchunks = [];
    try {
      dec.configure({ codec, optimizeForLatency: true });
      this.vdec = dec;
      this.vcodec = codec;
    } catch (e) {
      this.vfail = true;
    }
  }

  // One message: "FPV1", camera, codec, frame count, width, height, frames per second x 1000, arrival time (24
  // bytes); then 16 bytes per frame: its number (64-bit, all ones when it has no result), its size (32-bit), 1 for
  // a key frame, 3 zero bytes; then the frames back to back.
  onBinary(buf) {
    if (this.vfail || !(buf.byteLength >= 24)) return;
    const dv = new DataView(buf);
    if (dv.getUint32(0, true) !== 0x31565046) return; // FPV1
    if (this.cam !== null && dv.getUint8(4) !== this.cam) return;     // another camera's video
    const came = performance.now();
    if (this.vlast && came - this.vlast > 3000) this.drop();          // a break: what follows may not continue it
    this.vlast = came;
    const cb = dv.getUint8(5);
    const codec = cb & 0x7f;
    const isDrawn = (cb & 0x80) !== 0;
    const n = dv.getUint16(6, true);
    const fps = dv.getUint32(12, true) / 1000;
    const t0 = dv.getFloat64(16, true);
    if (isDrawn !== this.vdrawn) this.close();                        // frames of the two kinds are not mixed
    this.vdrawn = isDrawn;
    if (isDrawn) {
      // pieces of about 0.2 s: the rate is measured over a second of them, as the camera test page does
      if (!this.vwt) { this.vwt = t0; this.vwn = 0; if (fps >= 1) this.vfps = fps; }
      else {
        this.vwn += n;
        const w = t0 - this.vwt;
        if (w >= 1) { this.vfps += (Math.min(120, Math.max(1, this.vwn / w)) - this.vfps) * 0.3; this.vwt = t0; this.vwn = 0; }
      }
    } else if (fps >= 1) this.vfps = fps;
    this.w = dv.getUint16(8, true) || 1280;
    this.h = dv.getUint16(10, true) || 720;
    let off = 24 + 16 * n;
    for (let i = 0; i < n; i++) {
      const base = 24 + i * 16;
      const len = dv.getUint32(base + 8, true);
      const key = dv.getUint8(base + 12) === 1;
      if (off + len > buf.byteLength) return;
      const au = new Uint8Array(buf, off, len);
      off += len;
      if (key) {                       // a decoder is set up (again) at a key frame, from that frame's parameter sets
        const cc = codecOf(codec, au);
        if (!this.vdec || cc !== this.vcodec) this.openDecoder(cc);
      }
      if (!this.vdec || this.vdec.state !== 'configured' || (!this.vstarted && !key)) continue;
      this.vstarted = true;
      this.vchunks.push(new EncodedVideoChunk({ type: key ? 'key' : 'delta', timestamp: this.vts++, data: au }));
    }
    // nobody draws (tick is not called in a tab that is not in view): keep two seconds at most
    if (this.vchunks.length > Math.max(30, this.vfps * 2)) this._catchUp();
    this.feedDecoder();
  }

  tick(now) {
    if (this.vfail) return;
    this.feedDecoder();
    if (this.vq.length) {
      if (!this.vnext || now - this.vnext > 500) this.vnext = now;    // the first frame, or the page was not drawing
      if (now >= this.vnext) {
        let f = this.vq.shift();
        this.vnext += 1000 / this.vfps;
        // More than half a second waits: this page fell behind. A picture that is late and getting later is of no
        // use on a live view, so until nothing waits undecoded only the newest decoded frame is shown.
        if (this.vq.length + this.vchunks.length > this.vfps / 2) this.vrush = true;
        else if (!this.vchunks.length) this.vrush = false;
        while (this.vrush && this.vq.length) {
          f.close();
          f = this.vq.shift();
        }
        if (this.shown) try { this.shown.close(); } catch (e) { /* */ }
        else if (this.onFirstFrame) this.onFirstFrame();
        this.shown = f;
        const c = this.ctx;
        const cw = this.canvas.width;
        const ch = this.canvas.height;
        c.fillStyle = '#000';
        c.fillRect(0, 0, cw, ch);
        c.drawImage(f, 0, 0, cw, ch);
      }
    }
    // Over a second waits undecoded: go on at the newest key frame. After the drawing, not before it: a page that
    // is drawn once a second (a window that is covered) still shows a picture each time.
    if (this.vchunks.length > this.vfps) this._catchUp();
    this.feedDecoder();
  }

  drawOverlay(zones, drawing, cursor) {
    if (!this.shown || this.vdrawn) return;
    const c = this.ctx;
    const cw = this.canvas.width;
    const ch = this.canvas.height;
    for (const z of zones) {
      c.beginPath();
      z.pts.forEach((p, n) => (n ? c.lineTo(p[0] * cw, p[1] * ch) : c.moveTo(p[0] * cw, p[1] * ch)));
      c.closePath();
      c.strokeStyle = z.color || '#3b82f6';
      c.lineWidth = 2;
      c.stroke();
    }
    if (drawing && drawing.length) {
      c.setLineDash([6, 4]);
      c.beginPath();
      drawing.forEach((p, n) => (n ? c.lineTo(p[0] * cw, p[1] * ch) : c.moveTo(p[0] * cw, p[1] * ch)));
      if (cursor) c.lineTo(cursor[0] * cw, cursor[1] * ch);
      c.strokeStyle = '#fff';
      c.stroke();
      c.setLineDash([]);
    }
  }

  _click(e) {
    if (!this.onFrameClick) return;
    const rect = this.canvas.getBoundingClientRect();
    const x = (e.clientX - rect.left) / rect.width;
    const y = (e.clientY - rect.top) / rect.height;
    this.onFrameClick(x, y, this.results);
  }
}