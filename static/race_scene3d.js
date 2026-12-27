/* Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE. */
/*
 * The race in three dimensions: the same boats, trails, course and clock as the
 * flat chart, over the real coast. Loaded only when a viewer presses 3D, so a
 * phone that never does pays nothing for it.
 *
 * It holds no race logic. race_replay.js hands it, every frame, exactly what it
 * hands the flat chart -- where each boat is, its trail, the wind -- and this
 * draws them. What it adds is scenery:
 *
 *   the land     heights from the public Terrarium tiles, drawn 1.8 times their
 *                height so low hills read as hills, with satellite imagery on them
 *   the sea      flat, at sea level: there is no tide or wave height in it
 *   the light    the sun where it stood at that date, time and place
 *   the boats    one hull and rig for every boat, drawn larger than life so they
 *                can be seen, sails set for the hut's wind and the boat's course.
 *                Heel and trim are illustration; position and heading are data.
 *
 * Units are metres: x east, y up, z south, from the middle of the course.
 */
import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';

const RAD = Math.PI / 180;
const M_LAT = 111320;
const HEIGHT_URL = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png';
const IMAGE_URL = 'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg';
const LOW_M = 14;               // below this, the heights alone do not say what is land
const UPRIGHT = 1.8;            // how much taller than life the land is drawn
const BOAT_M = 12;              // the length the boat model is built at
const BOAT_PX = 46;             // ...and how long it is drawn at the middle of the view, in screen pixels
const MARK_M = 4.3;             // a mark, to the top of its ball

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const mix = (a, b, r) => a + (b - a) * r;
const turn = (from, to) => ((to - from) % 360 + 540) % 360 - 180;

// Where the sun stood, to about a degree: degrees above the horizon and round from north.
function sunAt(epoch, lat, lon) {
  const d = epoch / 86400 - 10957.5;                       // days from J2000
  const g = (357.529 + 0.98560028 * d) * RAD;
  const l = (280.459 + 0.98564736 * d + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)) * RAD;
  const tilt = 23.439 * RAD;
  const dec = Math.asin(Math.sin(tilt) * Math.sin(l));
  const ra = Math.atan2(Math.cos(tilt) * Math.sin(l), Math.cos(l));
  const hour = ((280.46062 + 360.98564737 * d + lon) % 360) * RAD - ra;
  const p = lat * RAD;
  return {up: Math.asin(Math.sin(p) * Math.sin(dec) + Math.cos(p) * Math.cos(dec) * Math.cos(hour)) / RAD,
          az: (Math.atan2(-Math.sin(hour), Math.tan(dec) * Math.cos(p) - Math.sin(p) * Math.cos(hour)) / RAD + 360) % 360};
}

function tileAt(lat, lon, z) {
  const n = 2 ** z;
  return [(lon + 180) / 360 * n, (1 - Math.asinh(Math.tan(lat * RAD)) / Math.PI) / 2 * n];
}

function loadImage(url) {
  return new Promise(resolve => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);        // a missing tile is a plain patch, not a failure
    img.src = url;
  });
}

// Every tile over a box, on one canvas, with the way from lat/lon to its pixels.
async function mosaic(template, box, z) {
  const a = tileAt(box.n, box.w, z), b = tileAt(box.s, box.e, z);
  const x0 = Math.floor(a[0]), y0 = Math.floor(a[1]), nx = Math.floor(b[0]) - x0 + 1, ny = Math.floor(b[1]) - y0 + 1;
  const canvas = document.createElement('canvas');
  canvas.width = nx * 256; canvas.height = ny * 256;
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  let got = 0;
  await Promise.all(Array.from({length: nx * ny}, async (_, n) => {
    const i = n % nx, j = Math.floor(n / nx);
    const img = await loadImage(template.replace('{z}', z).replace('{x}', x0 + i).replace('{y}', y0 + j));
    if (img) { ctx.drawImage(img, i * 256, j * 256, 256, 256); got += 1; }
  }));
  return {canvas, ctx, got, px(lat, lon) { const t = tileAt(lat, lon, z); return [(t[0] - x0) * 256, (t[1] - y0) * 256]; }};
}

// The deepest zoom at which a box is no more than `most` tiles across.
function zoomFor(spanM, lat, most, deepest) {
  let z = deepest;
  while (z > 6 && spanM / (40075016 * Math.cos(lat * RAD) / 2 ** z) > most) z -= 1;
  return z;
}

// --- The boat ---------------------------------------------------------------
// Built once and shared. The bow points to -z (north), starboard is +x.

function hullGeometry() {
  const rings = 15, across = 9, pos = [], idx = [];
  for (let i = 0; i < rings; i++) {
    const t = i / (rings - 1);                                         // stern to bow
    const half = 1.95 * Math.pow(Math.sin(Math.PI * clamp(0.30 + 0.70 * t, 0, 1)), 0.75) + 0.02;
    const deck = 1.0 + 0.45 * t * t, deep = -0.75 * Math.sin(Math.PI * clamp(0.12 + 0.88 * t, 0, 1));
    for (let j = 0; j < across; j++) {
      const a = Math.PI * j / (across - 1);
      const side = Math.cos(a), low = Math.pow(Math.sin(a), 0.6);
      pos.push(half * Math.sign(side) * Math.pow(Math.abs(side), 0.5), mix(deck, deep, low), mix(5.6, -6.4, t));
    }
  }
  for (let i = 0; i < rings - 1; i++) {
    for (let j = 0; j < across - 1; j++) {
      const a = i * across + j, b = a + across;
      idx.push(a, b, a + 1, b, b + 1, a + 1);
    }
  }
  for (let j = 1; j < across - 1; j++) idx.push(0, j, j + 1);          // the transom
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setIndex(idx); geo.computeVertexNormals();
  const deckPos = [], deckIdx = [];
  for (let i = 0; i < rings; i++) {
    const n = i * across, m = n + across - 1;
    deckPos.push(pos[n * 3], pos[n * 3 + 1], pos[n * 3 + 2], pos[m * 3], pos[m * 3 + 1], pos[m * 3 + 2]);
    if (i) { const a = i * 2 - 2; deckIdx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2); }
  }
  const deck = new THREE.BufferGeometry();
  deck.setAttribute('position', new THREE.Float32BufferAttribute(deckPos, 3));
  deck.setIndex(deckIdx); deck.computeVertexNormals();
  return {hull: geo, deck};
}

