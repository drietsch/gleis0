/* Gleis Null · View: virtual flight over the Stieglbahn.
 * CesiumJS over our own Gaussian-splat model of the corridor (SPLAT_WORLD,
 * built by tools/view-splats), with optional extra splat layers or Google
 * Photorealistic 3D Tiles instead (see config.js and README.md). Without them
 * it flies over Austria's official aerial photos (basemap.at orthophoto,
 * OpenStreetMap beyond the border).
 *
 * URL options:  #stop=N   jump to station N (1–6)
 *               ?t=SEC    start paused at SEC seconds
 *               ?paused   start paused
 *               ?fallback force the aerial-photo view (skip the 3D model)
 */
(() => {
'use strict';

const CFG = window.GLEIS_VIEW_CONFIG || {};
const F = Object.assign(
  { speed: 42, altitude: 95, back: 190, ahead: 160, blend: 3, fov: 50, groundHeight: 474, resumeBlend: 1.4 },
  CFG.FLIGHT || {}
);
const $ = (s) => document.querySelector(s);
const qs = new URLSearchParams(location.search);
const isLocal = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const ACCENT = '#C33D2E', PAPER = '#f4f1ea', INK = '#16130f';

const setStatus = (msg) => { $('#loader-status').textContent = msg; };
function fail(msg, err) {
  console.error('[view]', msg, err || '');
  setStatus(msg);
  document.documentElement.classList.add('failed');
}
if (!window.Cesium) { fail('CesiumJS konnte nicht geladen werden.'); return; }

const C3 = Cesium.Cartesian3;
const DEG = Math.PI / 180, R = 6371008.8;
const clamp01 = (x) => Math.min(1, Math.max(0, x));
const smooth = (x) => { x = clamp01(x); return x * x * (3 - 2 * x); };
const easeInOut = (x) => 0.5 - 0.5 * Math.cos(Math.PI * clamp01(x));
const lerp = (a, b, t) => a + (b - a) * t;
const fmtKm = (m) => (Math.max(0, m) / 1000).toFixed(2).replace('.', ',');
const fmtTime = (s) => { s = Math.max(0, Math.round(s)); return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0'); };

/* ───────────── path: local metric frame + centripetal Catmull-Rom ───────────── */

function catmull(p0, p1, p2, p3, u) {
  const d = (a, b) => Math.max(1e-3, Math.sqrt(Math.hypot(b[0] - a[0], b[1] - a[1])));
  const t0 = 0, t1 = t0 + d(p0, p1), t2 = t1 + d(p1, p2), t3 = t2 + d(p2, p3);
  const t = t1 + (t2 - t1) * u;
  const L = (a, b, ta, tb) => { const w = (tb - t) / (tb - ta), v = (t - ta) / (tb - ta); return [a[0] * w + b[0] * v, a[1] * w + b[1] * v]; };
  const A1 = L(p0, p1, t0, t1), A2 = L(p1, p2, t1, t2), A3 = L(p2, p3, t2, t3);
  return L(L(A1, A2, t0, t2), L(A2, A3, t1, t3), t1, t2);
}

function makePath(coords) {
  const lons = coords.map((c) => c[0]), lats = coords.map((c) => c[1]);
  const lon0 = (Math.min(...lons) + Math.max(...lons)) / 2, lat0 = (Math.min(...lats) + Math.max(...lats)) / 2;
  const kx = R * Math.cos(lat0 * DEG) * DEG, ky = R * DEG;
  const toXY = (c) => [(c[0] - lon0) * kx, (c[1] - lat0) * ky];
  const toLL = (x, y) => [lon0 + x / kx, lat0 + y / ky];

  const P = [];
  for (const c of coords) {
    const p = toXY(c), q = P[P.length - 1];
    if (!q || Math.hypot(p[0] - q[0], p[1] - q[1]) > 0.5) P.push(p);
  }
  let rawLen = 0;
  for (let i = 1; i < P.length; i++) rawLen += Math.hypot(P[i][0] - P[i - 1][0], P[i][1] - P[i - 1][1]);

  const n = P.length, xs = [], ys = [];
  const mirror = (a, b) => [2 * a[0] - b[0], 2 * a[1] - b[1]];
  for (let i = 0; i < n - 1; i++) {
    const p0 = i > 0 ? P[i - 1] : mirror(P[0], P[1]);
    const p3 = i < n - 2 ? P[i + 2] : mirror(P[n - 1], P[n - 2]);
    const p1 = P[i], p2 = P[i + 1];
    const steps = Math.max(2, Math.ceil(Math.hypot(p2[0] - p1[0], p2[1] - p1[1]) / 1.5));
    for (let k = 0; k < steps; k++) { const q = catmull(p0, p1, p2, p3, k / steps); xs.push(q[0]); ys.push(q[1]); }
  }
  xs.push(P[n - 1][0]); ys.push(P[n - 1][1]);
  const cs = new Float64Array(xs.length);
  for (let i = 1; i < xs.length; i++) cs[i] = cs[i - 1] + Math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]);
  const length = cs[cs.length - 1];

  function xyAt(s) {
    s = Math.min(length, Math.max(0, s));
    let lo = 0, hi = cs.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (cs[m] <= s) lo = m; else hi = m; }
    const t = (s - cs[lo]) / ((cs[hi] - cs[lo]) || 1);
    return [lerp(xs[lo], xs[hi], t), lerp(ys[lo], ys[hi], t)];
  }
  return { toXY, toLL, xyAt, length, rawLen, raw: P };
}

