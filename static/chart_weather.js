/* Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE. */
/*
 * The weather over the race: one model's wind, rain and cloud on a small grid,
 * hour by hour (core/raceweather.py), read at whatever moment the replay shows.
 *
 * Two parts. ChartWeather.field() is the reading of it -- the wind at a place and
 * a time -- and both views use it: the flat chart here, and the 3D view in
 * race_scene3d.js. ChartWeather.layer() draws it on the flat chart: colour for
 * the wind's strength, moving streaks for its direction, falling ones for rain.
 *
 * Between two hours and between two grid points it is a straight-line blend. The
 * streaks move at a speed that reads well on a screen, not at the wind's own.
 */
(function () {
  'use strict';

  const RAD = Math.PI / 180;
  // Wind strength as colour, in knots: calm is deep blue, a gale is red.
  const SCALE = [[0, 30, 58, 110], [6, 33, 113, 160], [11, 28, 160, 158], [16, 92, 190, 110],
                 [21, 240, 200, 80], [27, 240, 125, 50], [35, 214, 40, 70]];

  function colourFor(knots) {
    for (let i = 1; i < SCALE.length; i++) {
      if (knots <= SCALE[i][0]) {
        const a = SCALE[i - 1], b = SCALE[i];
        const r = Math.max(0, (knots - a[0]) / (b[0] - a[0]));
        return [1, 2, 3].map(k => Math.round(a[k] + (b[k] - a[k]) * r));
      }
    }
    return SCALE[SCALE.length - 1].slice(1);
  }

  function field(data) {
    const lats = data.lats, lons = data.lons, times = data.times;
    const nLat = lats.length, nLon = lons.length;
    // Direction cannot be averaged as a number (350 and 10 make 0, not 180), so
    // the wind is kept as where it is blowing to: u east, v north, in knots.
    const u = data.tws.map((hour, k) => hour.map((s, n) => -s * Math.sin(data.twd[k][n] * RAD)));
    const v = data.tws.map((hour, k) => hour.map((s, n) => -s * Math.cos(data.twd[k][n] * RAD)));
    let k0 = 0, k1 = 0, part = 0;

    function setTime(t) {
      k1 = times.findIndex(x => x >= t);
      if (k1 < 0) k1 = times.length - 1;
      k0 = Math.max(0, times[k1] > t ? k1 - 1 : k1);
      part = k1 > k0 ? Math.min(1, Math.max(0, (t - times[k0]) / (times[k1] - times[k0]))) : 0;
    }

    function read(series, lat, lon) {
      if (!series) return null;
      const y = Math.min(nLat - 1.0001, Math.max(0, (lat - lats[0]) / (lats[nLat - 1] - lats[0]) * (nLat - 1)));
      const x = Math.min(nLon - 1.0001, Math.max(0, (lon - lons[0]) / (lons[nLon - 1] - lons[0]) * (nLon - 1)));
      const j = Math.floor(y), i = Math.floor(x), fy = y - j, fx = x - i;
      const at = k => {
        const h = series[k], n = j * nLon + i;
        return (h[n] * (1 - fx) + h[n + 1] * fx) * (1 - fy) + (h[n + nLon] * (1 - fx) + h[n + nLon + 1] * fx) * fy;
      };
      return at(k0) * (1 - part) + at(k1) * part;
    }

    function has(name) { return data[name][k0].every(x => x !== null) && data[name][k1].every(x => x !== null); }

    return {
      name: data.name, grid: data.grid, setTime,
      wind(lat, lon) { return [read(u, lat, lon), read(v, lat, lon)]; },
      // Everything at one place, for the read-out. Null where the model does not say.
      at(lat, lon) {
        const a = read(u, lat, lon), b = read(v, lat, lon);
        const get = name => (has(name) ? read(data[name], lat, lon) : null);
        return {twd: (Math.atan2(-a, -b) / RAD + 360) % 360, tws: Math.hypot(a, b), gust: get('gust'),
                rain: get('rain'), cloud: get('cloud'), pressure: get('pressure'), temp: get('temp')};
      },
    };
  }

  // Drawn in a Leaflet pane of its own, above the map and under the course and boats.
  function layer(map) {
    const L = window.L;
    const pane = map.getPane('weather') || map.createPane('weather');
    pane.style.zIndex = 350;
    pane.style.pointerEvents = 'none';
    const tint = L.DomUtil.create('canvas', 'chart-weather-canvas leaflet-zoom-hide', pane);
    const flow = L.DomUtil.create('canvas', 'chart-weather-canvas leaflet-zoom-hide', pane);
    const small = document.createElement('canvas');
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let now = null, size = null, box = null, specks = [], drops = [], frame = null, last = 0, rain = 0;
    let tintedAt = 0, stale = true;

    function place() {
      size = map.getSize();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      [tint, flow].forEach(c => {
        L.DomUtil.setPosition(c, map.containerPointToLayerPoint([0, 0]));
        const w = Math.round(size.x * dpr), h = Math.round(size.y * dpr);
        if (c.width !== w || c.height !== h) {
          c.width = w; c.height = h;
          c.style.width = size.x + 'px'; c.style.height = size.y + 'px';
        }
        const ctx = c.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, size.x, size.y);
      });
      const b = map.getBounds();
      box = {n: b.getNorth(), s: b.getSouth(), w: b.getWest(), e: b.getEast()};
      const want = Math.min(620, Math.round(size.x * size.y / 1500));
      specks = Array.from({length: want}, () => fresh({}, true));
      stale = true;
    }
    function fresh(p, anyAge) {
      p.x = Math.random() * size.x; p.y = Math.random() * size.y;
      p.life = 1.2 + Math.random() * 2.2; p.age = anyAge ? Math.random() * p.life : 0;
      return p;
    }
    const latAt = y => box.n + (box.s - box.n) * y / size.y;
    const lonAt = x => box.w + (box.e - box.w) * x / size.x;

    function drawTint() {
      const w = 40, h = Math.max(8, Math.round(40 * size.y / Math.max(1, size.x)));
      small.width = w; small.height = h;
      const sctx = small.getContext('2d'), img = sctx.createImageData(w, h);
      rain = 0;
      for (let j = 0; j < h; j++) {
        for (let i = 0; i < w; i++) {
          const lat = latAt((j + 0.5) / h * size.y), lon = lonAt((i + 0.5) / w * size.x);
          const uv = now.wind(lat, lon), c = colourFor(Math.hypot(uv[0], uv[1])), n = (j * w + i) * 4;
          img.data[n] = c[0]; img.data[n + 1] = c[1]; img.data[n + 2] = c[2]; img.data[n + 3] = 88;
        }
      }
      sctx.putImageData(img, 0, 0);
      const ctx = tint.getContext('2d');
      ctx.clearRect(0, 0, size.x, size.y);
      ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(small, 0, 0, size.x, size.y);
      rain = now.at(latAt(size.y / 2), lonAt(size.x / 2)).rain || 0;
      const n = rain > 0.05 ? Math.min(260, Math.round(50 + rain * 90)) : 0;
      drops = Array.from({length: n}, () => ({x: Math.random() * size.x, y: Math.random() * size.y}));
    }

    // For anybody who has asked their device for less movement: arrows that stand still.
    function drawArrows() {
      const ctx = flow.getContext('2d');
      ctx.clearRect(0, 0, size.x, size.y);
      ctx.strokeStyle = 'rgba(255,255,255,0.75)'; ctx.lineWidth = 1.5;
      for (let y = 30; y < size.y; y += 56) {
        for (let x = 30; x < size.x; x += 56) {
          const uv = now.wind(latAt(y), lonAt(x)), s = Math.hypot(uv[0], uv[1]) || 1;
          const dx = uv[0] / s * 11, dy = -uv[1] / s * 11;
          ctx.beginPath();
          ctx.moveTo(x - dx, y - dy); ctx.lineTo(x + dx, y + dy);
          ctx.lineTo(x + dx * 0.3 - dy * 0.45, y + dy * 0.3 + dx * 0.45);
          ctx.stroke();
        }
      }
    }

    function step(ts) {
      frame = window.requestAnimationFrame(step);
      const dt = Math.min(0.05, (ts - last) / 1000); last = ts;
      if (!now || !size || !size.x || !size.y || document.hidden) return;
      if (stale && ts - tintedAt > 250) {
        tintedAt = ts; stale = false; drawTint();
        if (still) drawArrows();
      }
      if (still) return;
      const ctx = flow.getContext('2d');
      ctx.globalCompositeOperation = 'destination-in';
      ctx.fillStyle = `rgba(0,0,0,${Math.pow(0.05, dt).toFixed(3)})`;
      ctx.fillRect(0, 0, size.x, size.y);
      ctx.globalCompositeOperation = 'source-over';
      ctx.lineCap = 'round'; ctx.lineWidth = 1.2; ctx.strokeStyle = 'rgba(255,255,255,0.6)';
      ctx.beginPath();
      specks.forEach(p => {
        p.age += dt;
        if (p.age > p.life || p.x < 0 || p.y < 0 || p.x > size.x || p.y > size.y) { fresh(p); return; }
        const uv = now.wind(latAt(p.y), lonAt(p.x));
        ctx.moveTo(p.x, p.y);
        p.x += uv[0] * 4.2 * dt; p.y -= uv[1] * 4.2 * dt;
        ctx.lineTo(p.x, p.y);
      });
      ctx.stroke();
      if (drops.length) {
        ctx.strokeStyle = 'rgba(150,205,255,0.55)'; ctx.lineWidth = 1;
        ctx.beginPath();
        drops.forEach(d => {
          ctx.moveTo(d.x, d.y); d.x -= 1.4; d.y += 9; ctx.lineTo(d.x, d.y);
          if (d.y > size.y) { d.y = -10; d.x = Math.random() * (size.x + 40); }
        });
        ctx.stroke();
      }
    }

    const events = 'move zoomend resize viewreset';
    return {
      show(f) {
        const starting = !now;
        now = f;
        if (starting) {
          map.on(events, place); place(); last = window.performance.now();
          frame = window.requestAnimationFrame(step);
        }
        stale = true;
      },
      changed() { stale = true; },
      hide() {
        if (!now) return;
        now = null; map.off(events, place); window.cancelAnimationFrame(frame);
        [tint, flow].forEach(c => c.getContext('2d').clearRect(0, 0, c.width, c.height));
      },
    };
  }

  window.ChartWeather = {field, layer, colourFor, SCALE};
})();
