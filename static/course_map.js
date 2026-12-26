/* Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE. */
/*
 * Course chart renderer used by race, recommendation, manual-builder and
 * public competitor pages. It renders the same data payload either with
 * Leaflet map tiles or, if Leaflet is unavailable, a simple SVG fallback.
 */
(function () {
  'use strict';

  // The start mark comes with the page, as data-start-finish-mark: the race's own
  // start line, else the club's usual one. A page that names none has no start
  // point -- there is no Pwllheli mark to fall back on.
  const MARK_START = '';
  // How near a tap must land to a boat to count as a tap on it. A hull is drawn
  // 22px across and a fingertip covers about twice that.
  const BOAT_TAP_PX = 28;
  const BASE_TILE_URL = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
  const SEAMARK_TILE_URL = 'https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png';

  function parseJson(value, fallback) {
    try { return JSON.parse(value || ''); } catch (e) { return fallback; }
  }

  function parseNumber(value) {
    if (value === null || typeof value === 'undefined' || value === '') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }

  function norm360(v) { return ((v % 360) + 360) % 360; }

  function normaliseMark(item) {
    if (!item) return null;
    if (typeof item === 'string') return {mark: item.toUpperCase(), rounding: 'port'};
    return {
      mark: String(item.mark || '').trim().toUpperCase(),
      rounding: String(item.rounding || 'port').trim().toLowerCase()
    };
  }

  function validLatLon(markData) {
    return markData && typeof markData.lat === 'number' && typeof markData.lon === 'number' && isFinite(markData.lat) && isFinite(markData.lon);
  }

  function markDisplayCode(allMarks, code) {
    const key = String(code || '').trim().toUpperCase();
    const md = allMarks && allMarks[key];
    return md && md.display ? String(md.display) : key;
  }

  function compoundComponents(allMarks, mark, rounding) {
    const code = String(mark || '').trim().toUpperCase();
    const md = allMarks && allMarks[code];
    const roundingKey = String(rounding || '').toLowerCase().startsWith('s') ? 'starboard' : 'port';
    if (md && md.rounding_order && Array.isArray(md.rounding_order[roundingKey])) {
      return md.rounding_order[roundingKey].map(m => String(m || '').trim().toUpperCase()).filter(m => allMarks && allMarks[m]);
    }
    if (md && Array.isArray(md.components)) {
      const components = md.components.map(m => String(m || '').trim().toUpperCase()).filter(m => allMarks && allMarks[m]);
      return roundingKey === 'starboard' ? components.slice().reverse() : components;
    }
    return [code];
  }

  function startMarkOf(container) {
    return String((container && container.dataset.startFinishMark) || MARK_START).trim().toUpperCase();
  }

  // Build the plotted route. Every course starts at the start line's mark (ODM
  // O at Pwllheli), matching the app's simplified start/finish reference for
  // course geometry. Compound marks such as Y/A are expanded into their
  // physical corner points so the chart matches the leg analysis while
  // course-board text remains compact.
  // Where the route starts and finishes: the centres of the race's start and
  // finish lines (data-route-ends), the same ends the server measures the legs
  // and walks the roundings between. Null where the page does not say.
  function routeEnds(container) {
    const ends = parseJson(container && container.dataset.routeEnds, {}) || {};
    const at = p => (Array.isArray(p) && validLatLon({lat: p[0], lon: p[1]})) ? {lat: p[0], lon: p[1]} : null;
    return {start: at(ends.start), finish: at(ends.finish),
            finishMarks: (ends.finish_marks || []).map(m => String(m).toUpperCase())};
  }

  function routePoints(allMarks, courseMarks, startMark, container) {
    const route = [];
    const ends = routeEnds(container);
    // A line centre is a place, not a mark: it is drawn as the end of the route
    // and gets no marker of its own (see `virtual` where markers are drawn).
    if (ends.start) {
      route.push({mark: 'START', label: 'Start', rounding: 'start', lat: ends.start.lat, lon: ends.start.lon,
                  virtual: true, meta: {name: 'Centre of the start line'}});
    } else {
      const startCode = startMark || MARK_START;
      const start = allMarks[startCode];
      if (validLatLon(start)) route.push({mark: startCode, label: markDisplayCode(allMarks, startCode), rounding: 'start', lat: start.lat, lon: start.lon, meta: start});
    }
    (courseMarks || []).map(normaliseMark).filter(Boolean).forEach((m) => {
      // A waypoint bends the leg and is not rounded. Taken from the mark record
      // rather than from the saved rounding, so a course stored before the mark
      // was made a waypoint still draws correctly — and so this cannot disagree
      // with the server, which decides the same way.
      const md0 = allMarks[m.mark];
      if (md0 && md0.waypoint) {
        if (validLatLon(md0)) {
          route.push({
            mark: m.mark,
            label: markDisplayCode(allMarks, m.mark),
            parentMark: m.mark,
            parentLabel: markDisplayCode(allMarks, m.mark),
            rounding: 'via',
            waypoint: true,
            lat: md0.lat,
            lon: md0.lon,
            meta: md0
          });
        }
        return;
      }
      compoundComponents(allMarks, m.mark, m.rounding).forEach((component) => {
        const md = allMarks[component];
        if (validLatLon(md)) {
          route.push({
            mark: component,
            label: markDisplayCode(allMarks, component),
            parentMark: m.mark,
            parentLabel: markDisplayCode(allMarks, m.mark),
            rounding: m.rounding,
            lat: md.lat,
            lon: md.lon,
            meta: md
          });
        }
      });
    });
    if (ends.finish) {
      // A last mark that is one of the finish line's buoys is the line itself:
      // boats finish by crossing it there, so the route ends at the line's centre.
      const last = route.length > 1 ? route[route.length - 1].parentMark : '';
      if (last && ends.finishMarks.includes(String(last).toUpperCase())) {
        while (route.length > 1 && route[route.length - 1].parentMark === last) route.pop();
      }
      // A shortened course draws its own dashed leg in to the finish.
      if (!(container && container.dataset.shortened === '1')) {
        route.push({mark: 'FINISH', label: 'Finish', rounding: 'finish', lat: ends.finish.lat, lon: ends.finish.lon,
                    virtual: true, meta: {name: 'Centre of the finish line'}});
      }
    }
    return route;
  }

  // The faint background layer of every other mark, so the race officer can see
  // what else is out there. Waypoints are left out of it: there is no buoy at a
  // turning point, and drawing one among the real marks would say there is.
  function allKnownPoints(allMarks) {
    return Object.keys(allMarks || {})
      .filter(k => validLatLon(allMarks[k]) && !(allMarks[k] || {}).waypoint)
      .map(k => ({mark: k, label: markDisplayCode(allMarks, k), lat: allMarks[k].lat, lon: allMarks[k].lon, meta: allMarks[k]}));
  }

  // The **start** line: its shore point to its mark, both from start_finish.json
  // (the CHPSC Bridge window and the ODM at Pwllheli). Always this one. Races
  // start here whatever line they finish on, so this must not be relabelled
  // when a race finishes elsewhere. The shore point still arrives as
  // data-bridge-lat/lon, the names it had when it could only be Pwllheli's.
  function startFinishPoints(container, allMarks) {
    const d = container.dataset;
    const shoreLat = parseNumber(d.bridgeLat);
    const shoreLon = parseNumber(d.bridgeLon);
    const markName = startMarkOf(container);
    const odm = allMarks && allMarks[markName];
    if (shoreLat === null || shoreLon === null || !validLatLon(odm)) return null;
    const label = d.startShoreLabel || 'Shore end';
    return {
      shore: {mark: d.startShoreShortLabel || label, lat: shoreLat, lon: shoreLon, meta: {name: label}},
      seaward: {mark: markName, lat: odm.lat, lon: odm.lon, meta: odm}
    };
  }

  // A **separate finish line**, when the race is not finishing on the start line.
  // Both ends come from the server outright: an ISORA passage race finishes on
  // the transit between the Fairway Buoy and the bridge at Plas Heli, and the
  // shore end of that is a building rather than anything on the course. Null when
  // the race finishes where it started, which is the usual case.
  function finishLinePoints(container) {
    const d = container.dataset;
    const seawardLat = parseNumber(d.lineSeawardLat);
    const seawardLon = parseNumber(d.lineSeawardLon);
    const shoreLat = parseNumber(d.lineShoreLat);
    const shoreLon = parseNumber(d.lineShoreLon);
    if (seawardLat === null || seawardLon === null || shoreLat === null || shoreLon === null) {
      return null;
    }
    return {
      shore: {mark: d.lineShoreLabel || 'Finish', lat: shoreLat, lon: shoreLon,
              meta: {name: d.lineShoreLabel || 'Shore end'}},
      seaward: {mark: d.lineSeawardLabel || 'Finish', lat: seawardLat, lon: seawardLon,
                meta: {name: d.lineSeawardLabel || 'Seaward end'}}
    };
  }

  function segmentClass(rounding) {
    const r = String(rounding || '').toLowerCase();
    if (r.startsWith('s')) return 'starboard';
    if (r.startsWith('p')) return 'port';
    return 'finish';
  }

  function segmentColour(rounding) {
    // A leg *into* a waypoint is neither a port nor a starboard rounding, so it is
    // drawn neutrally: colouring it red or green would say something about a
    // rounding that is not being asked for.
    if (String(rounding || '').toLowerCase() === 'via') return '#6b7280';
    const cls = segmentClass(rounding);
    if (cls === 'starboard') return '#15803d';
    if (cls === 'port') return '#dc2626';
    return '#111827';
  }

  // The same meanings, bright enough for a dark chart.
  function boldColour(rounding) {
    if (String(rounding || '').toLowerCase() === 'via') return '#94a3b8';
    return {port: '#ff4d5e', starboard: '#2ed47a', finish: '#ffffff'}[segmentClass(rounding)];
  }

  // Arrows and boats are drawn as inline SVG rather than CSS shapes inside a
  // flex box. Leaflet sets `display: block` on .leaflet-marker-icon at the same
  // specificity as our own class and later in the cascade, so the flex centring
  // these used to rely on silently never applied: the leg arrows sat 6.5px right
  // and 8px below their anchor — up to 10px off the line they belong to — and
  // the boat label landed beside the hull instead of under it. An SVG centred on
  // its own viewBox cannot drift, whatever the host stylesheet does.

  // A chevron, not a filled wedge: it reads as direction without weighing down
  // the leg it sits on. Points north at 0, so the rotation is the bearing.
  function legArrowSvg(bearing, colour) {
    return `<svg width="20" height="20" viewBox="-10 -10 20 20" aria-hidden="true">` +
           `<g transform="rotate(${bearing.toFixed(1)})">` +
           `<path d="M -4 3.2 L 0 -3.2 L 4 3.2" fill="none" stroke="${colour}"` +
           ` stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>` +
           `</g></svg>`;
    }

  // A hull in plan view — fine bow, maximum beam just aft of amidships, transom
  // across the stern — so a glance gives heading as well as position. With no
  // COG there is no heading to show, and a disc is honest about that.
  // The flat transom is what makes this read as a boat rather than a leaf at
  // 20-odd pixels, so the stern is a straight edge and the bow a fine point.
  const BOAT_HULL = 'M 0 -9.8 C 3.4 -6 5 -2.2 5 1.6 L 4.7 7.2 '
                  + 'L -4.7 7.2 L -5 1.6 C -5 -2.2 -3.4 -6 0 -9.8 Z';

  function boatSvg(cog, fill) {
    const body = (cog === null)
      ? `<circle cx="0" cy="0" r="4.4" fill="${fill}" fill-opacity="0.85"` +
        ` stroke="#1e293b" stroke-width="0.9"/>`
      : `<g transform="rotate(${cog.toFixed(1)})"><path d="${BOAT_HULL}" fill="${fill}"` +
        ` fill-opacity="0.9" stroke="#1e293b" stroke-width="0.9" stroke-linejoin="round"/></g>`;
    return `<svg width="22" height="22" viewBox="-11 -11 22 22" class="course-map-boat-hull"` +
           ` aria-hidden="true">${body}</svg>`;
  }

  // The public race chart draws its boats larger, with a sail set for the wind,
  // so a glance says which tack a boat is on as well as which way it points. The
  // sail lies to leeward: `twd` is the direction the wind is coming from.
  function sailedBoatSvg(cog, fill, twd) {
    if (cog === null) return boatSvg(cog, fill);
    let sail = '';
    if (twd !== null && twd !== undefined) {
      const twa = ((twd - cog) % 360 + 540) % 360 - 180;
      const out = (Math.abs(twa) < 30 ? 4 : Math.min(80, (Math.abs(twa) - 30) * 0.62 + 6)) * Math.PI / 180;
      const lee = twa >= 0 ? -1 : 1, x = lee * Math.sin(out), y = Math.cos(out);
      const at = (along, belly) => `${(x * along + lee * y * belly).toFixed(1)} ${(-2.5 + y * along - lee * x * belly).toFixed(1)}`;
      sail = `<path d="M 0 -2.5 Q ${at(4.6, 3)} ${at(10, 0)}" fill="none" stroke="#fff" stroke-width="1.7" stroke-linecap="round"/>`;
    }
    return `<svg width="34" height="34" viewBox="-12 -12 24 24" class="course-map-boat-hull" aria-hidden="true">` +
           `<g transform="rotate(${cog.toFixed(1)})"><path d="${BOAT_HULL}" fill="${fill}" stroke="#fff"` +
           ` stroke-width="1.1" stroke-linejoin="round"/>${sail}</g></svg>`;
  }

  // Where each bold label goes, so that boats in company can still be read: below
  // its boat, else above, right or left, whichever is clear of the labels already
  // placed. A boat keeps the side it had while that is clear, or labels would hop
  // about on every frame. With nowhere clear it goes unnamed; the hull and the
  // order beside the chart are the same colour.
  function placeLabels(state, boats) {
    const taken = [], sides = {}, last = state.labelSides || {}, wide = state.map.getSize().x;
    boats.slice().sort((a, b) => (b.selected ? 1 : 0) - (a.selected ? 1 : 0)).forEach(b => {
      if (b.lat === null || b.lat === undefined || b.lon === null || b.lon === undefined) return;
      const p = state.map.latLngToContainerPoint([b.lat, b.lon]);
      const w = String(b.boat_name || b.sail_no || '').length * 7.4 + (b.favourite ? 14 : 0) + 42, h = 19;
      const at = {below: [p.x - w / 2, p.y + 18], above: [p.x - w / 2, p.y - 37], right: [p.x + 20, p.y - 9], left: [p.x - 20 - w, p.y - 9]};
      const clear = side => !taken.some(t => at[side][0] < t[0] + t[2] && at[side][0] + w > t[0] && at[side][1] < t[1] + h && at[side][1] + h > t[1]);
      const whole = side => at[side][0] >= 0 && at[side][0] + w <= wide;      // not cut off by the edge of the chart
      const order = [last[b.entry_id], 'below', 'above', 'right', 'left'].filter(s => s && s !== 'none' && clear(s));
      const side = order.find(whole) || order[0];
      sides[b.entry_id] = side || (b.selected ? 'below' : 'none');
      if (side) taken.push([at[side][0], at[side][1], w]);
    });
    state.labelSides = sides;
    return sides;
  }

  // Night, chart or satellite, for a page that offers the choice. "Night" is the
  // club's own chart tiles turned dark by the stylesheet, so it needs no second
  // map service and follows whatever tiles are set in Settings.
  const SATELLITE_TILE_URL = 'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg';
  function setBase(root, base) {
    const container = (root || document).querySelector('.course-map');
    if (!container) return;
    container.dataset.base = base;
    const state = container._courseMap;
    if (!state || !state.baseLayer || state.baseShown === base) return;
    const satellite = base === 'satellite';
    if (satellite !== (state.baseShown === 'satellite')) {
      state.baseLayer.setUrl(satellite ? SATELLITE_TILE_URL : (container.dataset.baseTileUrl || BASE_TILE_URL).trim());
      state.baseLayer.options.maxNativeZoom = satellite ? 14 : undefined;
      state.baseLayer.redraw();
      state.map.attributionControl[satellite ? 'addAttribution' : 'removeAttribution'](SATELLITE_CREDIT);
    }
    state.baseShown = base;
  }
  const SATELLITE_CREDIT = '<a href="https://s2maps.eu">Sentinel-2 cloudless 2016</a> by EOX (contains modified Copernicus Sentinel data 2016)';

  function popupHtml(p, routeIndex) {
    const name = p.meta && p.meta.name ? p.meta.name : '';
    const label = p.label || p.mark;
    const parent = p.parentMark && p.parentMark !== p.mark ? `<br>Part of compound mark ${escapeHtml(p.parentLabel || p.parentMark)}` : '';
    const rounding = p.rounding && p.rounding !== 'start' ? `<br>Round to ${p.rounding}` : '';
    const seq = typeof routeIndex === 'number' ? `<br>Course point ${routeIndex + 1}` : '';
    return `<strong>${escapeHtml(label)}</strong>${name ? ' — ' + escapeHtml(name) : ''}${parent}${rounding}${seq}`;
  }

  function escapeHtml(text) {
    return String(text || '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  }

  function bearingDegrees(a, b) {
    const toRad = x => x * Math.PI / 180;
    const toDeg = x => x * 180 / Math.PI;
    const lat1 = toRad(a.lat), lat2 = toRad(b.lat);
    const dLon = toRad(b.lon - a.lon);
    const y = Math.sin(dLon) * Math.cos(lat2);
    const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLon);
    return (toDeg(Math.atan2(y, x)) + 360) % 360;
  }

  function pointAlong(a, b, ratio) {
    return {lat: a.lat + (b.lat - a.lat) * ratio, lon: a.lon + (b.lon - a.lon) * ratio};
  }

  // Overlay the latest hut wind direction. The arrow points downwind while
  // the label states the direction the wind is coming from.
  function addWindOverlay(container) {
    // A chart carrying the wind gauge shows the wind there instead; two wind
    // readings on one chart, one of them live and one following the replay
    // clock, would disagree the moment a viewer wound back.
    if (container.closest('.course-map-wrap')
        && container.closest('.course-map-wrap').querySelector('.chart-wind-gauge')) return;
    const twd = parseNumber(container.dataset.windDirection);
    let overlay = container.querySelector('.course-map-wind-overlay');
    if (twd === null) {
      if (overlay) overlay.remove();
      return;
    }
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.className = 'course-map-wind-overlay';
      container.appendChild(overlay);
    }
    const downwind = norm360(twd + 180);
    overlay.innerHTML = `<div class="course-map-wind-label">Wind from ${norm360(twd).toFixed(0)}°T</div><div class="course-map-wind-arrow" style="transform: rotate(${downwind}deg)">↑</div>`;
  }

  // Main Leaflet renderer. It reuses an existing map instance when possible
  // so live wind/course refreshes do not recreate all map state.
  function makeLeafletMap(container, allMarks, courseMarks) {
    const L = window.L;
    const baseTileUrl = (container.dataset.baseTileUrl || BASE_TILE_URL).trim();
    const overlayTileUrl = (container.dataset.overlayTileUrl || SEAMARK_TILE_URL).trim();
    const tileHash = `${baseTileUrl}|${overlayTileUrl}`;
    if (!container._courseMap || container._courseMap.tileHash !== tileHash) {
      if (container._courseMap && container._courseMap.map) {
        container._courseMap.map.remove();
      }
      const map = L.map(container, {scrollWheelZoom: false, preferCanvas: true});
      let baseLayer = null;
      if (baseTileUrl) {
        baseLayer = L.tileLayer(baseTileUrl, {
          maxZoom: 18,
          className: 'course-map-base',
          attribution: '&copy; map contributors'
        }).addTo(map);
      }
      if (overlayTileUrl) {
        L.tileLayer(overlayTileUrl, {
          maxZoom: 18,
          opacity: 0.95,
          attribution: '&copy; seamark/chart contributors'
        }).addTo(map);
      }
      // `sized` says whether the view below was worked out for a chart that
      // had a size. One built inside a tab that is not open has none: see settle().
      container._courseMap = {map, baseLayer, layers: [], tileHash, sized: hasSize(container)};
      setBase(container.parentElement, container.dataset.base || 'chart');
      watchSize(container);
      setTimeout(() => settle(container), 0);
    }
    const state = container._courseMap;
    state.layers.forEach(layer => state.map.removeLayer(layer));
    state.layers = [];

    const route = routePoints(allMarks, courseMarks, startMarkOf(container), container);
    const known = allKnownPoints(allMarks);
    const startFinish = startFinishPoints(container, allMarks);
    const separateFinish = finishLinePoints(container);
    const bold = container.dataset.look === 'bold';
    // The same course for a page that draws it another way (static/race_scene3d.js).
    state.geometry = {route, start: startFinish, finish: separateFinish};

    known.forEach((p) => {
      const icon = L.divIcon({
        className: 'course-map-mark course-map-mark-background',
        html: `<span>${escapeHtml(p.label || p.mark)}</span>`,
        iconSize: [24, 24],
        iconAnchor: [12, 12]
      });
      const marker = L.marker([p.lat, p.lon], {icon, interactive: true}).bindPopup(popupHtml(p));
      marker.addTo(state.map); state.layers.push(marker);
    });

    if (startFinish) {
      const pts = [[startFinish.shore.lat, startFinish.shore.lon], [startFinish.seaward.lat, startFinish.seaward.lon]];
      const casing = L.polyline(pts, {color: '#ffffff', weight: 5, opacity: 0.7}).addTo(state.map);
      const line = L.polyline(pts, {color: '#111827', weight: 1.8, opacity: 0.8, dashArray: '9 7'}).addTo(state.map);
      state.layers.push(casing, line);
      const mid = pointAlong(startFinish.shore, startFinish.seaward, 0.52);
      const label = L.marker([mid.lat, mid.lon], {
        interactive: false,
        icon: L.divIcon({
          className: 'course-map-line-label',
          html: separateFinish ? '<span>Start line</span>'
                              : '<span>Start / finish line</span>',
          iconSize: [130, 24],
          iconAnchor: [65, 12]
        })
      }).addTo(state.map);
      state.layers.push(label);
      // Sized to its label so it stays centred on the point: "Bridge" at
      // Pwllheli, but a club's label can be longer.
      const shoreWidth = Math.max(54, 7 * String(startFinish.shore.mark).length + 16);
      const bridgeIcon = L.divIcon({
        className: 'course-map-bridge-marker',
        html: `<span>${escapeHtml(startFinish.shore.mark)}</span>`,
        iconSize: [shoreWidth, 22],
        iconAnchor: [shoreWidth / 2, 11]
      });
      const bridgeMarker = L.marker([startFinish.shore.lat, startFinish.shore.lon], {icon: bridgeIcon, interactive: true}).bindPopup(`<strong>${escapeHtml(startFinish.shore.meta.name)}</strong><br>Shore end of start/finish line`);
      bridgeMarker.addTo(state.map); state.layers.push(bridgeMarker);
    }

    // The finish line, when it is not the start line. Drawn in its own colour
    // so the two are never mistaken for each other on the water or on the TV.
    if (separateFinish) {
      const pts = [[separateFinish.shore.lat, separateFinish.shore.lon],
                   [separateFinish.seaward.lat, separateFinish.seaward.lon]];
      const casing = L.polyline(pts, {color: '#ffffff', weight: 5, opacity: 0.7}).addTo(state.map);
      const line = L.polyline(pts, {color: '#7c3aed', weight: 2.2, opacity: 0.9,
                                    dashArray: '9 7'}).addTo(state.map);
      state.layers.push(casing, line);
      const mid = pointAlong(separateFinish.shore, separateFinish.seaward, 0.52);
      const label = L.marker([mid.lat, mid.lon], {
        interactive: false,
        icon: L.divIcon({
          className: 'course-map-line-label course-map-finish-label',
          html: '<span>Finish line</span>',
          iconSize: [110, 24],
          iconAnchor: [55, 12]
        })
      }).addTo(state.map);
      state.layers.push(label);
      const shoreIcon = L.divIcon({
        className: 'course-map-bridge-marker',
        html: `<span>${escapeHtml(separateFinish.shore.mark)}</span>`,
        iconSize: [96, 22],
        iconAnchor: [48, 11]
      });
      const shoreMarker = L.marker([separateFinish.shore.lat, separateFinish.shore.lon],
        {icon: shoreIcon, interactive: true})
        .bindPopup(`<strong>${escapeHtml(separateFinish.shore.mark)}</strong><br>Shore end of the finish line`);
      shoreMarker.addTo(state.map); state.layers.push(shoreMarker);
    }

    route.forEach((p, idx) => {
      // A waypoint exists to bend the leg round a headland. It is not a mark, it is
      // not on the course board, and drawing a labelled circle for it would put a
      // mark on the chart that nobody is being asked to round. The bend speaks for
      // itself. Nor for the centre of a line, where the route starts or ends.
      if (p.waypoint || p.virtual) return;
      const cls = segmentClass(p.rounding);
      const icon = L.divIcon({
        className: `course-map-mark course-map-mark-route ${cls}`,
        html: `<span>${escapeHtml(p.label || p.mark)}</span>`,
        iconSize: [30, 30],
        iconAnchor: [15, 15]
      });
      const marker = L.marker([p.lat, p.lon], {icon, interactive: true, zIndexOffset: 1000}).bindPopup(popupHtml(p, idx));
      marker.addTo(state.map); state.layers.push(marker);
    });

    for (let i = 0; i < route.length - 1; i++) {
      const a = route[i], b = route[i + 1];
      const colour = bold ? boldColour(b.rounding) : segmentColour(b.rounding);
      // On its own dark edge the leg reads the same over night, chart and satellite.
      if (bold) state.layers.push(L.polyline([[a.lat, a.lon], [b.lat, b.lon]], {color: '#07111d', weight: 5, opacity: 0.5, interactive: false}).addTo(state.map));
      const line = L.polyline([[a.lat, a.lon], [b.lat, b.lon]], {color: colour, weight: bold ? 2.6 : 2.2, opacity: bold ? 0.95 : 0.7}).addTo(state.map);
      state.layers.push(line);
      const pos = pointAlong(a, b, 0.56);
      const bearing = bearingDegrees(a, b);
      const arrow = L.marker([pos.lat, pos.lon], {
        interactive: false,
        icon: L.divIcon({
          className: 'course-map-arrow',
          html: legArrowSvg(bearing, colour),
          iconSize: [20, 20],
          iconAnchor: [10, 10]
        })
      }).addTo(state.map);
      state.layers.push(arrow);
    }

    // When the course has been shortened, the route stops at the shorten mark
    // and boats proceed directly to the finish line. Draw that final leg as a
    // dashed line to the middle of the start/finish line so the chart matches
    // the "→ Finish" shown in the course sequence.
    const finishCentre = routeEnds(container).finish;
    if (container.dataset.shortened === '1' && (finishCentre || startFinish) && route.length) {
      const last = route[route.length - 1];
      // The centre of the race's finish line, which is not always the start line.
      const target = finishCentre || pointAlong(startFinish.shore, startFinish.seaward, 0.5);
      const finishColour = bold ? '#ffffff' : '#111827';
      const line = L.polyline([[last.lat, last.lon], [target.lat, target.lon]], {color: finishColour, weight: 2.2, opacity: 0.7, dashArray: '7 5'}).addTo(state.map);
      state.layers.push(line);
      const pos = pointAlong(last, target, 0.56);
      const bearing = bearingDegrees(last, target);
      const arrow = L.marker([pos.lat, pos.lon], {
        interactive: false,
        icon: L.divIcon({
          className: 'course-map-arrow',
          html: legArrowSvg(bearing, finishColour),
          iconSize: [20, 20],
          iconAnchor: [10, 10]
        })
      }).addTo(state.map);
      state.layers.push(arrow);
    }

    addWindOverlay(container);

    const fit = route.length ? route.map(p => [p.lat, p.lon]) : known.map(p => [p.lat, p.lon]);
    if (startFinish) fit.push([startFinish.shore.lat, startFinish.shore.lon], [startFinish.seaward.lat, startFinish.seaward.lon]);
    // The three places somebody asks to look at: the start line, the finish line
    // (the same line unless this race finishes elsewhere) and the whole course.
    // Kept, so a page can offer them as views without working the geometry out a
    // second time and coming to a different answer.
    const startView = startFinish
      ? [[startFinish.shore.lat, startFinish.shore.lon], [startFinish.seaward.lat, startFinish.seaward.lon]]
      : [];
    const finishView = separateFinish
      ? [[separateFinish.shore.lat, separateFinish.shore.lon],
         [separateFinish.seaward.lat, separateFinish.seaward.lon]]
      : startView;
    state.views = {start: startView, finish: finishView, course: fit.concat(finishView)};
    // Kept as something that can be done again: a chart built while its tab was
    // shut worked this out for a chart of no size, and settle() repeats it the
    // first time the chart can actually be seen.
    state.home = () => {
      if (fit.length) {
        state.map.fitBounds(L.latLngBounds(fit), {padding: [28, 28], maxZoom: 14, animate: false});
        return;
      }
      // Nothing on the page has a position. Centre on the start line's shore
      // point if the page gave one; otherwise there is nowhere to centre on.
      const shoreLat = parseNumber(container.dataset.bridgeLat);
      const shoreLon = parseNumber(container.dataset.bridgeLon);
      if (shoreLat !== null && shoreLon !== null) state.map.setView([shoreLat, shoreLon], 13);
      else state.map.setView([0, 0], 2);
    };
    state.home();
    // A compound mark (Y, A) has no position of its own: it stands for its
    // corner buoys, and those are what is drawn. It is on the chart when every
    // corner is, so it must not be reported as missing while both are in view.
    const located = m => {
      if (validLatLon(allMarks[m.mark])) return true;
      const parts = compoundComponents(allMarks, m.mark, m.rounding);
      return parts.length > 0 && parts.every(c => c !== m.mark && validLatLon(allMarks[c]));
    };
    const missing = (courseMarks || []).map(normaliseMark).filter(m => m && !located(m))
      .map(m => markDisplayCode(allMarks, m.mark));
    const msg = container.closest('.course-map-wrap')?.querySelector('.course-map-message');
    if (msg) msg.textContent = missing.length ? `Chart note: no coordinates are available for ${missing.join(', ')}.` : '';
    setTimeout(() => settle(container), 100);
  }

  // --- A chart that is not on screen has no size --------------------------
  //
  // Leaflet measures its container once and draws for that size. A chart inside
  // a tab that is not open measures 0 x 0: the course is fitted to nothing, and
  // when the tab is opened the tiles cover a corner and the course sits wherever
  // the arithmetic for an empty box left it. The page used to put that right
  // itself, once, fifty milliseconds after the first time the tab was shown --
  // which missed a chart that was not built yet, and did nothing for a chart
  // re-measured while hidden (below), so it "did not always draw properly".
  //
  // So the chart looks after itself. settle() is called whenever its box changes
  // size, and does nothing while it has none.
  function hasSize(container) {
    return container.clientWidth > 0 && container.clientHeight > 0;
  }

  function settle(container) {
    const state = container && container._courseMap;
    if (!state || !state.map || !hasSize(container)) return;
    state.map.invalidateSize({animate: false});
    if (state.sized) return;
    // The first time it can be seen: fit the course again, now that there is
    // something to fit it to, and tell the page, which may have a boat to show.
    state.sized = true;
    if (state.home) state.home();
    container.dispatchEvent(new window.CustomEvent('coursemap:shown', {bubbles: true}));
  }

  function watchSize(container) {
    if (!window.ResizeObserver || container._courseMapWatch) return;
    container._courseMapWatch = new window.ResizeObserver(() => settle(container));
    container._courseMapWatch.observe(container);
  }

  function projectPoint(p, bounds, width, height, pad) {
    const latRange = Math.max(0.00001, bounds.maxLat - bounds.minLat);
    const lonRange = Math.max(0.00001, bounds.maxLon - bounds.minLon);
    const x = pad + ((p.lon - bounds.minLon) / lonRange) * (width - pad * 2);
    const y = pad + ((bounds.maxLat - p.lat) / latRange) * (height - pad * 2);
    return {x, y};
  }

  // SVG fallback for offline/test environments without Leaflet or web tiles.
  function makeSvgMap(container, allMarks, courseMarks) {
    const route = routePoints(allMarks, courseMarks, startMarkOf(container), container);
    const known = allKnownPoints(allMarks);
    const startFinish = startFinishPoints(container, allMarks);
    const fit = route.length ? route.slice() : known.slice();
    if (startFinish) fit.push(startFinish.shore, startFinish.seaward);
    const width = Math.max(520, container.clientWidth || 720);
    const height = Math.max(320, Math.floor(width * 0.52));
    const pad = 34;
    if (!fit.length) {
      container.innerHTML = '<div class="course-map-fallback">No chart coordinates are available.</div>';
      return;
    }
    const bounds = fit.reduce((acc, p) => ({
      minLat: Math.min(acc.minLat, p.lat), maxLat: Math.max(acc.maxLat, p.lat),
      minLon: Math.min(acc.minLon, p.lon), maxLon: Math.max(acc.maxLon, p.lon)
    }), {minLat: Infinity, maxLat: -Infinity, minLon: Infinity, maxLon: -Infinity});
    const latPad = Math.max(0.003, (bounds.maxLat - bounds.minLat) * 0.22);
    const lonPad = Math.max(0.003, (bounds.maxLon - bounds.minLon) * 0.22);
    bounds.minLat -= latPad; bounds.maxLat += latPad; bounds.minLon -= lonPad; bounds.maxLon += lonPad;

    const parts = [`<svg class="course-map-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="Course chart">`,
      `<rect width="${width}" height="${height}" fill="#dbeafe"/>`,
      // Classed so a page that chose this drawing on purpose can hide the note.
      // On the water it is the design -- no tiles, no Leaflet, no network --
      // and "chart tiles unavailable" there reads as something being broken.
      `<text class="course-map-fallback-note" x="14" y="24" fill="#475569" font-size="13">Chart tiles unavailable — showing plotted mark positions</text>`];
    known.forEach(p => {
      const q = projectPoint(p, bounds, width, height, pad);
      parts.push(`<circle cx="${q.x}" cy="${q.y}" r="8" fill="#fde68a" stroke="#334155" stroke-width="2"/>`);
      parts.push(`<text x="${q.x + 10}" y="${q.y + 4}" fill="#0f172a" font-size="13" font-weight="700">${escapeHtml(p.label || p.mark)}</text>`);
    });
    if (startFinish) {
      const a = projectPoint(startFinish.shore, bounds, width, height, pad);
      const b = projectPoint(startFinish.seaward, bounds, width, height, pad);
      parts.push(`<line x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" stroke="#ffffff" stroke-width="8" stroke-linecap="round"/>`);
      parts.push(`<line x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" stroke="#111827" stroke-width="3" stroke-dasharray="10 8" stroke-linecap="round"/>`);
      parts.push(`<text x="${(a.x+b.x)/2 + 8}" y="${(a.y+b.y)/2 - 8}" fill="#111827" font-size="12" font-weight="700">Start / finish</text>`);
    }
    for (let i = 0; i < route.length - 1; i++) {
      const a = projectPoint(route[i], bounds, width, height, pad);
      const b = projectPoint(route[i + 1], bounds, width, height, pad);
      const bearing = bearingDegrees(route[i], route[i + 1]);
      const colour = segmentColour(route[i + 1].rounding);
      const mx = a.x + (b.x - a.x) * 0.56;
      const my = a.y + (b.y - a.y) * 0.56;
      parts.push(`<line x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" stroke="${colour}" stroke-width="4" stroke-linecap="round"/>`);
      parts.push(`<polygon points="0,-6 14,0 0,6" fill="#111827" transform="translate(${mx},${my}) rotate(${bearing - 90})"/>`);
    }
    // Shortened-course final leg: dashed line from the shorten mark to the
    // middle of the start/finish line (see the Leaflet renderer above).
    const svgFinish = routeEnds(container).finish;
    if (container.dataset.shortened === '1' && (svgFinish || startFinish) && route.length) {
      const last = route[route.length - 1];
      const target = svgFinish || pointAlong(startFinish.shore, startFinish.seaward, 0.5);
      const a = projectPoint(last, bounds, width, height, pad);
      const b = projectPoint(target, bounds, width, height, pad);
      const bearing = bearingDegrees(last, target);
      const mx = a.x + (b.x - a.x) * 0.56;
      const my = a.y + (b.y - a.y) * 0.56;
      parts.push(`<line x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" stroke="#111827" stroke-width="4" stroke-dasharray="8 6" stroke-linecap="round"/>`);
      parts.push(`<polygon points="0,-6 14,0 0,6" fill="#111827" transform="translate(${mx},${my}) rotate(${bearing - 90})"/>`);
    }
    const twd = parseNumber(container.dataset.windDirection);
    if (twd !== null) {
      const downwind = norm360(twd + 180);
      parts.push(`<g transform="translate(${width - 82},58) rotate(${downwind})"><line x1="0" y1="-28" x2="0" y2="28" stroke="#7c2d12" stroke-width="5" stroke-linecap="round"/><polygon points="0,38 -10,20 10,20" fill="#7c2d12"/></g>`);
      parts.push(`<text x="${width - 150}" y="22" fill="#7c2d12" font-size="13" font-weight="700">Wind from ${norm360(twd).toFixed(0)}°T</text>`);
    }
    route.forEach(p => {
      if (p.virtual) return;
      const q = projectPoint(p, bounds, width, height, pad);
      parts.push(`<circle cx="${q.x}" cy="${q.y}" r="11" fill="#fde047" stroke="${segmentColour(p.rounding)}" stroke-width="3"/>`);
      parts.push(`<text x="${q.x}" y="${q.y + 4}" text-anchor="middle" fill="#0f172a" font-size="13" font-weight="800">${escapeHtml(p.label || p.mark)}</text>`);
    });
    parts.push('</svg>');
    container.innerHTML = parts.join('');
  }

  function render(container, newCourseMarks) {
    if (!container) return;
    const allMarks = parseJson(container.dataset.allMarks, {});
    const courseMarks = newCourseMarks || parseJson(container.dataset.courseMarks, []);
    if (newCourseMarks) container.dataset.courseMarks = JSON.stringify(newCourseMarks);
    if (window.L) makeLeafletMap(container, allMarks, courseMarks);
    else makeSvgMap(container, allMarks, courseMarks);
  }

  function setWind(container, twd) {
    if (!container) return;
    const n = parseNumber(twd);
    if (n === null) container.dataset.windDirection = '';
    else container.dataset.windDirection = String(norm360(n));
    // With Leaflet already initialised, just update the overlay so the map does
    // not repeatedly refit/jump as the live weather station sample changes.
    if (window.L && container._courseMap) addWindOverlay(container);
    else render(container);
  }

  function updateAllWind(root, twd) {
    (root || document).querySelectorAll('.course-map').forEach(el => setWind(el, twd));
  }

  function initAll(root) {
    (root || document).querySelectorAll('.course-map').forEach(el => render(el));
  }

  // Overlay live boat positions on an already-initialised Leaflet map. Boat
  // markers live on their own layer array (state.boatLayers), separate from the
  // course geometry layers, so refreshing positions never refits or rebuilds the
  // course — mirroring how the wind overlay is updated independently.
  // opts.fit: also zoom/pan so every boat is visible — used by the Trackers map,
  // where a tracker may be nowhere near the race area. It only refits when the
  // markers would otherwise be off-screen (or on the first fix), so a map the
  // user has panned/zoomed is not yanked back on every refresh.
  function updateBoats(root, boats, opts) {
    if (!window.L) return;
    const options = opts || {};
    (root || document).querySelectorAll('.course-map').forEach(container => {
      const state = container._courseMap;
      if (!state || !state.map) return;
      if (!state.boatLayers) state.boatLayers = [];
      state.boatLayers.forEach(l => state.map.removeLayer(l));
      state.boatLayers = [];
      // A page that wants to know which boat was tapped says so with
      // opts.onBoatClick(entryId). Each marker answers a tap on itself, which is
      // what puts a boat ahead of the mark it is rounding. But the markers are
      // rebuilt on every frame of a replay, and a tap that lands between one
      // frame and the next finds its marker gone before the finger lifts: that
      // tap falls through to the map, which matches it to the nearest boat.
      const pick = typeof options.onBoatClick === 'function';
      if (pick) {
        state.onBoatClick = options.onBoatClick;
        if (!state.boatClickBound) {
          state.boatClickBound = true;
          state.map.on('click', ev => {
            let best = null, bestPx = BOAT_TAP_PX;
            (state.boatHits || []).forEach(h => {
              const px = state.map.latLngToContainerPoint([h.lat, h.lon]).distanceTo(ev.containerPoint);
              if (px <= bestPx) { best = h; bestPx = px; }
            });
            if (best && state.onBoatClick) state.onBoatClick(best.entry_id);
          });
        }
      }
      state.boatHits = [];
      const points = [];
      const sides = options.bold ? placeLabels(state, boats || []) : {};
      (boats || []).forEach(b => {
        if (b.lat === null || b.lon === null || b.lat === undefined || b.lon === undefined) return;
        const cog = (b.cog === null || b.cog === undefined) ? null : norm360(b.cog);
        // A favourite carries a star, so it can be found in a crowded fleet.
        const label = escapeHtml((b.favourite ? '★ ' : '') + (b.sail_no || b.boat_name || ''));
        const finished = b.status && b.status !== 'RACING';
        const cls = 'course-map-boat' + (b.stale ? ' stale' : '') + (finished ? ' finished' : '')
                  + (b.selected ? ' selected' : '');
        // Each boat in its own colour where the caller has one (the replay gives
        // every boat a colour for its trail), so hull and trail read as one boat.
        const fill = finished ? '#15803d' : (b.colour || '#1d4ed8');
        const icon = window.L.divIcon({
          className: cls,
          // The label is outlined in the boat's own colour, so the sail number
          // and the hull read as one object at a glance on a crowded start.
          html: (options.bold ? sailedBoatSvg(cog, fill, options.twd) : boatSvg(cog, fill))
                + (options.bold
                  ? `<span class="course-map-boat-label bold ${sides[b.entry_id]}" style="--boat:${fill}">${escapeHtml((b.favourite ? '★ ' : '') + (b.boat_name || b.sail_no || ''))}`
                    + `${b.sog === null || b.sog === undefined ? '' : `<i>${Number(b.sog).toFixed(1)}</i>`}</span>`
                  : `<span class="course-map-boat-label" style="border-color:${fill}">${label}</span>`),
          iconSize: options.bold ? [34, 34] : [22, 22], iconAnchor: options.bold ? [17, 17] : [11, 11]
        });
        const sog = (b.sog === null || b.sog === undefined) ? '' : ` · ${Number(b.sog).toFixed(1)} kn`;
        const marker = window.L.marker([b.lat, b.lon], {
          icon, zIndexOffset: b.selected ? 2500 : 2000, title: `${b.boat_name || ''}${sog}`,
        });
        marker.addTo(state.map);
        state.boatLayers.push(marker);
        if (pick && b.entry_id !== undefined && b.entry_id !== null) {
          const entryId = b.entry_id;
          marker.on('click', () => { if (state.onBoatClick) state.onBoatClick(entryId); });
          state.boatHits.push({entry_id: entryId, lat: b.lat, lon: b.lon});
        }
        points.push([b.lat, b.lon]);
      });
      if (options.fit && points.length) {
        const bounds = window.L.latLngBounds(points);
        const needsFit = !state.boatsFitted || !state.map.getBounds().contains(bounds);
        if (needsFit) {
          state.map.fitBounds(bounds, {padding: [40, 40], maxZoom: 15});
          state.boatsFitted = true;
        }
      }
    });
  }

  // Draw each boat's track so far, for the replay viewer. Trails live on their
  // own layer array for the same reason boats do: redrawing them every frame
  // must not touch the course geometry or refit the map.
  //   trails: [{points: [[lat, lon], ...], colour: '#rrggbb', dim: bool}, ...]
  function updateTrails(root, trails) {
    if (!window.L) return;
    (root || document).querySelectorAll('.course-map').forEach(container => {
      const state = container._courseMap;
      if (!state || !state.map) return;
      if (!state.trailLayers) state.trailLayers = [];
      state.trailLayers.forEach(l => state.map.removeLayer(l));
      state.trailLayers = [];
      (trails || []).forEach(t => {
        if (!t || !t.points || t.points.length < 2) return;
        if (container.dataset.look === 'bold') { boldTrail(state, t); return; }
        const line = window.L.polyline(t.points, {
          color: t.colour || '#0f314e',
          weight: t.dim ? 1.5 : 2.5,
          opacity: t.dim ? 0.35 : 0.8,
          interactive: false,
        });
        line.addTo(state.map);
        state.trailLayers.push(line);
      });
    });
  }

  // A trail that fades with age, over a soft glow of itself: the bright end is
  // where the boat is, so the way it is going needs no arrow.
  const TRAIL_PIECES = 7;
  function boldTrail(state, t) {
    const n = t.points.length, strength = t.dim ? 0.3 : 1;
    const add = (pts, style) => {
      const line = window.L.polyline(pts, {color: t.colour || '#38bdf8', interactive: false, ...style});
      line.addTo(state.map); state.trailLayers.push(line);
    };
    add(t.points.slice(Math.floor(n * 0.45)), {weight: 5, opacity: 0.3 * strength});
    for (let i = 0; i < TRAIL_PIECES; i++) {
      const pts = t.points.slice(Math.floor(n * i / TRAIL_PIECES), Math.floor(n * (i + 1) / TRAIL_PIECES) + 1);
      const age = (i + 1) / TRAIL_PIECES;
      if (pts.length > 1) add(pts, {weight: 1.2 + 2.6 * age, opacity: (0.12 + 0.88 * age * age) * strength, lineCap: 'butt'});
    }
  }

  // The chart is capped by viewport height as well as width, so resizing the
  // window — or rotating a phone — changes the container and Leaflet has to be
  // told, or it keeps drawing tiles for the size it was built at. Debounced,
  // because a drag-resize fires this continuously.
  //
  // Only a chart that is on screen. A phone fires `resize` every time its
  // address bar slides away, which is every time the page is scrolled; telling
  // a chart in a closed tab to measure itself then set it to 0 x 0, and it
  // was still that size when its tab was opened.
  let resizeTimer = null;
  window.addEventListener('resize', () => {
    window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      document.querySelectorAll('.course-map').forEach(settle);
    }, 150);
  });

  // Zoom to a set of points — the clubhouse display uses this to follow the part
  // of the course the fleet is actually on.
  //
  // The hysteresis is the whole of it. This is called every few seconds for an
  // hour on a screen nobody is watching closely, and a map that re-fits whenever
  // a boat moves a length is a map permanently in motion. So it only moves when
  // the view no longer holds what it should, or when it is holding far more than
  // it needs and could usefully close in.
  function fitTo(root, points, options) {
    if (!window.L || !points || !points.length) return false;
    const opts = options || {};
    const minSpanM = opts.minSpanM || 0;
    const slack = opts.slack || 1.9;         // how much bigger than needed is tolerated
    let moved = false;
    (root || document).querySelectorAll('.course-map').forEach(container => {
      const state = container._courseMap;
      if (!state || !state.map) return;
      let target = window.L.latLngBounds(points);
      if (minSpanM > 0) {
        // Never zoom past this, or a fleet in close company fills the screen with
        // one boat length of sea.
        const c = target.getCenter();
        const dLat = minSpanM / 2 / 111320;
        const dLon = dLat / Math.max(0.2, Math.cos(c.lat * Math.PI / 180));
        target = target.extend(window.L.latLngBounds(
          [c.lat - dLat, c.lng - dLon], [c.lat + dLat, c.lng + dLon]));
      }
      // Insets are the parts of the map covered by something else — on the
      // clubhouse display the header across the top and the leaderboard down the
      // right. Both the fit and the "is it still good enough" test work on the
      // part that can actually be seen, or the fleet ends up neatly centred
      // underneath the leaderboard.
      const inset = opts.insets || {};
      const size = state.map.getSize();
      const left = inset.left || 0, top = inset.top || 0;
      const right = inset.right || 0, bottom = inset.bottom || 0;
      const visible = (left || top || right || bottom)
        ? window.L.latLngBounds(
            state.map.containerPointToLatLng([left, top]),
            state.map.containerPointToLatLng([Math.max(left + 1, size.x - right),
                                              Math.max(top + 1, size.y - bottom)]))
        : state.map.getBounds();
      const span = b => Math.max(1e-9, (b.getNorth() - b.getSouth()))
                      * Math.max(1e-9, (b.getEast() - b.getWest()));
      const holds = visible.contains(target);
      const roomy = span(visible) > span(target) * slack;
      if (holds && !roomy) return;           // good enough; leave it alone
      const pad = opts.padding || [60, 60];
      state.map.flyToBounds(target, {
        paddingTopLeft: [left + pad[0], top + pad[1]],
        paddingBottomRight: [right + pad[0], bottom + pad[1]],
        maxZoom: opts.maxZoom || 15,
        duration: opts.duration || 1.6,
      });
      moved = true;
    });
    return moved;
  }

  // Re-measure after the container changes size for a reason the window does not
  // know about — going full screen moves the map with CSS, which fires no resize
  // event, and Leaflet would carry on drawing at the old size.
  function invalidate(root) {
    if (!window.L) return;
    (root || document).querySelectorAll('.course-map').forEach(settle);
  }

  // The Leaflet map under `root`, for a page that needs to move it or listen to
  // it (the competitor chart follows a chosen boat, and stops when the viewer
  // drags the map away). Null with no Leaflet, or before the chart is drawn.
  function mapOf(root) {
    const container = (root || document).querySelector('.course-map');
    return (container && container._courseMap && container._courseMap.map) || null;
  }

  // {start, finish, course}: the points each of those views should hold, as
  // [lat, lon] pairs. See makeLeafletMap, which is where they are worked out.
  function views(root) {
    const container = (root || document).querySelector('.course-map');
    return (container && container._courseMap && container._courseMap.views) || null;
  }

  // {route, start, finish}: what the chart drew, for a page that draws it again.
  function geometry(root) {
    const container = (root || document).querySelector('.course-map');
    return (container && container._courseMap && container._courseMap.geometry) || null;
  }

  window.RaceCourseMap = {setBase, geometry, initAll, render, setWind, updateAllWind, updateBoats,
                          updateTrails, invalidate, fitTo, mapOf, views};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => initAll(document));
  else initAll(document);
})();