/* ───────────── state ───────────── */

let viewer, path, routeCoords = [], stops = [], segs = [], T = 0, mode = 'fallback', googleTiles = null, trackEntity = null;
let splatWorld = null;               // own splat model of the corridor (mode 'splat')
let profile = [];                    // [{s, h}] ground height along the path
let t = 0, playing = false, free = false, scrubbing = false, wasPlaying = false;
let resume = null;                   // {pos, dir, start} blend from free camera back to flight
let lastNow = performance.now(), capIndex = -2, capToken = 0;

function groundAt(s) {
  const n = profile.length;
  if (n < 2) return n ? profile[0].h : 0;
  if (s <= profile[0].s) return profile[0].h;
  if (s >= profile[n - 1].s) return profile[n - 1].h;
  let lo = 0, hi = n - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (profile[m].s <= s) lo = m; else hi = m; }
  const a = profile[lo], b = profile[hi];
  return lerp(a.h, b.h, (s - a.s) / ((b.s - a.s) || 1));
}
const cartXY = (x, y, h) => { const ll = path.toLL(x, y); return C3.fromDegrees(ll[0], ll[1], h); };
const lookDir = (from, to) => C3.normalize(C3.subtract(to, from, new C3()), new C3());

/* ───────────── camera poses ───────────── */

function chasePose(s) {
  const g = path.xyAt(s), a = path.xyAt(s - 70), b = path.xyAt(s + 70);
  let dx = b[0] - a[0], dy = b[1] - a[1];
  const dl = Math.hypot(dx, dy) || 1; dx /= dl; dy /= dl;
  const pos = cartXY(g[0] - dx * F.back, g[1] - dy * F.back, groundAt(s) + F.altitude);
  const q = path.xyAt(s + F.ahead);
  return { pos, dir: lookDir(pos, cartXY(q[0], q[1], groundAt(s + F.ahead))) };
}

function stopPose(st, u) {
  const hdg = (st.heading + (st.orbit || 0) * u) * DEG, pitch = st.pitch * DEG;
  const target = C3.fromDegrees(st.look[0], st.look[1], groundAt(st.sd));
  const horiz = st.range * Math.cos(pitch), vert = -st.range * Math.sin(pitch);
  const enu = Cesium.Transforms.eastNorthUpToFixedFrame(target);
  const pos = Cesium.Matrix4.multiplyByPoint(enu, new C3(-Math.sin(hdg) * horiz, -Math.cos(hdg) * horiz, vert), new C3());
  return { pos, dir: lookDir(pos, target) };
}

function blend(a, b, w) {
  if (w <= 0) return a;
  if (w >= 1) return b;
  const dir = C3.lerp(a.dir, b.dir, w, new C3());
  return { pos: C3.lerp(a.pos, b.pos, w, new C3()), dir: C3.magnitude(dir) < 1e-6 ? b.dir : C3.normalize(dir, dir) };
}

function applyPose(p) {
  const normal = Cesium.Ellipsoid.WGS84.geodeticSurfaceNormal(p.pos, new C3());
  const right = C3.normalize(C3.cross(p.dir, normal, new C3()), new C3());
  const up = C3.cross(right, p.dir, new C3());
  viewer.camera.setView({ destination: p.pos, orientation: { direction: p.dir, up } });
}

/* ───────────── timeline ───────────── */

function buildTimeline() {
  segs = []; T = 0;
  stops.forEach((st, i) => {
    if (i > 0) {
      const prev = stops[i - 1], dist = st.sd - prev.sd;
      let seg;
      if (dist < 300) {
        const camDist = C3.distance(stopPose(prev, 1).pos, stopPose(st, 0).pos);
        seg = { type: 'direct', a: i - 1, b: i, dur: Math.min(9, Math.max(4, camDist / 450)) };
      } else {
        seg = { type: 'travel', a: i - 1, b: i, dur: dist / F.speed };
      }
      seg.t0 = T; T += seg.dur; segs.push(seg);
    }
    st.t0 = T;
    segs.push({ type: 'dwell', a: i, t0: T, dur: st.dwell });
    T += st.dwell;
  });
}