// A sail between a leading edge and a trailing one, bellied out to -x (port, which is
// leeward with the wind to starboard; the rig is mirrored for the other tack).
function sailGeometry(luff, leech, belly) {
  const n = 10, m = 8, pos = [], idx = [];
  for (let j = 0; j <= n; j++) {
    const h = j / n, a = luff(h), b = leech(h);
    for (let i = 0; i <= m; i++) {
      const w = i / m, out = belly * Math.sin(Math.PI * Math.pow(w, 0.8)) * (1 - h * 0.75);
      pos.push(mix(a[0], b[0], w) - out, mix(a[1], b[1], w), mix(a[2], b[2], w));
      if (j < n && i < m) { const k = j * (m + 1) + i; idx.push(k, k + 1, k + m + 1, k + 1, k + m + 2, k + m + 1); }
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setIndex(idx); geo.computeVertexNormals();
  return geo;
}

// --- The marks --------------------------------------------------------------
// Drawn as the club describes them on Marks & lines ("Large Barrel", "Yellow Spherical").

const PAINT = {yellow: 0xffd21a, orange: 0xff7a1a, red: 0xe0202e, green: 0x12a150, black: 0x1b1d22, white: 0xf4f6f8};
const HULL = 0x4a2430;               // the dark band at a float's waterline
const POINTS = {n: ['up', 'up'], s: ['down', 'down'], e: ['up', 'down'], w: ['down', 'up']};    // a cardinal's cones, top first
const BANDS = {n: ['black', 'yellow'], s: ['yellow', 'black'], e: ['black', 'yellow', 'black'], w: ['yellow', 'black', 'yellow']};

// What to draw for a mark's two descriptions; null where there is no buoy, only the corner of an island.
export function markLook(buoy, topMark) {
  const body = String(buoy || '').toLowerCase(), top = String(topMark || '').toLowerCase(), all = body + ' ' + top;
  if (/component of/.test(top)) return null;
  const paint = text => (text.match(/yellow|orange|red|green|black|white/) || [])[0];
  const cardinal = all.match(/\b(north|east|south|west)\w*\s+cardinal/);
  if (cardinal) return {body: 'cardinal', quarter: cardinal[1][0]};
  if (/safe.?water|fairway/.test(all) || (/strip/.test(all) && /red/.test(all) && /white/.test(all))) return {body: 'striped'};
  const colour = paint(body) || 'yellow';
  const look = {body: /\bcone|conical/.test(body) ? 'cone' : !body.trim() || /barrel/.test(body) ? 'barrel' : 'can', colour};
  if (/spher|ball/.test(top) || !all.trim()) look.top = 'ball';       // nothing said: the usual racing mark
  else if (/\bx\b|cross/.test(top)) look.top = 'x';
  if (look.top) look.topColour = paint(top) || colour;
  return look;
}

// One geometry, coloured by its vertices, standing on the water at y = 0.
export function markGeometry(look) {
  const pos = [], normal = [], colour = [], c = new THREE.Color();
  const add = (geo, hex) => {
    const g = geo.index ? geo.toNonIndexed() : geo;
    pos.push(...g.attributes.position.array); normal.push(...g.attributes.normal.array);
    c.set(hex);
    for (let i = 0; i < g.attributes.position.count; i++) colour.push(c.r, c.g, c.b);
    g.dispose(); geo.dispose();
  };
  const drum = (r0, r1, y0, y1, hex, from, sweep) =>
    add(new THREE.CylinderGeometry(r1, r0, y1 - y0, from === undefined ? 24 : 6, 1, false, from || 0, sweep || Math.PI * 2).translate(0, (y0 + y1) / 2, 0), hex);
  const turned = (line, hex) => add(new THREE.LatheGeometry(line.map(q => new THREE.Vector2(q[0], q[1])), 24), hex);
  const float = hex => {
    drum(1.13, 1.15, -0.4, 0.42, HULL);
    turned([[1.16, 0.42], [1.18, 0.5], [1.18, 0.74], [1.08, 0.84], [0, 0.86]], hex);
    drum(0.17, 0.12, 0.84, 1.1, PAINT.black);
  };
  const ball = (y, hex) => {                                          // rounder above than below, on a short post
    turned([[0.07, 0], [0.16, 0.1], [0.36, 0.42], [0.43, 0.66], [0.4, 0.82], [0.26, 0.97], [0, 1.02]].map(q => [q[0], y + q[1]]), hex);
    drum(0.05, 0.05, y + 1, y + 1.32, PAINT.black);
  };
  const cross = (y, hex) => [1, -1].forEach(s =>
    add(new THREE.BoxGeometry(0.2, 1.3, 0.2).rotateZ(s * Math.PI / 4).translate(0, y + 0.5, 0), hex));
  let head;                                                           // where a top mark stands
  if (look.body === 'cardinal') {
    const bands = BANDS[look.quarter], tall = 2.5 / bands.length;
    float(PAINT[bands[bands.length - 1]]);
    bands.forEach((name, i) => drum(0.42, 0.42, 3.4 - (i + 1) * tall, 3.4 - i * tall, PAINT[name]));
    POINTS[look.quarter].forEach((way, i) => {
      const y = 4.35 - i * 0.62;
      drum(way === 'up' ? 0.38 : 0, way === 'up' ? 0 : 0.38, y, y + 0.55, PAINT.black);
    });
    drum(0.05, 0.05, 3.4, 4.6, PAINT.black);
  } else if (look.body === 'striped') {
    for (let i = 0; i < 8; i++) drum(1.0, 0.8, -0.4, 3.0, PAINT[i % 2 ? 'white' : 'red'], i * Math.PI / 4, Math.PI / 4);
    drum(0.05, 0.05, 3.0, 3.3, PAINT.black);
    add(new THREE.SphereGeometry(0.48, 20, 14).translate(0, 3.75, 0), PAINT.red);
  } else if (look.body === 'barrel') {
    float(PAINT[look.colour]);
    turned([[0, 1.02], [0.6, 1.02], [0.66, 1.1], [0.66, 1.5], [0.7, 1.62], [0.7, 2.7], [0.66, 2.82], [0.66, 3.16], [0.6, 3.24], [0, 3.24]], PAINT[look.colour]);
    head = 3.24;
  } else if (look.body === 'cone') {
    drum(1.05, 1.05, -0.4, 0.5, PAINT[look.colour]); drum(1.05, 0.08, 0.5, 3.0, PAINT[look.colour]);
    head = 2.95;
  } else {
    drum(0.95, 0.95, -0.4, 2.6, PAINT[look.colour]);
    head = 2.6;
  }
  if (head && look.top) {
    drum(0.06, 0.06, head, head + 0.2, PAINT.black);
    (look.top === 'x' ? cross : ball)(head + 0.1, PAINT[look.topColour]);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  geo.setAttribute('normal', new THREE.Float32BufferAttribute(normal, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colour, 3));
  return geo;
}

function boatShapes() {
  return {
    ...hullGeometry(),
    mast: new THREE.CylinderGeometry(0.09, 0.13, 16.5, 6).translate(0, 9.2, 0),
    boom: new THREE.CylinderGeometry(0.08, 0.08, 5.2, 6).rotateX(Math.PI / 2).translate(0, 2.3, 2.6),
    main: sailGeometry(h => [0, 2.4 + h * 14.6, 0.1], h => [0, 2.4 + h * 14.6, 0.1 + 5.0 * Math.pow(1 - h, 0.7) + 0.5], 0.7),
    jib: sailGeometry(h => [0, 1.6 + h * 13.4, -6.2 + h * 5.6], h => [-1.0 * (1 - h), 1.8 + h * 13.2, -0.4 + 0.9 * (1 - h)], 0.65),
    kite: sailGeometry(h => [-0.4 - 1.0 * Math.sin(Math.PI * h), 2.2 + h * 14.2, -7.6 + 7.0 * h * h],
                       h => [-3.4 * Math.sqrt(1 - h * h * 0.98), 2.6 + h * 13.8, -0.6 + 0.4 * h], 3.1),
  };
}

// --- Ribbons: trails, course legs and lines, a set number of pixels wide -----
class Ribbon {
  constructor(scene, most, order) {
    this.most = most;
    this.geo = new THREE.BufferGeometry();
    this.pos = new THREE.BufferAttribute(new Float32Array(most * 6), 3).setUsage(THREE.DynamicDrawUsage);
    this.col = new THREE.BufferAttribute(new Float32Array(most * 8), 4).setUsage(THREE.DynamicDrawUsage);
    this.geo.setAttribute('position', this.pos); this.geo.setAttribute('color', this.col);
    const idx = [];
    for (let i = 0; i < most - 1; i++) { const a = i * 2; idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2); }
    this.geo.setIndex(idx);
    this.mesh = new THREE.Mesh(this.geo, new THREE.MeshBasicMaterial({
      vertexColors: true, transparent: true, depthWrite: false, side: THREE.DoubleSide, fog: true,
      polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -40 * order}));
    this.mesh.renderOrder = order; this.mesh.frustumCulled = false;
    scene.add(this.mesh);
  }
  // points: [[x, z], ...]; look(i, n) gives [half width in px, alpha].
  draw(points, colour, look, eye, perPx) {
    const n = Math.min(points.length, this.most), from = points.length - n;
    const p = this.pos.array, c = this.col.array;
    for (let i = 0; i < n; i++) {
      const at = points[from + i], a = points[from + Math.max(0, i - 1)], b = points[from + Math.min(n - 1, i + 1)];
      let dx = b[0] - a[0], dz = b[1] - a[1];
      const len = Math.hypot(dx, dz) || 1; dx /= len; dz /= len;
      const far = Math.hypot(at[0] - eye.x, at[1] - eye.z, eye.y);
      const [half, alpha] = look(i, n), w = half * far * perPx, y = 0.3 + far * 0.0006;
      p.set([at[0] - dz * w, y, at[1] + dx * w, at[0] + dz * w, y, at[1] - dx * w], i * 6);
      c.set([colour.r, colour.g, colour.b, alpha, colour.r, colour.g, colour.b, alpha], i * 8);
    }
    this.geo.setDrawRange(0, Math.max(0, (n - 1) * 6));
    this.pos.needsUpdate = true; this.col.needsUpdate = true;
  }
  dispose() { this.mesh.removeFromParent(); this.geo.dispose(); this.mesh.material.dispose(); }
}

const SEA_VERTEX = `
  varying vec3 vAt;
  void main() { vec4 w = modelMatrix * vec4(position, 1.0); vAt = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }`;
const SEA_FRAGMENT = `
  precision highp float;
  varying vec3 vAt;
  uniform float uTime, uWind, uFar, uTint;
  uniform vec2 uBlow, uFieldMid, uFieldHalf;
  uniform vec3 uSun, uSunColour, uDeep, uSky, uHaze;
  uniform sampler2D uField;
  // Whole-number arithmetic: a hash in fractions rounds differently either side of a
  // cell, which showed as cracks across the sea.
  float hash(vec2 p) {
    uvec2 q = uvec2(ivec2(p)) * uvec2(1597334673u, 3812015801u);
    uint k = (q.x ^ q.y) * 1597334673u;
    return float(k >> 8) / 16777215.0;
  }
  float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p); f = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
    return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
  }
  // One size of wave, running a little off the wind: sizes that all ran the same way
  // would line their noise up into a grid.
  float swell(vec2 p, float turn, float size, float pace) {
    vec2 way = mat2(cos(turn), sin(turn), -sin(turn), cos(turn)) * uBlow;
    return noise(vec2(dot(p, way), dot(p, vec2(-way.y, way.x)) * 0.5) / size - vec2(uTime * pace, size));
  }
  float waves(vec2 p, float near) {
    float h = (swell(p, 0.42, 97.0, 0.08) + swell(p, -0.55, 71.0, 0.1)) * 0.8
            + (swell(p, -0.2, 37.0, 0.18) + swell(p, 0.83, 27.0, 0.22)) * 0.4;
    return h + near * (swell(p, 0.3, 11.0, 0.45) * 0.2 + swell(p, -0.7, 7.3, 0.55) * 0.12 + swell(p, 0.1, 3.1, 0.9) * 0.13);
  }
  void main() {
    vec3 toEye = cameraPosition - vAt; float far = length(toEye); toEye /= far;
    float near = 1.0 - smoothstep(300.0, 2600.0, far);
    float rough = (0.35 + min(uWind, 30.0) / 16.0) * mix(0.35, 1.0, 1.0 - smoothstep(500.0, 9000.0, far));
    float e = mix(14.0, 1.2, near);
    float h = waves(vAt.xz, near);
    vec3 n = normalize(vec3((h - waves(vAt.xz + vec2(e, 0.0), near)) * rough / e * 3.0, 1.0,
                            (h - waves(vAt.xz + vec2(0.0, e), near)) * rough / e * 3.0));
    float glance = pow(1.0 - max(dot(n, toEye), 0.0), 4.0);
    vec3 c = mix(uDeep * (0.8 + 0.35 * h / 2.0), uSky, clamp(glance * 0.75, 0.0, 0.8));
    vec2 f = (vec2(vAt.x, -vAt.z) - uFieldMid) / uFieldHalf * 0.5 + 0.5;
    c = mix(c, texture2D(uField, clamp(f, 0.0, 1.0)).rgb * (0.5 + 0.35 * h), uTint);
    vec3 shine = normalize(uSun + toEye);
    c += uSunColour * (pow(max(dot(n, shine), 0.0), 180.0) * 1.1 + pow(max(dot(n, shine), 0.0), 24.0) * 0.12);
    float caps = smoothstep(2.62 - clamp((uWind - 11.0) / 22.0, 0.0, 0.55), 2.95, h) * near * step(11.0, uWind);
    c = mix(c, vec3(0.92), caps * 0.5);
    c = mix(c, uHaze, smoothstep(uFar * 0.35, uFar, far));
    gl_FragColor = vec4(c, 1.0);
    #include <colorspace_fragment>
  }`;
const SKY_FRAGMENT = `
  varying vec3 vAt;
  uniform vec3 uTop, uHaze, uSun, uSunColour;
  void main() {
    vec3 d = normalize(vAt - cameraPosition);
    vec3 c = mix(uHaze, uTop, pow(clamp(d.y * 1.7, 0.0, 1.0), 0.6));
    float s = max(dot(d, uSun), 0.0);
    c += uSunColour * (pow(s, 900.0) * 2.0 + pow(s, 14.0) * 0.16);
    gl_FragColor = vec4(c, 1.0);
    #include <colorspace_fragment>
  }`;

/* host: the element to fill. course: RaceCourseMap.geometry(). onPick(entry_id). */
export function create(host, course, options) {
  const opts = options || {};
  const phone = Math.min(window.innerWidth, window.innerHeight) < 700;
  const spots = course.route.concat(course.start ? [course.start.shore, course.start.seaward] : [],
                                    course.finish ? [course.finish.shore, course.finish.seaward] : [],
                                    opts.around || []);
  if (!spots.length) throw new Error('nothing with a position to build a scene round');
  const ends = key => { const v = spots.map(p => p[key]); return [Math.min(...v), Math.max(...v)]; };
  const [s, n] = ends('lat'), [w, e] = ends('lon');
  const lat0 = (s + n) / 2, lon0 = (w + e) / 2, mLon = M_LAT * Math.cos(lat0 * RAD);
  const xz = p => [(p.lon - lon0) * mLon, -(p.lat - lat0) * M_LAT];
  const reach = clamp(Math.max((n - s) * M_LAT, (e - w) * mLon) * 1.25, 9000, 70000);   // half the land drawn
  const box = {n: lat0 + reach / M_LAT, s: lat0 - reach / M_LAT, w: lon0 - reach / mLon, e: lon0 + reach / mLon};

  const renderer = new THREE.WebGLRenderer({antialias: true, powerPreference: 'high-performance'});
  renderer.setPixelRatio(Math.min(phone ? 1.75 : 2, window.devicePixelRatio || 1));
  renderer.domElement.className = 'scene3d-canvas';
  const labels = document.createElement('div');
  labels.className = 'scene3d-labels';
  const credit = document.createElement('div');
  credit.className = 'scene3d-credit';
  credit.innerHTML = '<a href="https://s2maps.eu" target="_blank" rel="noopener">Sentinel-2 cloudless 2016</a> by EOX'
    + ' (contains modified Copernicus Sentinel data 2016) · heights: '
    + '<a href="https://github.com/tilezen/joerd/blob/master/docs/attribution.md" target="_blank" rel="noopener">Tilezen</a>'
    + ' · coastline: <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a>';
  host.append(renderer.domElement, labels, credit);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(42, 1, 5, reach * 6);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true; controls.dampingFactor = 0.08;
  controls.minDistance = 90; controls.maxDistance = reach * 1.3;
  controls.maxPolarAngle = 86 * RAD; controls.zoomToCursor = false;
  controls.screenSpacePanning = false;

  // --- Sky, sea and light ---------------------------------------------------
  const sun = new THREE.DirectionalLight(0xffffff, 2.6), glow = new THREE.HemisphereLight(0xbfd8ff, 0x33402c, 1.5);
  scene.add(sun, sun.target, glow);
  scene.fog = new THREE.Fog(0x9fb8cc, reach * 0.7, reach * 2.3);
  const shared = {uSun: {value: new THREE.Vector3(0, 1, 0)}, uSunColour: {value: new THREE.Color()},
                  uHaze: {value: scene.fog.color}};
  const sky = new THREE.Mesh(new THREE.SphereGeometry(reach * 4, 32, 16), new THREE.ShaderMaterial({
    vertexShader: SEA_VERTEX, fragmentShader: SKY_FRAGMENT, side: THREE.BackSide, depthWrite: false,
    uniforms: {...shared, uTop: {value: new THREE.Color()}}}));
  sky.renderOrder = -2; sky.frustumCulled = false;
  const fieldTexture = new THREE.DataTexture(new Uint8Array(24 * 24 * 4), 24, 24);
  fieldTexture.magFilter = fieldTexture.minFilter = THREE.LinearFilter;
  fieldTexture.colorSpace = THREE.SRGBColorSpace;
  const sea = new THREE.Mesh(new THREE.PlaneGeometry(reach * 8, reach * 8).rotateX(-Math.PI / 2), new THREE.ShaderMaterial({
    vertexShader: SEA_VERTEX, fragmentShader: SEA_FRAGMENT,
    uniforms: {...shared, uTime: {value: 0}, uWind: {value: 10}, uFar: {value: reach * 2.3}, uTint: {value: 0},
               uBlow: {value: new THREE.Vector2(0, 1)}, uDeep: {value: new THREE.Color()},
               uSky: {value: new THREE.Color()}, uField: {value: fieldTexture},
               uFieldMid: {value: new THREE.Vector2()}, uFieldHalf: {value: new THREE.Vector2(reach, reach)}}}));
  scene.add(sky, sea);

  let litAt = null, litCloud = null;
  function light(epoch, cloud) {
    if (litAt !== null && Math.abs(epoch - litAt) < 60 && litCloud === cloud) return;
    litAt = epoch; litCloud = cloud;
    const at = sunAt(epoch, lat0, lon0);
    const day = clamp((at.up + 5) / 14, 0, 1), low = 1 - clamp(at.up / 22, 0, 1), grey = clamp((cloud || 0) / 100, 0, 1) * 0.75;
    const up = Math.max(at.up, 7) * RAD, az = at.az * RAD;       // below the horizon it stands in for the moon
    shared.uSun.value.set(Math.sin(az) * Math.cos(up), Math.sin(up), -Math.cos(az) * Math.cos(up));
    const c = (night, noon, dusk, dull) => new THREE.Color(night)
      .lerp(new THREE.Color(noon).lerp(new THREE.Color(dusk), low * 0.6).lerp(new THREE.Color(dull), grey), day);
    sky.material.uniforms.uTop.value.copy(c(0x050b1c, 0x2264b4, 0x35507f, 0x8595a6));
    scene.fog.color.copy(c(0x15233d, 0xb4d2ea, 0xf0b98c, 0xb9c3cc));
    sea.material.uniforms.uDeep.value.copy(c(0x04101f, 0x073f63, 0x0d3550, 0x16414f));
    sea.material.uniforms.uSky.value.copy(c(0x16284a, 0x8fbfe4, 0xe0b08c, 0x9fb0bc));
    shared.uSunColour.value.copy(c(0x5a6f98, 0xfff3d6, 0xffb070, 0x8d9298)).multiplyScalar(1 - grey * 0.7);
    sun.color.copy(c(0x7f96c8, 0xfff6e6, 0xffc48f, 0xd6dce2));
    sun.intensity = mix(0.7, 2.9, day) * (1 - grey * 0.55);
    glow.intensity = mix(0.75, 1.5, day) + grey * 0.5;
  }

  // --- The land -------------------------------------------------------------
  // Heights alone cannot say where the shore is: the public tiles carry the beach on
  // under the water, up to 10 m "above" it, and put the spit at the harbour mouth
  // lower than that. So the chart says what is land, tile for tile as the flat view
  // draws it, and the heights only say how high the land stands. Drawn twice: the
  // whole of the course coarsely, and the water round the start finely.
  let gone = false;
  const FINE_M = phone ? 3000 : 4000;                       // half the width of the fine piece
  const from = [course.start, course.finish].filter(Boolean).map(l => l.shore)[0] || course.route[0] || spots[0];
  const fine = {n: from.lat + FINE_M / M_LAT, s: from.lat - FINE_M / M_LAT, w: from.lon - FINE_M / mLon, e: from.lon + FINE_M / mLon};
  const tracks = opts.sailed || [];

  // White where the chart shows land, or null if the chart cannot be read. The colour
  // of its water is whatever it has most of under the boats, so any chart will do.
  function shoreOf(chart, metresPerPx, hole, looksWet) {
    if (!chart.got) return null;
    const W = chart.canvas.width, H = chart.canvas.height, img = chart.ctx.getImageData(0, 0, W, H), d = img.data;
    const count = new Map();
    let asked = 0;
    tracks.forEach(t => t.forEach(p => {
      const q = chart.px(p.lat, p.lon), x = Math.floor(q[0]), y = Math.floor(q[1]);
      if (x < 0 || y < 0 || x >= W || y >= H) return;
      const k = (y * W + x) * 4, c = d[k] << 16 | d[k + 1] << 8 | d[k + 2];
      if (d[k + 3]) { asked += 1; count.set(c, (count.get(c) || 0) + 1); }
    }));
    const [water, most] = [...count].reduce((a, b) => (b[1] > a[1] ? b : a), [0, 0]);
    if (!asked || most < asked * 0.4) return null;
    const wr = water >> 16, wg = water >> 8 & 255, wb = water & 255;
    let on = new Uint8Array(W * H);
    for (let k = 0; k < on.length; k++) {
      const m = k * 4;
      on[k] = d[m + 3] && Math.abs(d[m] - wr) + Math.abs(d[m + 1] - wg) + Math.abs(d[m + 2] - wb) > 30 ? 1 : 0;
    }
    // Thin things on the water are names and boundaries, not land: shrink, then grow back.
    const spread = (src, step, want) => {
      const out = new Uint8Array(src.length);
      for (let k = 0; k < src.length; k++) {
        let v = src[k];
        for (let r = 1; r <= 2 && v !== want; r++) if (src[k - r * step] === want || src[k + r * step] === want) v = want;
        out[k] = v;
      }
      return out;
    };
    // Then the other way about, for streams: the land is not cut open along them.
    for (const want of [0, 1, 1, 0]) on = spread(spread(on, 1, want), W, want);
    // Piece by piece: a lake up in the hills is not the sea, and what is left of a name
    // on the water is a small "island" where the picture shows none.
    const done = new Uint8Array(on.length), list = new Int32Array(on.length), km2 = metresPerPx * metresPerPx / 1e6;
    for (let k0 = 0; k0 < on.length; k0++) {
      if (done[k0]) continue;
      const kind = on[k0];
      let end = 1;
      list[0] = k0; done[k0] = 1;
      for (let i = 0; i < end; i++) {
        const k = list[i], x = k % W;
        if (x > 0 && !done[k - 1] && on[k - 1] === kind) { done[k - 1] = 1; list[end++] = k - 1; }
        if (x < W - 1 && !done[k + 1] && on[k + 1] === kind) { done[k + 1] = 1; list[end++] = k + 1; }
        if (k >= W && !done[k - W] && on[k - W] === kind) { done[k - W] = 1; list[end++] = k - W; }
        if (k < on.length - W && !done[k + W] && on[k + W] === kind) { done[k + W] = 1; list[end++] = k + W; }
      }
      if (end * km2 > (kind ? 2 : 4)) continue;
      for (let i = 0; i < end; i++) {
        const k = list[i];
        if (!kind) on[k] = 1;
        else if (looksWet(k % W + 0.5, Math.floor(k / W) + 0.5)) on[k] = 0;
      }
    }
    // Softened a little, or the water's edge is drawn in steps.
    let soft = on.map(v => v * 252);
    for (const step of [1, W, 1, W]) soft = soft.map((v, k) => ((k >= step ? soft[k - step] : v) + v + v + (k < soft.length - step ? soft[k + step] : v)) >> 2);
    for (let k = 0; k < on.length; k++) { const m = k * 4; d[m] = d[m + 1] = d[m + 2] = soft[k]; d[m + 3] = 255; }
    const canvas = document.createElement('canvas'), ctx = canvas.getContext('2d', {willReadFrequently: true});
    canvas.width = W; canvas.height = H;
    ctx.putImageData(img, 0, 0);
    // Where a boat sailed there was water, whatever the chart says.
    ctx.strokeStyle = '#000'; ctx.lineCap = ctx.lineJoin = 'round';
    ctx.lineWidth = Math.max(3, 40 / metresPerPx);
    ctx.beginPath();
    tracks.forEach(t => t.forEach((p, n) => {
      const q = chart.px(p.lat, p.lon), b = t[n - 1];
      if (b && Math.hypot((p.lat - b.lat) * M_LAT, (p.lon - b.lon) * mLon) < 400) ctx.lineTo(q[0], q[1]);
      else { ctx.moveTo(q[0], q[1]); ctx.lineTo(q[0], q[1]); }
    }));
    ctx.stroke();
    if (hole) {
      const a = chart.px(hole.n, hole.w), b = chart.px(hole.s, hole.e);
      ctx.fillRect(a[0], a[1], b[0] - a[0], b[1] - a[1]);
    }
    return {canvas, px: chart.px};
  }

  // How much of the ground round a point is land, 0 to 1, so the land can come down to the water.
  function inland(shore, blurPx) {
    const W = Math.ceil(shore.canvas.width / blurPx), H = Math.ceil(shore.canvas.height / blurPx);
    const c = document.createElement('canvas'), x = c.getContext('2d', {willReadFrequently: true});
    c.width = W; c.height = H;
    x.imageSmoothingQuality = 'high';
    x.drawImage(shore.canvas, 0, 0, W, H);
    const d = x.getImageData(0, 0, W, H).data;
    const v = (i, j) => d[(clamp(j, 0, H - 1) * W + clamp(i, 0, W - 1)) * 4] / 255;
    return (lat, lon) => {
      const q = shore.px(lat, lon), px = q[0] / blurPx - 0.5, py = q[1] / blurPx - 0.5, i = Math.floor(px), j = Math.floor(py);
      return mix(mix(v(i, j), v(i + 1, j), px - i), mix(v(i, j + 1), v(i + 1, j + 1), px - i), py - j);
    };
  }

  async function piece(b, cells, heightZoom, photoZoom, chartZoom, hole) {
    const perPx = z => 40075016 * Math.cos(lat0 * RAD) / 2 ** z / 256;
    const [heights, photo, chart] = await Promise.all([
      mosaic(HEIGHT_URL, b, heightZoom), mosaic(IMAGE_URL, b, photoZoom),
      opts.chartUrl ? mosaic(opts.chartUrl.replace('{s}', 'a').replace('{r}', ''), b, chartZoom) : {got: 0}]);
    if (gone || !heights.got) return false;
    const pw = photo.canvas.width, ph = photo.canvas.height;
    const seen = photo.got ? photo.ctx.getImageData(0, 0, pw, ph).data : null;
    const looksWet = (qx, qy) => {
      if (!seen) return false;
      let r = 0, g = 0, bl = 0;
      for (let y = -1; y <= 1; y++) {
        for (let x = -1; x <= 1; x++) {
          const k = (clamp(Math.floor(qy) + y, 0, ph - 1) * pw + clamp(Math.floor(qx) + x, 0, pw - 1)) * 4;
          r += seen[k]; g += seen[k + 1]; bl += seen[k + 2];
        }
      }
      return bl > 0 && bl >= g * 0.98 && r < bl * 0.62;
    };
    let shore = null;
    try {
      const k = 2 ** (photoZoom - chartZoom), a = chart.px ? photo.px(b.n, b.w) : 0, c = chart.px ? chart.px(b.n, b.w) : 0;
      shore = shoreOf(chart, perPx(chartZoom), hole, (x, y) => looksWet(a[0] + (x - c[0]) * k, a[1] + (y - c[1]) * k));
    } catch (err) { /* a chart that may not be read */ }
    if (b === fine && !shore) return false;                // the fine piece is only as good as its shore
    const depth = shore && inland(shore, Math.max(2, Math.round(50 / perPx(chartZoom))));
    const hw = heights.canvas.width, hh = heights.canvas.height, raw = heights.ctx.getImageData(0, 0, hw, hh).data;
    const metres = (x, y) => { const k = (clamp(y, 0, hh - 1) * hw + clamp(x, 0, hw - 1)) * 4;
      return raw[k + 3] ? raw[k] * 256 + raw[k + 1] + raw[k + 2] / 256 - 32768 : -10; };
    const pos = [], uv = [], uv1 = [], idx = [], dry = [];
    // Without the chart: low ground is sea where the picture shows water, and wherever a boat sailed.
    const sailed = new Set(), room = Math.max(1, Math.ceil(90 / ((b.n - b.s) * M_LAT / cells)));
    if (!shore) {
      tracks.forEach(t => t.forEach(p => {
        const i0 = Math.round((p.lon - b.w) / (b.e - b.w) * cells), j0 = Math.round((b.n - p.lat) / (b.n - b.s) * cells);
        for (let j = j0 - room; j <= j0 + room; j++) for (let i = Math.max(0, i0 - room); i <= Math.min(cells, i0 + room); i++) sailed.add(j * (cells + 1) + i);
      }));
    }
    for (let j = 0; j <= cells; j++) {
      const lat = mix(b.n, b.s, j / cells);
      for (let i = 0; i <= cells; i++) {
        const lon = mix(b.w, b.e, i / cells);
        const [px, py] = heights.px(lat, lon), x = Math.floor(px - 0.5), y = Math.floor(py - 0.5);
        const fx = px - 0.5 - x, fy = py - 0.5 - y;
        const h = mix(mix(metres(x, y), metres(x + 1, y), fx), mix(metres(x, y + 1), metres(x + 1, y + 1), fx), fy);
        const at = xz({lat, lon}), q = photo.px(lat, lon);
        uv.push(q[0] / pw, 1 - q[1] / ph);
        if (shore) {
          const k = shore.px(lat, lon), in_ = depth(lat, lon);
          uv1.push(k[0] / shore.canvas.width, 1 - k[1] / shore.canvas.height);
          dry.push(in_ > 0);
          pos.push(at[0], 0.8 + Math.max(h, 1.5) * UPRIGHT * clamp((in_ - 0.35) / 0.6, 0, 1), at[1]);
        } else {
          const land = h > 0.7 && !(h < LOW_M && (sailed.has(j * (cells + 1) + i) || looksWet(q[0], q[1])));
          dry.push(land);
          pos.push(at[0], land ? 1.5 + h * UPRIGHT : -6, at[1]);
        }
        if (i && j) {
          const d = j * (cells + 1) + i, c = d - 1, u = d - cells - 1, a = u - 1;
          // A coarse square can have a sliver of land no corner of it stands on.
          if (shore || dry[a] || dry[u] || dry[c] || dry[d]) idx.push(a, c, u, u, c, d);
        }
      }
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
    if (shore) geo.setAttribute('uv1', new THREE.Float32BufferAttribute(uv1, 2));
    geo.setIndex(idx); geo.computeVertexNormals();
    const material = new THREE.MeshLambertMaterial({color: photo.got ? 0xffffff : 0x5d7a4a});
    if (photo.got) {
      material.map = new THREE.CanvasTexture(photo.canvas);
      material.map.colorSpace = THREE.SRGBColorSpace;
      material.map.anisotropy = renderer.capabilities.getMaxAnisotropy();
      material.color.setScalar(1.55);           // the imagery is dark; the light here is not
    }
    if (shore) {
      // The water's edge is cut from the chart, not from the corners of the mesh.
      material.alphaMap = new THREE.CanvasTexture(shore.canvas);
      material.alphaMap.channel = 1;
      material.alphaTest = 0.5;
      material.polygonOffset = true;            // low land far away must not flicker with the sea
      material.polygonOffsetFactor = -1; material.polygonOffsetUnits = -60;
    }
    return new THREE.Mesh(geo, material);
  }

  async function land() {
    const at = (span, most, deepest) => zoomFor(span, lat0, most, deepest);
    const whole = hole => piece(box, phone ? 220 : 380, at(reach * 2, phone ? 3 : 5, 12), at(reach * 2, phone ? 5 : 9, 13),
                                at(reach * 2, phone ? 5 : 9, 13), hole);
    const show = m => { if (m && !gone) scene.add(m); return m; };
    const [inner, outer] = await Promise.all([
      piece(fine, phone ? 160 : 300, 12, at(FINE_M * 2, phone ? 4 : 6, 14), at(FINE_M * 2, 6, 14)).then(show).catch(() => false),
      whole(fine).then(show)]);
    if (outer && !inner && !gone) { scene.remove(outer); show(await whole()); }
    return !!(inner || outer);
  }

  // --- Marks, lines and legs --------------------------------------------------
  const tags = [];
  function tag(cls, html) {
    const el = document.createElement('div');
    el.className = 'scene3d-tag ' + cls; el.innerHTML = html;
    labels.appendChild(el);
    const t = {el, at: new THREE.Vector3(), on: true};
    tags.push(t);
    return t;
  }
  const esc = t => String(t || '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const PORT = new THREE.Color('#ff3b4f'), STARBOARD = new THREE.Color('#1fd673'), PLAIN = new THREE.Color('#ffffff');
  const legColour = r => (/^p/.test(r || '') ? PORT : (/^s/.test(r || '') && r !== 'start' ? STARBOARD : PLAIN));
  const painted = new THREE.MeshLambertMaterial({vertexColors: true, side: THREE.DoubleSide});
  painted.onBeforeCompile = sh => {                 // a little of its own colour, so the shaded side is not black
    sh.fragmentShader = sh.fragmentShader.replace('#include <emissivemap_fragment>',
      '#include <emissivemap_fragment>\n  totalEmissiveRadiance += diffuseColor.rgb * 0.3;');
  };
  const buoys = [], seen = new Set();
  course.route.forEach(p => {
    if (p.virtual || p.waypoint || seen.has(p.mark)) return;
    seen.add(p.mark);
    const g = new THREE.Group();
    const look = markLook(p.meta && p.meta.buoy, p.meta && p.meta.top_mark);
    if (look) g.add(new THREE.Mesh(markGeometry(look), painted));
    const at = xz(p);
    g.position.set(at[0], 0, at[1]);
    scene.add(g);
    buoys.push({g, t: tag('mark ' + (legColour(p.rounding) === PORT ? 'port' : legColour(p.rounding) === STARBOARD ? 'starboard' : ''),
                          esc(p.label || p.mark))});
  });
  const cut = (a, b, most) => { const k = most || 24; return Array.from({length: k + 1}, (_, i) => [mix(a[0], b[0], i / k), mix(a[1], b[1], i / k)]); };
  const lines = [];
  for (let i = 1; i < course.route.length; i++) {
    lines.push({pts: cut(xz(course.route[i - 1]), xz(course.route[i])), colour: legColour(course.route[i].rounding),
                look: (k, m) => [1.6, k % (m - 1) === 0 ? 0 : 0.62], ribbon: new Ribbon(scene, 25, 1)});
  }
  [[course.start, 'Start'], [course.finish, 'Finish']].forEach(([line, name]) => {
    if (!line) return;
    const a = xz(line.shore), b = xz(line.seaward);
    lines.push({pts: cut(a, b, 40), colour: PLAIN, look: k => [2.4, k % 4 < 2 ? 0.95 : 0.12], ribbon: new Ribbon(scene, 41, 2)});
    const t = tag('line', name + (name === 'Start' && !course.finish ? ' / finish' : ''));
    t.at.set((a[0] + b[0]) / 2, 0, (a[1] + b[1]) / 2);
  });

  // --- Boats ------------------------------------------------------------------
  const shapes = boatShapes(), fleet = new Map();
  function boatFor(b) {
    let it = fleet.get(b.entry_id);
    if (it) return it;
    const colour = new THREE.Color(b.colour || '#38bdf8');
    const g = new THREE.Group(), lean = new THREE.Group(), rig = new THREE.Group(), main = new THREE.Group();
    const cloth = c => new THREE.MeshLambertMaterial({color: c, emissive: c, emissiveIntensity: 0.22, side: THREE.DoubleSide});
    const spar = new THREE.MeshLambertMaterial({color: 0x252b33});
    lean.add(new THREE.Mesh(shapes.hull, new THREE.MeshLambertMaterial({color: colour, emissive: colour, emissiveIntensity: 0.3, side: THREE.DoubleSide})),
             new THREE.Mesh(shapes.deck, new THREE.MeshLambertMaterial({color: 0xe6e9ee, side: THREE.DoubleSide})),
             new THREE.Mesh(shapes.mast, spar), rig);
    main.add(new THREE.Mesh(shapes.main, cloth(0xf6f8fb)), new THREE.Mesh(shapes.boom, spar));
    const jib = new THREE.Mesh(shapes.jib, cloth(colour)), kite = new THREE.Mesh(shapes.kite, cloth(colour));
    rig.add(main, jib, kite);
    rig.position.z = -0.9; lean.children[2].position.z = -0.9;
    g.add(lean); scene.add(g);
    const t = tag('boat', `<b>${esc((b.favourite ? '★ ' : '') + (b.boat_name || b.sail_no))}</b><i></i>`);
    t.boat = true;
    t.el.style.setProperty('--boat', b.colour);
    t.el.addEventListener('click', () => { if (opts.onPick) opts.onPick(b.entry_id); });
    it = {g, lean, rig, main, jib, kite, t, colour, speed: t.el.querySelector('i'), cog: null, tack: 1, heel: 0,
          trail: new Ribbon(scene, 700, 3)};
    fleet.set(b.entry_id, it);
    return it;
  }

  // --- The weather --------------------------------------------------------------
  let weather = null, wetness = 0;
  const STREAKS = phone ? 700 : 1500, DROPS = phone ? 500 : 1100;
  function segments(count) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(count * 6), 3).setUsage(THREE.DynamicDrawUsage));
    geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(count * 8), 4).setUsage(THREE.DynamicDrawUsage));
    const m = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({vertexColors: true, transparent: true, depthWrite: false, fog: false}));
    m.frustumCulled = false; m.renderOrder = 4; m.visible = false;
    scene.add(m);
    return m;
  }
  const streaks = segments(STREAKS), rainfall = segments(DROPS);
  const puffs = Array.from({length: STREAKS}, () => ({life: 0, age: 1, x: 0, z: 0}));
  const drops = Array.from({length: DROPS}, () => [Math.random(), Math.random(), Math.random()]);
  function drawWeather(dt) {
    streaks.visible = !!weather; rainfall.visible = !!weather && wetness > 0.05;
    if (!weather) return;
    const span = camera.position.distanceTo(controls.target), p = streaks.geometry.attributes.position, c = streaks.geometry.attributes.color;
    puffs.forEach((q, i) => {
      q.age += dt;
      if (q.age >= q.life || Math.hypot(q.x - controls.target.x, q.z - controls.target.z) > span * 1.9) {
        const r = Math.sqrt(Math.random()) * span * 1.5, a = Math.random() * Math.PI * 2;
        q.x = controls.target.x + Math.cos(a) * r; q.z = controls.target.z + Math.sin(a) * r;
        q.y = span * (0.006 + Math.random() * 0.03);
        q.life = 1.4 + Math.random() * 2.2; q.age = 0;
        const [u, v] = weather.wind(lat0 - q.z / M_LAT, lon0 + q.x / mLon);
        q.u = u; q.v = v;
      }
      const move = span * 0.0075;                       // a pace to suit how much sea is in view
      q.x += q.u * move * dt; q.z -= q.v * move * dt;
      const fade = Math.sin(Math.PI * clamp(q.age / q.life, 0, 1)) * 0.75, back = move * 0.42;
      p.array.set([q.x - q.u * back, q.y, q.z + q.v * back, q.x, q.y, q.z], i * 6);
      c.array.set([1, 1, 1, 0, 1, 1, 1, fade], i * 8);
    });
    p.needsUpdate = true; c.needsUpdate = true;
    if (!rainfall.visible) return;
    const rp = rainfall.geometry.attributes.position, rc = rainfall.geometry.attributes.color, size = 90;
    const wet = clamp(0.25 + wetness * 0.35, 0, 1);
    drops.forEach((d, i) => {
      d[1] = (d[1] - dt * 1.5 + 1) % 1;
      const x = camera.position.x + (d[0] - 0.5) * size, z = camera.position.z + (d[2] - 0.5) * size;
      const y = camera.position.y + (d[1] - 0.5) * size, on = i < DROPS * wet ? 0.4 : 0;
      rp.array.set([x, y + 2.6, z, x + 0.3, y, z], i * 6);
      rc.array.set([0.75, 0.86, 1, 0, 0.75, 0.86, 1, on], i * 8);
    });
    rp.needsUpdate = true; rc.needsUpdate = true;
  }

  // --- The camera ---------------------------------------------------------------
  let flight = null, hold = null, held = null, width = 0, height = 0;
  let over = {left: 0, right: 0, bottom: 0};       // how far in from each side something lies over the view
  const clearPart = (hidden, all) => (all ? Math.max(0.35, 1 - hidden / all) : 1);
  function frameOf(points, minSpan) {
    const at = points.map(xz), xs = at.map(a => a[0]), zs = at.map(a => a[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), z0 = Math.min(...zs), z1 = Math.max(...zs);
    const across = Math.max(x1 - x0, minSpan), deep = Math.max(z1 - z0, minSpan * 0.6);
    const half = Math.tan(camera.fov * RAD / 2);
    return {mid: new THREE.Vector3((x0 + x1) / 2, 0, (z0 + z1) / 2),
            dist: clamp(Math.max(across / (2 * half * camera.aspect * clearPart(over.left + over.right + (width > 700 ? 24 : 0), width)),
                                 deep / (2 * half * clearPart(over.bottom, height)) * 0.75) * 1.3, 140, reach * 1.2)};
  }
  // From seaward, looking in over the course at the land behind it.
  function goTo(points, o) {
    if (!points || !points.length) return;
    const f = frameOf(points, (o && o.span) || 900);
    // A tall screen looks down more steeply, or most of it would be empty foreground.
    const tilt = (((o && o.tilt) || 24) + (camera.aspect < 0.9 ? 14 : 0)) * RAD;
    let way = Math.atan2(camera.position.x - controls.target.x, camera.position.z - controls.target.z);
    if (o && o.from !== undefined) way = (180 - o.from) * RAD;
    const to = f.mid.clone().add(new THREE.Vector3(Math.sin(way) * Math.cos(tilt), Math.sin(tilt), Math.cos(way) * Math.cos(tilt)).multiplyScalar(f.dist));
    if (o && o.now) { controls.target.copy(f.mid); camera.position.copy(to); flight = null; return; }
    flight = {t: 0, eye0: camera.position.clone(), aim0: controls.target.clone(), eye1: to, aim1: f.mid};
  }
  let touched = false;
  controls.addEventListener('start', () => { flight = null; touched = true; });

  // What changes between frames, and in update(), is what the viewer's hand did.
  // Turning the view leaves it on the boats; sliding or zooming it is looking
  // somewhere else.
  const aim = new THREE.Vector3();
  let arm = 0;
  function settled() { aim.copy(controls.target); arm = camera.position.distanceTo(aim); }
  function handMoved() {
    if (!touched || !arm || !opts.onMoved) return;
    const panned = controls.target.distanceTo(aim) > arm * 0.002;
    if (!panned && Math.abs(camera.position.distanceTo(controls.target) / arm - 1) < 0.004) return;
    touched = false;
    opts.onMoved(panned);
  }

  function moveCamera(dt) {
    handMoved();
    if (hold && hold.length) {
      // Whatever is being held stays in the middle: the camera is carried along
      // with it, and the viewer can still turn and zoom round it.
      const f = frameOf(hold, 500);
      if (held) {
        const shift = f.mid.clone().sub(held);
        if (flight) { flight.eye1.add(shift); flight.aim1.add(shift); }
        else {
          controls.target.add(shift); camera.position.add(shift);
          if (hold.length > 1) {
            const arm = camera.position.clone().sub(controls.target);
            // Out as they spread; in again once they are well bunched, and not before.
            const pace = arm.length() < f.dist * 0.8 ? 1 + dt * 0.7 : (arm.length() > f.dist * 1.9 ? 1 - dt * 0.35 : 1);
            if (pace !== 1) camera.position.copy(controls.target).add(arm.multiplyScalar(pace));
          }
        }
      }
      held = f.mid;
    } else held = null;
    if (flight) {
      flight.t = Math.min(1, flight.t + dt / 1.6);
      const r = flight.t * flight.t * (3 - 2 * flight.t);
      camera.position.lerpVectors(flight.eye0, flight.eye1, r); controls.target.lerpVectors(flight.aim0, flight.aim1, r);
      if (flight.t >= 1) flight = null;
    }
    controls.target.y = 0;
    settled(); controls.update(); handMoved(); settled();
    camera.near = Math.max(2, camera.position.distanceTo(controls.target) * 0.02);
    camera.updateProjectionMatrix();
  }

  // --- Every frame ----------------------------------------------------------------
  let latest = null, last = 0, raf = null;
  function measure() {
    const wide = host.clientWidth, tall = host.clientHeight, part = opts.covered ? opts.covered() : over;
    const same = Math.abs(part.left - over.left) + Math.abs(part.right - over.right) + Math.abs(part.bottom - over.bottom) < 1;
    if (!wide || !tall || (wide === width && tall === height && same)) return;
    if (wide !== width || tall !== height) renderer.setSize(wide, tall, false);
    width = wide; height = tall; over = part;
    camera.aspect = width / height;
    // The middle of the view is the middle of what is left clear: of the order down the
    // right of a wide screen, and of the tools
    // across the top of a tall one, or of a boat's card over the foot of it.
    camera.setViewOffset(width, height, (over.right - over.left) / 2, width > 700 ? over.bottom / 2 : (over.bottom > 60 ? over.bottom / 2 - 45 : -height * 0.07), width, height);
  }
  const sized = new ResizeObserver(measure);
  sized.observe(host);

  function draw(now) {
    raf = window.requestAnimationFrame(draw);
    const dt = Math.min(0.1, (now - last) / 1000 || 0); last = now;
    if (document.hidden || !host.offsetParent) return;
    measure();
    if (!width || !height) return;
    moveCamera(dt);
    const eye = camera.position, perPx = 2 * Math.tan(camera.fov * RAD / 2) / height;
    // Boats and marks are enlarged by the same amount, set by how far off the middle of
    // the view is: a mark keeps its size beside a boat, and both shrink with distance.
    // The limits keep the farthest findable and the nearest from filling the screen.
    const middle = eye.distanceTo(controls.target);
    const enlarged = far => Math.max(1.2, clamp(middle, far * 0.55, far * 2) * perPx * BOAT_PX / BOAT_M);
    if (latest) {
      light(latest.clock, latest.cloud);
      const twd = latest.twd === null ? 225 : latest.twd, tws = latest.tws === null ? 8 : latest.tws;
      const water = sea.material.uniforms;
      water.uTime.value += dt; water.uWind.value = tws;
      water.uBlow.value.set(-Math.sin(twd * RAD), Math.cos(twd * RAD));
      const shown = new Set();
      latest.boats.forEach((b, i) => {
        const it = boatFor(b), at = xz(b);
        shown.add(b.entry_id);
        const far = Math.hypot(at[0] - eye.x, eye.y, at[1] - eye.z);
        const size = enlarged(far) * (b.selected ? 1.3 : 1);
        const cog = b.cog === null || b.cog === undefined ? (it.cog || 0) : b.cog;
        it.cog = it.cog === null ? cog : it.cog + turn(it.cog, cog) * Math.min(1, dt * 4);
        const twa = turn(it.cog, twd), wide = Math.abs(twa);
        const tack = twa >= 0 ? 1 : -1;
        it.tack += (tack - it.tack) * Math.min(1, dt * 3);
        const sailing = (b.sog || 0) > 1.2;
        const heel = sailing ? clamp(tws * 1.5, 3, 24) * clamp(1.25 - wide / 130, 0.12, 1) * RAD : 0.02;
        it.heel += (heel - it.heel) * Math.min(1, dt * 2);
        it.g.position.set(at[0], 0, at[1]); it.g.scale.setScalar(size);
        it.g.rotation.y = -it.cog * RAD;
        it.lean.rotation.z = it.heel * it.tack;
        it.rig.scale.x = Math.abs(it.tack) < 0.15 ? 0.15 * tack : it.tack;       // the sails cross over in a tack
        it.main.rotation.y = -clamp((wide - 30) * 0.62, 6, 78) * RAD;
        const kite = sailing && wide > 112;
        it.kite.visible = kite; it.jib.visible = !kite;
        it.t.at.set(at[0], size * 19, at[1]); it.t.on = true;
        it.t.el.classList.toggle('selected', !!b.selected); it.t.el.classList.toggle('stale', !!b.stale);
        const kn = b.sog === null || b.sog === undefined ? '' : Number(b.sog).toFixed(1);
        if (it.speed.textContent !== kn) it.speed.textContent = kn;
        const trail = latest.trails[i];
        const line = trail ? trail.points.map(q => xz({lat: q[0], lon: q[1]})) : [];
        it.trail.draw(line, it.colour, (k, m) => [0.6 + 2.0 * k / m, (trail.dim ? 0.3 : 0.95) * Math.pow(k / m, 1.4)], eye, perPx);
        it.trail.mesh.visible = line.length > 1;
      });
      fleet.forEach((it, id) => {
        const on = shown.has(id);
        it.g.visible = on; it.t.on = on; if (!on) it.trail.mesh.visible = false;
      });
    }
    buoys.forEach(m => {
      const far = m.g.position.distanceTo(eye), size = enlarged(far);
      m.g.scale.setScalar(size); m.t.at.set(m.g.position.x, size * (MARK_M + 0.6), m.g.position.z);
    });
    lines.forEach(l => l.ribbon.draw(l.pts, l.colour, l.look, eye, perPx));
    drawWeather(dt);
    renderer.render(scene, camera);
    const v = new THREE.Vector3(), taken = [];
    tags.sort((a, b) => (b.boat ? 1 : 0) - (a.boat ? 1 : 0));      // boats have first call on the space
    tags.forEach(t => {
      v.copy(t.at).project(camera);
      const on = t.on && v.z < 1 && Math.abs(v.x) < 1.1 && Math.abs(v.y) < 1.1;
      t.el.style.display = on ? '' : 'none';
      if (!on) return;
      let x = (v.x + 1) / 2 * width;
      let y = (1 - v.y) / 2 * height;
      if (t.boat) {                                   // boats in company: names stack up, clear of each other
        const w = t.el.offsetWidth, h = t.el.offsetHeight + 2;
        if (Math.abs(v.x) < 1) x = clamp(x, w / 2 + 2, Math.max(w / 2 + 2, width - w / 2 - 2));
        for (let k = 0; k < 8; k++) {
          const hit = taken.find(q => Math.abs(q[0] - x) < (q[2] + w) / 2 && y > q[1] - h && y < q[1] + h);
          if (!hit) break;
          y = hit[1] - h;
        }
        taken.push([x, y, w]);
      } else {
        const w = t.el.offsetWidth, h = t.el.offsetHeight;
        t.el.style.visibility = taken.some(q => Math.abs(q[0] - x) < (q[2] + w) / 2 && Math.abs(q[1] - y) < h) ? 'hidden' : '';
      }
      t.el.style.transform = `translate(-50%,-100%) translate(${x.toFixed(1)}px,${y.toFixed(1)}px)`;
    });
  }

  // A tap on a boat is a tap on it, as on the flat chart: the nearest within a fingertip.
  let pressed = null;
  renderer.domElement.addEventListener('pointerdown', ev => { pressed = [ev.clientX, ev.clientY]; });
  renderer.domElement.addEventListener('pointerup', ev => {
    if (!pressed || Math.hypot(ev.clientX - pressed[0], ev.clientY - pressed[1]) > 6 || !opts.onPick) return;
    const r = renderer.domElement.getBoundingClientRect();
    let best = null, near = 34;
    fleet.forEach((it, id) => {
      if (!it.g.visible) return;
      const v = it.g.position.clone(); v.y = it.g.scale.x * 6; v.project(camera);
      const d = Math.hypot((v.x + 1) / 2 * r.width - (ev.clientX - r.left), (1 - v.y) / 2 * r.height - (ev.clientY - r.top));
      if (v.z < 1 && d < near) { near = d; best = id; }
    });
    if (best !== null) opts.onPick(best);
  });

  measure();
  goTo(spots, {now: true, from: 170, tilt: 26});
  raf = window.requestAnimationFrame(draw);

  return {
    ready: land(),
    goTo,
    // state: {boats, trails, clock, twd, tws, cloud}; the first two as RaceCourseMap takes them.
    update(state) { latest = state; },
    hold(points) { hold = points; },
    setWeather(field, wet) {
      weather = field; wetness = wet || 0;
      sea.material.uniforms.uTint.value = field ? 0.34 : 0;
      if (!field) return;
      const k = fieldTexture.image.data;
      for (let j = 0; j < 24; j++) {
        for (let i = 0; i < 24; i++) {
          const [u, v] = field.wind(mix(box.s, box.n, j / 23), mix(box.w, box.e, i / 23));
          k.set([...window.ChartWeather.colourFor(Math.hypot(u, v)), 255], (j * 24 + i) * 4);
        }
      }
      fieldTexture.needsUpdate = true;
    },
    dispose() {
      gone = true;
      window.cancelAnimationFrame(raf); sized.disconnect(); controls.dispose();
      scene.traverse(o => {
        if (o.geometry) o.geometry.dispose();
        if (o.material) { if (o.material.map) o.material.map.dispose(); o.material.dispose(); }
      });
      fieldTexture.dispose(); renderer.dispose(); renderer.forceContextLoss();
      renderer.domElement.remove(); labels.remove(); credit.remove();
    },
  };
}
