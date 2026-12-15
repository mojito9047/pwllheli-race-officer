// Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE.
// Marks & lines: a map to move marks on, and a map to lay out the start and
// finish lines on, with the camera and weather station sited at a line.
//
// Marks are saved one at a time, on the drop, through the same route a phone on
// the water uses -- so a moved mark keeps its old position for races already
// sailed. Lines are edited as a set and saved together, because the usual start
// and finish are a choice between them and "exactly one usual finish" is only
// true of the whole set.
(function () {
  'use strict';
  const dataEl = document.getElementById('marksLinesData');
  const root = document.querySelector('.marks-lines');
  if (!dataEl || !root || !window.L) return;

  let data = JSON.parse(dataEl.textContent || '{}');
  const canEditMarks = root.dataset.canEditMarks === '1';
  const canManageMarks = root.dataset.canManageMarks === '1';
  const canManageLines = root.dataset.canManageLines === '1';
  const BASE = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
  const SEAMARKS = 'https://tiles.openseamap.org/seamark/{z}/{x}/{y}.png';
  // An end left blank counts this far past it if it is on a mark (a buoy swings)
  // and not at all if it is a fixed point. The same rule as core.lines.
  const DEFAULT_EXTENSION_M = 150;

  // --- small helpers ------------------------------------------------------
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === null || v === undefined || v === false) return;
      if (k === 'text') node.textContent = v;
      else if (k === 'on') Object.entries(v).forEach(([ev, fn]) => node.addEventListener(ev, fn));
      else if (k in node && typeof v !== 'string') node[k] = v;
      else node.setAttribute(k, v === true ? '' : String(v));
    });
    (children || []).forEach(c => node.append(c));
    return node;
  }
  function metres(a, b) {
    const R = 6371000, toRad = d => d * Math.PI / 180;
    const dLat = toRad(b[0] - a[0]), dLon = toRad(b[1] - a[1]);
    const h = Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(a[0])) * Math.cos(toRad(b[0])) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }
  function distanceText(m) { return m >= 1000 ? (m / 1000).toFixed(2) + ' km' : Math.round(m) + ' m'; }
  function setStatus(id, text, bad) {
    const node = document.getElementById(id);
    if (!node) return;
    node.textContent = text || '';
    node.classList.toggle('bad', !!bad);
  }
  function makeMap(id) {
    const map = L.map(id, {scrollWheelZoom: true, zoomSnap: 0.5});
    L.tileLayer(BASE, {maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'}).addTo(map);
    L.tileLayer(SEAMARKS, {maxZoom: 18, attribution: 'Seamarks &copy; OpenSeaMap'}).addTo(map);
    return map;
  }
  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  }
  // The label goes in the icon itself: Leaflet does not create a marker's element
  // until its map has a view, and the Lines map has none while its tab is hidden.
  function markIcon(code, cls) {
    return L.divIcon({className: 'ml-mark ' + (cls || ''), iconSize: [30, 30], iconAnchor: [15, 15],
                      html: '<span>' + escapeHtml(code) + '</span>'});
  }
  function allMarkPoints() {
    return Object.values(data.marks || {}).map(m => [m.lat, m.lon]);
  }
  function fit(map, points) {
    const pts = points.filter(p => p && isFinite(p[0]) && isFinite(p[1]));
    if (pts.length) map.fitBounds(L.latLngBounds(pts).pad(0.12), {maxZoom: 16});
    else map.setView([0, 0], 2);
  }

  // --- tabs ---------------------------------------------------------------
  const maps = {};
  function showTab(id) {
    root.querySelectorAll('.tab-button').forEach(b => b.classList.toggle('active', b.dataset.tab === id));
    root.querySelectorAll('.tab-pane').forEach(p => p.classList.toggle('active', p.id === id));
    if (history.replaceState) history.replaceState(null, '', id === 'tab-lines' ? '#lines' : '#marks');
    // A map laid out while its tab was hidden measured itself as 0x0.
    Object.values(maps).forEach(m => m.invalidateSize());
    if (id === 'tab-lines') linesView.refit();
  }
  root.querySelectorAll('.tab-button').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));

  // --- the marks map ------------------------------------------------------
  const marksView = (function () {
    const map = maps.marks = makeMap('marksMap');
    const markers = {};
    let ghost = null;

    Object.entries(data.marks || {}).forEach(([code, m]) => {
      const draggable = canEditMarks && m.movable;
      const marker = L.marker([m.lat, m.lon], {
        icon: markIcon(code, (m.waypoint ? 'waypoint' : '') + (draggable ? ' movable' : '')),
        draggable: draggable, keyboard: true, title: code + ' — ' + m.name, autoPan: true,
      }).addTo(map);
      marker.bindTooltip(code + ' — ' + m.name, {direction: 'top', offset: [0, -14]});
      if (draggable) marker.on('dragend', () => moveMark(code, marker));
      markers[code] = marker;
    });
    fit(map, allMarkPoints());

    async function post(code, lat, lon, confirm) {
      const res = await fetch('/admin/marks/' + encodeURIComponent(code) + '/position', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({lat: lat, lon: lon, source: 'map', confirm: !!confirm}),
      });
      let body = {};
      try { body = await res.json(); } catch (e) { /* not JSON */ }
      return {ok: res.ok && body.ok, body: body};
    }

    async function moveMark(code, marker) {
      const before = [data.marks[code].lat, data.marks[code].lon];
      const ll = marker.getLatLng();
      const moved = metres(before, [ll.lat, ll.lng]);
      if (!window.confirm('Move ' + code + ' ' + distanceText(moved) + '?\n\n' +
                          'Races already sailed keep its old position.')) {
        marker.setLatLng(before);
        return;
      }
      setStatus('marksStatus', 'Saving ' + code + '…');
      let result = await post(code, ll.lat, ll.lng, false);
      if (!result.ok && /confirm/i.test(result.body.message || '') &&
          window.confirm(result.body.message)) {
        result = await post(code, ll.lat, ll.lng, true);
      }
      if (!result.ok) {
        marker.setLatLng(before);
        setStatus('marksStatus', result.body.message || ('Could not move ' + code + '.'), true);
        return;
      }
      data.marks[code].lat = ll.lat;
      data.marks[code].lon = ll.lng;
      const cell = document.querySelector('tr[data-mark="' + CSS.escape(code) + '"] .mark-pos');
      if (cell && result.body.lat_text) {
        cell.textContent = result.body.lat_text + ' ' + result.body.lon_text;
        cell.append(el('br'), el('span', {class: 'small muted', text: 'moved on the map just now'}));
      }
      setStatus('marksStatus', code + ' moved ' + distanceText(moved) + '.');
      linesView.marksChanged();
    }

    // Click to place a new mark: fills in the Add a mark form below, which keeps
    // its own validation and its code and name fields.
    const form = document.querySelector('#add-mark form');
    if (canManageMarks && form) {
      map.on('click', ev => {
        const lat = form.querySelector('input[name="lat"]');
        const lon = form.querySelector('input[name="lon"]');
        if (!lat || !lon) return;
        lat.value = ev.latlng.lat.toFixed(6);
        lon.value = ev.latlng.lng.toFixed(6);
        if (ghost) ghost.remove();
        ghost = L.marker(ev.latlng, {icon: markIcon('+', 'ghost')}).addTo(map);
        setStatus('marksStatus', 'Position filled in below — give the new mark a code and a name.');
        const code = form.querySelector('input[name="code"]');
        if (code) { code.scrollIntoView({block: 'center', behavior: 'smooth'}); code.focus({preventScroll: true}); }
      });
    }
    return {map: map};
  })();

  // --- the lines map and editor ------------------------------------------
  const linesView = (function () {
    const map = maps.lines = makeMap('linesMap');
    const list = document.getElementById('lineList');
    const form = document.getElementById('lineForm');
    const saveBtn = document.getElementById('linesSave');
    const discardBtn = document.getElementById('linesDiscard');
    const addBtn = document.getElementById('lineAdd');
    const layer = L.layerGroup().addTo(map);
    const markLayer = L.layerGroup().addTo(map);
    let lines = [];
    let selected = 0;
    let dirty = false;
    let fitted = false;

    function reset() {
      lines = JSON.parse(JSON.stringify(data.lines || []));
      selected = Math.min(selected, Math.max(0, lines.length - 1));
      setDirty(false);
      drawMarks();
      render();
    }

    function setDirty(value) {
      dirty = value;
      if (saveBtn) saveBtn.disabled = !value;
      if (discardBtn) discardBtn.disabled = !value;
    }
    function changed() { setDirty(true); draw(); renderList(); }

    function endPoint(end) {
      if (!end) return null;
      if (end.mark) {
        const m = (data.marks || {})[end.mark];
        return m ? [m.lat, m.lon] : null;
      }
      return (end.lat !== undefined && end.lat !== null) ? [Number(end.lat), Number(end.lon)] : null;
    }
    function endName(end) {
      if (!end) return '—';
      if (end.mark) return end.label || ('mark ' + end.mark);
      return end.label || 'a point';
    }

    function drawMarks() {
      markLayer.clearLayers();
      Object.entries(data.marks || {}).forEach(([code, m]) => {
        const marker = L.marker([m.lat, m.lon], {icon: markIcon(code, 'small' + (m.waypoint ? ' waypoint' : '')),
                                                 interactive: true, keyboard: false}).addTo(markLayer);
        marker.bindTooltip(code + ' — ' + m.name, {direction: 'top', offset: [0, -12]});
        // Click a mark to put the selected line's nearer free end on it.
        marker.on('click', () => snapToMark(code));
      });
    }

    function draw() {
      layer.clearLayers();
      let selectedPoly = null;
      lines.forEach((line, i) => {
        const a = endPoint(line.seaward), b = endPoint(line.shore);
        const isSel = i === selected;
        if (a && b) {
          const poly = L.polyline([a, b], {
            color: isSel ? '#c8102e' : '#1d3557', weight: isSel ? 5 : 3,
            opacity: isSel ? 1 : 0.7, dashArray: isSel ? null : '8 6',
          }).addTo(layer);
          poly.bindTooltip(line.name + (line.default_start ? ' · usual start' : '') +
                           (line.default_finish ? ' · usual finish' : '') +
                           (line.camera ? ' · camera' : ''), {sticky: true});
          poly.on('click', () => { selected = i; render(); });
          if (isSel) selectedPoly = poly;
        }
        if (!isSel) return;
        ['seaward', 'shore'].forEach(which => {
          const end = line[which];
          const p = endPoint(end);
          if (!p || end.mark) return;
          const handle = L.marker(p, {
            icon: L.divIcon({className: 'ml-end' + (which === 'shore' ? ' shore' : ''),
                             iconSize: [22, 22], iconAnchor: [11, 11], html: ''}),
            draggable: canManageLines, autoPan: true,
            title: (which === 'shore' ? 'Shore end: ' : 'Seaward end: ') + endName(end),
          }).addTo(layer);
          handle.on('drag', ev => {
            end.lat = ev.latlng.lat; end.lon = ev.latlng.lng;
            const other = endPoint(line[which === 'shore' ? 'seaward' : 'shore']);
            if (selectedPoly && other) {
              selectedPoly.setLatLngs(which === 'shore' ? [other, [end.lat, end.lon]] : [[end.lat, end.lon], other]);
            }
          });
          handle.on('dragend', () => { changed(); renderForm(); });
        });
      });
    }

    function snapToMark(code) {
      const line = lines[selected];
      if (!line || !canManageLines) return;
      const m = data.marks[code];
      // The free end nearer the mark, else the seaward end.
      const ends = ['seaward', 'shore'].filter(w => line[w] && !line[w].mark);
      if (!ends.length) return;
      const target = ends.length === 1 ? ends[0] : ends.reduce((best, w) =>
        metres(endPoint(line[w]) || [m.lat, m.lon], [m.lat, m.lon]) <
        metres(endPoint(line[best]) || [m.lat, m.lon], [m.lat, m.lon]) ? w : best);
      if (line.sailed) {
        setStatus('linesStatus', line.name + ' has been raced on, so its ends cannot be swapped for a mark.', true);
        return;
      }
      line[target] = {mark: code, label: line[target].label || ''};
      changed(); renderForm();
    }

    function renderList() {
      list.innerHTML = '';
      lines.forEach((line, i) => {
        const tags = [];
        if (line.default_start) tags.push('usual start');
        if (line.default_finish) tags.push('usual finish');
        if (line.camera) tags.push('camera');
        if (line.weather_station) tags.push('weather');
        list.append(el('li', {class: i === selected ? 'selected' : ''}, [
          el('button', {type: 'button', class: 'ml-line-pick', on: {click: () => { selected = i; render(); zoomTo(i); }}}, [
            el('strong', {text: line.name || '(unnamed)'}),
            el('span', {class: 'small muted', text: tags.join(' · ') || ' '}),
          ]),
        ]));
      });
    }

    function field(labelText, input, hint) {
      return el('label', {}, [document.createTextNode(labelText), input].concat(
        hint ? [el('span', {class: 'small muted', text: hint})] : []));
    }

    function endEditor(line, which) {
      const end = line[which] || {};
      const title = which === 'shore' ? 'Shore end' : 'Seaward end';
      const select = el('select', {disabled: !canManageLines || !!line.sailed});
      select.append(el('option', {value: '', text: 'A point (drag it on the map)'}));
      Object.entries(data.marks || {}).forEach(([code, m]) => {
        select.append(el('option', {value: code, text: code + ' — ' + m.name, selected: end.mark === code}));
      });
      if (!end.mark) select.value = '';
      select.addEventListener('change', () => {
        if (select.value) {
          line[which] = {mark: select.value, label: end.label || ''};
        } else {
          const p = endPoint(end) || mapCentre(which);
          line[which] = {lat: p[0], lon: p[1], label: end.label || ''};
        }
        changed(); renderForm();
      });
      const label = el('input', {type: 'text', value: end.label || '', maxlength: '80',
                                 placeholder: which === 'shore' ? 'e.g. the clubhouse flagstaff' : 'e.g. the outer distance mark',
                                 disabled: !canManageLines});
      label.addEventListener('input', () => { end.label = label.value; setDirty(true); });
      const p = endPoint(end);
      const where = end.mark ? '' : (p ? p[0].toFixed(6) + ', ' + p[1].toFixed(6) : 'not placed');
      const extKey = which === 'shore' ? 'shore_extension_m' : 'seaward_extension_m';
      const own = line[extKey];
      const ext = el('input', {type: 'number', min: '0', max: '1000', step: '10',
                               value: (own === null || own === undefined) ? '' : String(own),
                               placeholder: String(end.mark ? DEFAULT_EXTENSION_M : 0),
                               disabled: !canManageLines});
      // Blank sends null, which puts the end back on its default.
      ext.addEventListener('input', () => { line[extKey] = ext.value === '' ? null : Number(ext.value); setDirty(true); });
      return el('fieldset', {class: 'ml-end-fields'}, [
        el('legend', {text: title}),
        field('On', select),
        field('Called', label),
        field('Counts this far past it (m)', ext),
        where ? el('p', {class: 'small muted', text: 'At ' + where}) : document.createTextNode(''),
      ]);
    }

    function deviceSelect(line, key, options, noneText) {
      const select = el('select', {disabled: !canManageLines});
      select.append(el('option', {value: '', text: noneText}));
      (options || []).forEach(d => select.append(el('option', {value: d.key, text: d.name, selected: line[key] === d.key})));
      select.addEventListener('change', () => {
        // One camera, one place: siting it here takes it off any other line.
        if (select.value) lines.forEach(l => { if (l !== line && l[key] === select.value) l[key] = ''; });
        line[key] = select.value;
        changed();
      });
      return select;
    }

    function renderForm() {
      form.innerHTML = '';
      const line = lines[selected];
      if (!line) { form.append(el('p', {class: 'muted', text: 'No lines yet.'})); return; }
      const name = el('input', {type: 'text', value: line.name || '', maxlength: '80', required: true,
                                disabled: !canManageLines});
      name.addEventListener('input', () => { line.name = name.value; setDirty(true); renderList(); });
      const desc = el('textarea', {rows: '2', maxlength: '600', disabled: !canManageLines});
      desc.value = line.description || '';
      desc.addEventListener('input', () => { line.description = desc.value; setDirty(true); });

      // The line a race uses when nobody has chosen one for it. One of each, so
      // these are radios shared across every line: picking this one unpicks the
      // line that had it.
      function usual(flag, title, hint) {
        const radio = el('input', {type: 'radio', name: flag, checked: !!line[flag], disabled: !canManageLines});
        radio.addEventListener('change', () => { lines.forEach(l => { l[flag] = l === line; }); changed(); });
        return el('label', {class: 'checkbox-card'}, [radio, el('span', {}, [
          el('strong', {text: title}), el('small', {text: hint})])]);
      }

      const a = endPoint(line.seaward), b = endPoint(line.shore);
      const length = a && b ? distanceText(metres(a, b)) : '—';
      const children = [
        field('Name', name),
        field('Description', desc, 'As the sailing instructions describe it.'),
        el('div', {class: 'ml-ends'}, [endEditor(line, 'seaward'), endEditor(line, 'shore')]),
        el('p', {class: 'small muted', text: 'Length ' + length + '. A finish just past either end still counts by ' +
          'the distance given for it, because a buoy swings and drags. Left blank, an end on a mark counts ' +
          DEFAULT_EXTENSION_M + ' m past it and a fixed point none.'}),
        el('div', {class: 'ml-usual'}, [
          usual('default_start', 'Usual start line',
                'Races start here unless their course names another line: a fixed course in ' +
                'courses.json, a made-up one in Build manual course.'),
          usual('default_finish', 'Usual finish line',
                'Races finish here unless their course names another line. Every course runs from ' +
                'the centre of its start line to the centre of its finish line.')]),
        el('div', {class: 'ml-devices'}, [
          field('Camera', deviceSelect(line, 'camera', data.cameras, 'No camera here')),
          field('Weather station', deviceSelect(line, 'weather_station', data.weather_stations, 'No weather station here')),
        ]),
      ];
      if (line.sailed) {
        children.push(el('p', {class: 'small ml-note', text:
          'Already used by ' + line.sailed + ' race' + (line.sailed === 1 ? '' : 's') + '. You can move its ends — ' +
          'those races keep the old position — but not swap an end for a different mark. Add a new line for a new layout.'}));
      }
      if (canManageLines) {
        children.push(el('button', {type: 'button', class: 'small danger', disabled: !!line.sailed,
          text: 'Delete this line', on: {click: () => {
            if (!window.confirm('Delete ' + (line.name || 'this line') + '?')) return;
            lines.splice(selected, 1);
            selected = Math.max(0, selected - 1);
            changed(); render();
          }}}));
      }
      children.forEach(c => form.append(c));
    }

    function render() { renderList(); renderForm(); draw(); }

    function mapCentre(which) {
      const c = map.getCenter();
      const off = which === 'shore' ? 0.0015 : -0.0015;
      return [c.lat + off, c.lng + off];
    }

    function zoomTo(i) {
      const line = lines[i];
      const pts = [endPoint(line.seaward), endPoint(line.shore)].filter(Boolean);
      if (pts.length === 2) map.fitBounds(L.latLngBounds(pts).pad(0.6), {maxZoom: 17});
      else if (pts.length === 1) map.setView(pts[0], 16);
    }

    if (addBtn) addBtn.addEventListener('click', () => {
      const a = mapCentre('seaward'), b = mapCentre('shore');
      lines.push({key: '', name: 'New line', description: '',
                  seaward: {lat: a[0], lon: a[1], label: ''}, shore: {lat: b[0], lon: b[1], label: ''},
                  default_start: false, default_finish: false, camera: '', weather_station: '', sailed: 0});
      selected = lines.length - 1;
      changed(); render();
      setStatus('linesStatus', 'Drag the two ends into place, or pick a mark for either end.');
    });

    if (saveBtn) saveBtn.addEventListener('click', async () => {
      saveBtn.disabled = true;
      setStatus('linesStatus', 'Saving…');
      const res = await fetch('/admin/lines/save', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({lines: lines.map(l => {
          const copy = Object.assign({}, l);
          delete copy.sailed;
          return copy;
        })}),
      });
      let body = {};
      try { body = await res.json(); } catch (e) { /* not JSON */ }
      if (!res.ok || !body.ok) {
        saveBtn.disabled = false;
        setStatus('linesStatus', body.message || 'Could not save the lines.', true);
        return;
      }
      data = Object.assign(data, body.data || {});
      reset();
      setStatus('linesStatus', body.message || 'Saved.');
    });
    if (discardBtn) discardBtn.addEventListener('click', () => { reset(); setStatus('linesStatus', 'Changes discarded.'); });
    window.addEventListener('beforeunload', ev => { if (dirty) { ev.preventDefault(); ev.returnValue = ''; } });

    reset();
    return {
      // Open on the lines, not on every mark in the bay: the marks spread over
      // twenty miles and the lines over one, so fitting both hid the lines
      // under the mark labels.
      refit: function () {
        if (fitted) return;
        fitted = true;
        const pts = [];
        lines.forEach(l => { [l.seaward, l.shore].forEach(e => { const p = endPoint(e); if (p) pts.push(p); }); });
        if (pts.length >= 2) map.fitBounds(L.latLngBounds(pts).pad(0.35), {maxZoom: 16});
        else fit(map, allMarkPoints());
      },
      marksChanged: function () { drawMarks(); draw(); },
    };
  })();

  showTab(location.hash === '#lines' ? 'tab-lines' : 'tab-marks');
  void marksView;
})();