function frameAt(time) {
  time = Math.min(T, Math.max(0, time));
  let seg = segs[segs.length - 1];
  for (const sg of segs) { if (time < sg.t0 + sg.dur) { seg = sg; break; } }
  const k = clamp01((time - seg.t0) / seg.dur);

  if (seg.type === 'dwell') {
    const st = stops[seg.a];
    return { pose: stopPose(st, k), s: st.sd, cap: seg.a };
  }
  const A = stops[seg.a], B = stops[seg.b];
  if (seg.type === 'direct') {
    const e = easeInOut(k);
    return { pose: blend(stopPose(A, 1), stopPose(B, 0), e), s: lerp(A.sd, B.sd, e), cap: k < 0.3 ? seg.a : k > 0.7 ? seg.b : -1 };
  }
  const s = lerp(A.sd, B.sd, easeInOut(k));
  const local = time - seg.t0, bd = Math.min(F.blend, seg.dur * 0.35);
  const wa = 1 - smooth(local / bd), wb = smooth((local - (seg.dur - bd)) / bd);
  let pose = chasePose(s);
  pose = blend(pose, stopPose(A, 1), wa);
  pose = blend(pose, stopPose(B, 0), wb);
  return { pose, s, cap: wa > 0.6 ? seg.a : wb > 0.6 ? seg.b : -1 };
}

/* ───────────── UI ───────────── */

const ui = {
  play: $('#play'), playIcon: $('#play-icon'), prev: $('#prev'), next: $('#next'), free: $('#free'),
  scrub: $('#scrub'), ticks: $('#ticks'), time: $('#time'), km: $('#km'), mmKm: $('#mm-km'),
  caption: $('#caption'), toast: $('#toast'), banner: $('#banner'),
};
const ICON = { play: '<path d="M4 2l10 6-10 6z"/>', pause: '<path d="M3 2h4v12H3zM9 2h4v12H9z"/>', replay: '<path d="M8 2a6 6 0 1 1-5.6 3.9l1.9.7A4 4 0 1 0 8 4v2.5L4 3.2 8 0z"/>' };

function updatePlayButton() {
  const ended = t >= T - 1e-3 && !playing;
  const kind = playing ? 'pause' : ended ? 'replay' : 'play';
  ui.playIcon.innerHTML = ICON[kind];
  const label = playing ? 'Pause' : ended ? 'Nochmal fliegen' : 'Abspielen';
  ui.play.setAttribute('aria-label', label);
}

let toastTimer = 0;
function toast(msg) {
  ui.toast.textContent = msg; ui.toast.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => ui.toast.classList.remove('on'), 2600);
}

function showCaption(i) {
  if (i === capIndex) return;
  const first = capIndex === -2;
  capIndex = i;
  const token = ++capToken;
  ui.caption.classList.remove('on');
  setTimeout(() => {
    if (token !== capToken || i < 0) return;
    const st = stops[i];
    ui.caption.querySelector('.kicker').textContent = st.kicker;
    ui.caption.querySelector('h2').textContent = st.title;
    ui.caption.querySelector('p').textContent = st.text;
    const actions = ui.caption.querySelector('.actions');
    actions.hidden = !st.cta;
    if (st.cta) { const a = $('#cta'); a.href = st.cta.href; a.textContent = st.cta.label + ' →'; }
    ui.caption.classList.add('on');
  }, first ? 0 : 380);
}

function buildTicks() {
  ui.ticks.innerHTML = '';
  let n = 0;
  stops.forEach((st, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'tick' + (st.kind === 'overview' ? ' ov' : '');
    b.style.left = (st.t0 / T * 100) + '%';
    const label = st.kind === 'station' ? `${String(++n).padStart(2, '0')} ${st.title}` : st.title;
    b.setAttribute('aria-label', 'Springe zu: ' + label);
    b.innerHTML = `<span>${label.replace(/[<&>]/g, '')}</span>`;
    b.addEventListener('click', () => seek(st.t0 + 0.01, playing));
    ui.ticks.appendChild(b);
  });
}

let mm = null;
function buildMinimap() {
  const P = path.raw, xs = P.map((p) => p[0]), ys = P.map((p) => p[1]);
  const minx = Math.min(...xs), maxx = Math.max(...xs), miny = Math.min(...ys), maxy = Math.max(...ys);
  const W = 164, pad = 12, sc = (W - 2 * pad) / Math.max(maxx - minx, maxy - miny);
  const H = Math.round((maxy - miny) * sc + 2 * pad);
  const ox = (W - (maxx - minx) * sc) / 2;
  const map = (x, y) => [ox + (x - minx) * sc, pad + (maxy - y) * sc];
  const svg = $('#mm');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  const d = P.map((p, i) => (i ? 'L' : 'M') + map(p[0], p[1]).map((v) => v.toFixed(1)).join(' ')).join('');
  let html = `<path class="mm-route" d="${d}"/><path class="mm-done" id="mm-done" d="${d}"/>`;
  let n = 0;
  const stopEls = [];
  stops.forEach((st, i) => {
    if (st.kind !== 'station') return;
    n++;
    const q = path.xyAt(st.sd), m = map(q[0], q[1]);
    const side = m[0] > W / 2 ? -9 : 9;
    html += `<circle class="mm-stop" data-i="${i}" cx="${m[0].toFixed(1)}" cy="${m[1].toFixed(1)}" r="3.6"/>` +
      `<text class="mm-num" x="${(m[0] + side).toFixed(1)}" y="${(m[1] + 3).toFixed(1)}" text-anchor="${side < 0 ? 'end' : 'start'}">${String(n).padStart(2, '0')}</text>`;
    stopEls.push(i);
  });
  html += '<circle class="mm-dot" id="mm-dot" r="4.6" cx="0" cy="0"/>';
  svg.innerHTML = html;
  const done = $('#mm-done'), len = done.getTotalLength();
  done.style.strokeDasharray = `${len} ${len}`;
  mm = { map, dot: $('#mm-dot'), done, len, stops: [...svg.querySelectorAll('.mm-stop')] };
  $('#mm-total').textContent = fmtKm(path.rawLen);
}

function updateUI(f) {
  const kmRaw = f.s * (path.rawLen / path.length);
  ui.km.textContent = fmtKm(kmRaw);
  ui.mmKm.textContent = fmtKm(kmRaw);
  ui.time.textContent = `${fmtTime(t)} / ${fmtTime(T)}`;
  if (!scrubbing) ui.scrub.value = String(Math.round(t / T * 1000));
  ui.scrub.style.setProperty('--p', (t / T * 100) + '%');
  showCaption(free ? capIndex : f.cap);
  if (mm) {
    const q = path.xyAt(f.s), m = mm.map(q[0], q[1]);
    mm.dot.setAttribute('cx', m[0].toFixed(1)); mm.dot.setAttribute('cy', m[1].toFixed(1));
    mm.done.style.strokeDashoffset = String(mm.len * (1 - f.s / path.length));
    mm.stops.forEach((el) => el.classList.toggle('on', stops[+el.dataset.i].sd <= f.s + 1));
  }
  [...ui.ticks.children].forEach((el, i) => el.classList.toggle('on', i === f.cap));
}

/* ───────────── controls ───────────── */

function startResumeBlend() {
  const cam = viewer.camera;
  resume = { pos: C3.clone(cam.positionWC), dir: C3.clone(cam.directionWC), start: performance.now() };
}

function setFree(on, quiet) {
  if (on === free) return;
  free = on;
  viewer.scene.screenSpaceCameraController.enableInputs = on;
  ui.free.setAttribute('aria-pressed', String(on));
  ui.free.innerHTML = on ? '<span class="long">Zurück zum </span>Flug' : '<span class="long">Freie </span>Kamera';
  if (on) {
    playing = false;
    if (!quiet) toast('Freie Kamera · ▶ setzt den Flug fort');
  } else {
    startResumeBlend();
  }
  updatePlayButton();
}

function play() {
  if (t >= T - 1e-3) t = 0;
  if (free) setFree(false);
  playing = true; updatePlayButton();
}
function pause() { playing = false; updatePlayButton(); }
function togglePlay() { playing ? pause() : play(); }

function seek(time, keepPlaying) {
  t = Math.min(T, Math.max(0, time));
  if (free) setFree(false);
  playing = !!keepPlaying && t < T;
  updatePlayButton();
}

function jumpStop(dir) {
  const cur = t + (dir > 0 ? 0.05 : -0.6);
  const list = stops.map((s) => s.t0);
  const target = dir > 0 ? list.find((x) => x > cur) : [...list].reverse().find((x) => x < cur);
  if (target !== undefined) seek(target + 0.01, playing);
  else if (dir < 0) seek(0, playing);
}

function stationTime(n) {
  const st = stops.filter((s) => s.kind === 'station')[n - 1];
  return st ? st.t0 + 0.01 : null;
}

function wireControls() {
  ui.play.addEventListener('click', togglePlay);
  ui.prev.addEventListener('click', () => jumpStop(-1));
  ui.next.addEventListener('click', () => jumpStop(1));
  ui.free.addEventListener('click', () => setFree(!free));
  $('#replay').addEventListener('click', () => { seek(0, true); });

  ui.scrub.addEventListener('pointerdown', () => { scrubbing = true; wasPlaying = playing; playing = false; });
  ui.scrub.addEventListener('input', () => { t = (+ui.scrub.value / 1000) * T; if (free) setFree(false); if (!scrubbing) updatePlayButton(); });
  const endScrub = () => { if (!scrubbing) return; scrubbing = false; playing = wasPlaying && t < T; updatePlayButton(); };
  ui.scrub.addEventListener('pointerup', endScrub);
  ui.scrub.addEventListener('pointercancel', endScrub);
  ui.scrub.addEventListener('change', endScrub);

  // Grabbing the map while flying switches to the free camera.
  const canvas = viewer.scene.canvas;
  const grab = () => { if (!free) setFree(true); };
  canvas.addEventListener('pointerdown', grab, { capture: true });
  canvas.addEventListener('wheel', grab, { capture: true, passive: true });

  window.addEventListener('keydown', (e) => {
    if (e.target && (e.target.tagName === 'INPUT' && e.key.startsWith('Arrow'))) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.code === 'Space' && e.target && e.target.closest && e.target.closest('button, a')) return; // native activation
    if (e.code === 'Space') { e.preventDefault(); togglePlay(); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); jumpStop(1); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); jumpStop(-1); }
    else if (e.key === 'f' || e.key === 'F') setFree(!free);
  });

  window.addEventListener('hashchange', () => {
    const m = /stop=(\d+)/.exec(location.hash);
    const st = m && stationTime(+m[1]);
    if (st !== null && st !== undefined) seek(st, playing);
  });

  document.addEventListener('visibilitychange', () => { lastNow = performance.now(); });
}

/* ───────────── frame loop ───────────── */

function onPreUpdate() {
  const now = performance.now();
  const dt = Math.min(0.1, (now - lastNow) / 1000);
  lastNow = now;
  if (playing && !free) {
    t += dt;
    if (t >= T) { t = T; playing = false; updatePlayButton(); }
  }
  const f = frameAt(t);
  if (!free) {
    let pose = f.pose;
    if (resume) {
      const k = (now - resume.start) / (F.resumeBlend * 1000);
      if (k >= 1) resume = null;
      else pose = blend({ pos: resume.pos, dir: resume.dir }, pose, easeInOut(k));
    }
    applyPose(pose);
  }
  updateUI(f);
}

/* ───────────── scene ───────────── */

function addTrack() {
  const glow = new Cesium.PolylineGlowMaterialProperty({ color: Cesium.Color.fromCssColorString(ACCENT), glowPower: 0.22, taperPower: 1 });
  if (mode === 'splat') {
    // Splats can't be draped on: the line follows the rail height along the path.
    const pts = [];
    for (let s = 0; s <= path.length; s += 4) { const q = path.xyAt(s); pts.push(cartXY(q[0], q[1], groundAt(s) + 0.8)); }
    const q = path.xyAt(path.length); pts.push(cartXY(q[0], q[1], groundAt(path.length) + 0.8));
    trackEntity = viewer.entities.add({ name: 'Stieglbahn', polyline: { positions: pts, width: 8, arcType: Cesium.ArcType.NONE, material: glow } });
  } else {
    trackEntity = viewer.entities.add({
      name: 'Stieglbahn',
      polyline: {
        positions: C3.fromDegreesArray(routeCoords.flat()),
        clampToGround: true,
        width: 9,
        material: glow,
        classificationType: mode === 'google' ? Cesium.ClassificationType.CESIUM_3D_TILE : Cesium.ClassificationType.TERRAIN,
      },
    });
  }
  const onSplats = mode === 'splat';
  const href = onSplats ? Cesium.HeightReference.NONE : Cesium.HeightReference.CLAMP_TO_GROUND;
  let n = 0;
  for (const st of stops) {
    if (st.kind !== 'station') continue;
    n++;
    const q = path.xyAt(st.sd), ll = path.toLL(q[0], q[1]);
    viewer.entities.add({
      name: st.title,
      position: C3.fromDegrees(ll[0], ll[1], onSplats ? groundAt(st.sd) + 1.5 : 0),
      point: {
        pixelSize: 9, color: Cesium.Color.fromCssColorString(PAPER),
        outlineColor: Cesium.Color.fromCssColorString(ACCENT), outlineWidth: 3,
        heightReference: href, disableDepthTestDistance: Number.POSITIVE_INFINITY,
      },
      label: {
        text: `${String(n).padStart(2, '0')}  ${st.title.toUpperCase()}`,
        font: '600 12px "IBM Plex Mono", ui-monospace, monospace',
        fillColor: Cesium.Color.fromCssColorString(PAPER),
        showBackground: true, backgroundColor: Cesium.Color.fromCssColorString(INK).withAlpha(0.85),
        backgroundPadding: new Cesium.Cartesian2(8, 5),
        verticalOrigin: Cesium.VerticalOrigin.BOTTOM, pixelOffset: new Cesium.Cartesian2(0, -14),
        heightReference: href, disableDepthTestDistance: Number.POSITIVE_INFINITY,
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 6000),
      },
    });
  }
}

// Own Gaussian-splat model of the corridor (tools/view-splats): 3D Tiles built
// from the Land Salzburg surface model and the basemap.at orthophoto, plus
// corridor.json with the rail height along the route.
async function loadSplatWorld(W) {
  const [ts, cor] = await Promise.all([
    Cesium.Cesium3DTileset.fromUrl(W.tileset, {
      // phones and tablets: coarser detail, fewer splats to load and sort
      maximumScreenSpaceError: matchMedia('(pointer: coarse)').matches ? (W.sseMobile ?? 12) : (W.sse ?? 6),
      cullRequestsWhileMoving: false,     // the flight never stops moving: still load the detail along it
    }),
    fetch(W.corridor).then((r) => { if (!r.ok) throw new Error('corridor ' + r.status); return r.json(); }),
  ]);
  viewer.scene.primitives.add(ts);
  ts.tileFailed.addEventListener((e) => console.warn('[view] Splat-Kachel fehlgeschlagen:', e.url, e.message));
  // corridor.h: rail height every cor.step metres along the raw route
  const k = path.length / path.rawLen;
  profile = cor.h.map((h, i) => ({ s: Math.min(path.rawLen, i * cor.step) * k, h }));
  // The aerial-photo globe stays under the splats: through any gap it shows
  // the right place. cutGlobe removes it inside the model instead.
  if (W.cutGlobe && cor.hole) {
    viewer.scene.globe.clippingPolygons = new Cesium.ClippingPolygonCollection({
      polygons: [new Cesium.ClippingPolygon({ positions: C3.fromDegreesArray(cor.hole.flat()) })],
    });
  }
  viewer.creditDisplay.addStaticCredit(new Cesium.Credit('Höhenmodell © <a href="https://www.salzburg.gv.at/sagis" target="_blank" rel="noopener">Land Salzburg</a> (CC BY 4.0)', true));
  splatWorld = ts;
  return ts;
}

async function addSplats() {
  const list = Array.isArray(CFG.SPLATS) ? CFG.SPLATS : [];
  const clips = [];
  for (const sp of list) {
    try {
      const ts = sp.ionAssetId
        ? await Cesium.Cesium3DTileset.fromIonAssetId(sp.ionAssetId)
        : await Cesium.Cesium3DTileset.fromUrl(sp.url);
      if (sp.place) {
        ts.modelMatrix = Cesium.Transforms.headingPitchRollToFixedFrame(
          C3.fromDegrees(sp.place.lon, sp.place.lat, sp.place.height ?? F.groundHeight),
          new Cesium.HeadingPitchRoll((sp.place.heading || 0) * DEG, 0, 0)
        );
      }
      viewer.scene.primitives.add(ts);
      if (sp.clip && sp.clip.length > 2) clips.push(new Cesium.ClippingPolygon({ positions: C3.fromDegreesArray(sp.clip.flat()) }));
      console.info('[view] Splat-Layer geladen:', sp.name || sp.url || sp.ionAssetId);
    } catch (e) {
      console.warn('[view] Splat-Layer konnte nicht geladen werden:', sp.name || sp.url || sp.ionAssetId, e);
    }
  }
  if (clips.length && googleTiles) googleTiles.clippingPolygons = new Cesium.ClippingPolygonCollection({ polygons: clips });
}

async function sampleGround() {
  const N = 16, cartos = [], ss = [];
  for (let i = 0; i <= N; i++) {
    const s = path.length * i / N, q = path.xyAt(s), ll = path.toLL(q[0], q[1]);
    cartos.push(Cesium.Cartographic.fromDegrees(ll[0], ll[1])); ss.push(s);
  }
  const res = await viewer.scene.sampleHeightMostDetailed(cartos, trackEntity ? [trackEntity] : [], 1.0);
  const hs = res.map((c) => (c && Number.isFinite(c.height) ? c.height : NaN));
  const ok = hs.filter(Number.isFinite).sort((a, b) => a - b);
  if (ok.length < 5) return false;
  const med = ok[ok.length >> 1];
  // Trees, bridges and roofs next to the track would spike the profile: keep values near the median.
  profile = ss.map((s, i) => ({ s, h: Number.isFinite(hs[i]) && Math.abs(hs[i] - med) < 12 ? hs[i] : med }));
  console.info('[view] Geländehöhe entlang der Trasse:', profile.map((p) => p.h.toFixed(1)).join(' '));
  return true;
}

const withTimeout = (p, ms) => Promise.race([p, new Promise((res) => setTimeout(() => res('timeout'), ms))]);

// The aerial-photo view is a complete experience, so visitors get no banner:
// the notes below are for whoever runs the page locally.
function showBanner(reason) {
  if (!isLocal) return;
  const msg = {
    nokey: 'Luftbild-Ansicht ohne 3D-Stadtmodell. Für Google 3D einen Schlüssel in view/config.js eintragen.',
    eea: 'Google antwortet mit 403: Photorealistic 3D Tiles sind für Projekte mit Rechnungsadresse im EWR seit 8.7.2025 gesperrt. Luftbild-Ansicht aktiv.',
    error: 'Google 3D nicht verfügbar, Luftbild-Ansicht aktiv. Schlüssel, API und Referrer prüfen, Details in der Konsole.',
  }[reason];
  ui.banner.textContent = msg;
  ui.banner.hidden = false;
}

// Track geometry and the base map are both OpenStreetMap (ODbL).
const osmCredit = () => new Cesium.Credit('© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>-Mitwirkende', true);

// Austria's official 30 cm orthophoto (basemap.at, CC BY 4.0) over a muted
// OpenStreetMap base. basemap.at paints everything outside Austria pure white;
// colorToAlpha turns that white transparent so the base shows through there.
function addAerialImagery() {
  const layers = viewer.imageryLayers;
  const base = layers.addImageryProvider(new Cesium.OpenStreetMapImageryProvider({
    url: 'https://tile.openstreetmap.org/',
    credit: osmCredit(),     // same text as the track credit, so it shows once
  }));
  base.saturation = 0.25; base.brightness = 0.7; base.contrast = 0.9;
  const orthoProvider = new Cesium.UrlTemplateImageryProvider({
    url: 'https://mapsneu.wien.gv.at/basemap/bmaporthofoto30cm/normal/google3857/{z}/{y}/{x}.jpeg',
    tilingScheme: new Cesium.WebMercatorTilingScheme(),
    rectangle: Cesium.Rectangle.fromDegrees(8.78, 46.36, 17.5, 49.04),   // published extent
    minimumLevel: 6,     // nothing is served below
    maximumLevel: 19,
    credit: new Cesium.Credit('Luftbild © <a href="https://basemap.at" target="_blank" rel="noopener">basemap.at</a> (CC BY 4.0)', true),
  });
  orthoProvider.errorEvent.addEventListener(() => {});   // edge tiles 404; the base covers them
  const ortho = layers.addImageryProvider(orthoProvider);
  ortho.colorToAlpha = Cesium.Color.WHITE;
  ortho.colorToAlphaThreshold = 0.02;
}

async function main() {
  setStatus('Trasse wird geladen …');
  const [routeGJ, stopsJ] = await Promise.all([
    fetch('data/route.geojson').then((r) => { if (!r.ok) throw new Error('route ' + r.status); return r.json(); }),
    fetch('data/stops.json').then((r) => { if (!r.ok) throw new Error('stops ' + r.status); return r.json(); }),
  ]);
  const coords = routeGJ.features[0].geometry.coordinates;
  routeCoords = coords;
  path = makePath(coords);
  const scale = path.length / path.rawLen;
  stops = stopsJ.stops.map((st) => Object.assign({}, st, { sd: Math.min(path.length, st.s * scale) }));

  const googleKey = String(CFG.GOOGLE_MAPS_KEY || '').trim();
  const ionToken = String(CFG.CESIUM_ION_TOKEN || '').trim();
  if (ionToken) Cesium.Ion.defaultAccessToken = ionToken;
  const world = !qs.has('fallback') && CFG.SPLAT_WORLD && CFG.SPLAT_WORLD.tileset ? CFG.SPLAT_WORLD : null;
  const want3D = !qs.has('fallback') && !world && !!(googleKey || ionToken);
  let googleError = null;

  viewer = new Cesium.Viewer('globe', {
    baseLayer: false,
    baseLayerPicker: false, geocoder: false, homeButton: false, sceneModePicker: false, navigationHelpButton: false,
    animation: false, timeline: false, fullscreenButton: false, infoBox: false, selectionIndicator: false,
    creditContainer: document.getElementById('credits'),
    msaaSamples: 4,
  });
  const scene = viewer.scene;
  scene.screenSpaceCameraController.enableInputs = false;
  scene.globe.baseColor = Cesium.Color.fromCssColorString('#2a251f');
  scene.backgroundColor = Cesium.Color.fromCssColorString(INK);
  viewer.camera.frustum.fov = F.fov * DEG;
  viewer.cesiumWidget.screenSpaceEventHandler.removeInputAction(Cesium.ScreenSpaceEventType.LEFT_DOUBLE_CLICK);

  if (world) {
    setStatus('Splat-Modell wird geladen …');
    try {
      await loadSplatWorld(world);
      mode = 'splat';
    } catch (e) {
      console.warn('[view] Splat-Modell nicht verfügbar:', e);
    }
  }
  if (want3D) {
    setStatus('Stadtmodell wird geladen …');
    try {
      googleTiles = await Cesium.createGooglePhotorealistic3DTileset(
        googleKey ? { key: googleKey, onlyUsingWithGoogleGeocoder: true } : { onlyUsingWithGoogleGeocoder: true }
      );
      scene.primitives.add(googleTiles);
      scene.globe.show = false;
      mode = 'google';
      googleTiles.tileFailed.addEventListener((e) => console.warn('[view] Kachel fehlgeschlagen:', e.url, e.message));
    } catch (e) {
      googleError = e;
      console.warn('[view] Google Photorealistic 3D Tiles nicht verfügbar:', e);
      if (e && e.statusCode === 403) {
        console.warn('[view] 403 von tile.googleapis.com. Für Projekte mit EWR-Rechnungsadresse sind Photorealistic 3D Tiles seit 8.7.2025 gesperrt: https://developers.google.com/maps/comms/eea/map-tiles');
      }
    }
  }
  if (mode === 'google') {
    profile = [{ s: 0, h: F.groundHeight }, { s: path.length, h: F.groundHeight }];
  } else if (mode === 'splat') {
    addAerialImagery();            // surroundings beyond the splat corridor
  } else {
    profile = [{ s: 0, h: 0 }, { s: path.length, h: 0 }];
    addAerialImagery();
    showBanner(world ? 'error' : !want3D ? 'nokey' : googleError && googleError.statusCode === 403 ? 'eea' : 'error');
  }
  try { viewer.creditDisplay.addStaticCredit(osmCredit()); } catch (_) { /* older API */ }

  addTrack();
  buildTimeline();
  buildTicks();
  buildMinimap();
  wireControls();

  // Initial position: deep link, ?t=, or the start.
  const hashStop = /stop=(\d+)/.exec(location.hash);
  if (qs.has('t')) t = Math.min(T, Math.max(0, parseFloat(qs.get('t')) || 0));
  else if (hashStop && stationTime(+hashStop[1]) !== null) t = stationTime(+hashStop[1]);
  applyPose(frameAt(t).pose);
  scene.preUpdate.addEventListener(onPreUpdate);

  if (mode === 'google') {
    setStatus('Gelände wird vermessen …');
    const r = await withTimeout(sampleGround().catch((e) => { console.warn('[view] Höhenabfrage fehlgeschlagen:', e); return false; }), 9000);
    if (r === 'timeout') console.warn('[view] Höhenabfrage dauert zu lange, Standardhöhe bleibt.');
    buildTimeline(); buildTicks();
    setStatus('Stadtmodell wird geladen …');
    await withTimeout(new Promise((res) => {
      if (googleTiles.tilesLoaded) return res();
      const off = googleTiles.allTilesLoaded.addEventListener(() => { off(); res(); });
    }), 10000);
  } else if (mode === 'splat') {
    setStatus('Splat-Modell wird geladen …');
    await withTimeout(new Promise((res) => {
      if (splatWorld.tilesLoaded) return res();
      const off = splatWorld.allTilesLoaded.addEventListener(() => { off(); res(); });
    }), 15000);
  } else {
    await withTimeout(new Promise((res) => {
      const check = () => (scene.globe.tilesLoaded ? res() : setTimeout(check, 150));
      check();
    }), 6000);
  }
  addSplats();

  $('#loader').classList.add('done');
  window.gleisView = {
    play, pause, seek, get t() { return t; }, get T() { return T; }, get mode() { return mode; }, get viewer() { return viewer; }, get splats() { return splatWorld; },
    stations: () => stops.filter((s) => s.kind === 'station').map((s) => ({ title: s.title, t0: s.t0 })),
  };
  lastNow = performance.now();
  if (!reducedMotion && !qs.has('paused') && !qs.has('t')) play();
  else updatePlayButton();
}

main().catch((e) => fail('Die Ansicht konnte nicht starten.', e));
})();
