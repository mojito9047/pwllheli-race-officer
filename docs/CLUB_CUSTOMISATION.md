# Setting the app up for another club

The app was written for Pwllheli Sailing Club, and Pwllheli's marks, line, name and
logos are its defaults. Everything that belongs to a club rather than to the
software can be replaced. This guide is the list, in the order a new club needs it.

The software keeps its own name, **Pwllheli Race Officer**, in every footer and in the
copyright line, wherever it runs. That is the program's name, like the name of any
other application, not a claim about which club is using it.

## 1. The club's water: three files in `data/`

These describe where the club races. Replace all three; nothing else needs editing.

A complete worked example for Liverpool Yacht Club is in `club_configs/liverpool_yc` in
the [repository](https://github.com/mojito9047/pwllheli-race-officer/tree/master/club_configs)
(it is not in the release download).

### `marks.json`: the marks

One entry per mark, keyed by the code the club uses on its course boards (`O`, `4`,
`PLK`, `G11`…):

```json
"PLK": {
  "name": "Pluckington",
  "lat": 53.3838333333,
  "lon": -2.9926666667,
  "lat_text": "53° 23.03'N",
  "lon_text": "002° 59.56'W",
  "buoy": "Yellow special",
  "notes": ""
}
```

- **`buoy` and `top_mark` are what the 3D race view and the 3D films draw.** They know a barrel, can, cone,
  "West cardinal" (or north, east, south) and "red and white striped"; a colour; and a ball
  ("Yellow Spherical") or an `X` on top. Anything else is a can in the colour named.
  A mark named as an outfall is drawn as one. The shapes are in `static/mark_shapes.js`.
- **The name is what the race office hears.** A course announced on the VHF says each
  lettered mark by its name ("Pluckington to port"); a numbered mark is "mark four".
  A mark whose name is only its code again is announced as "mark G11".
- **Compound marks** (several rocks rounded as one) and **waypoints** (a point that
  bends a leg round a headland without being rounded) are described in
  [COMPOUND_MARKS.md](COMPOUND_MARKS.md) and [WAYPOINTS.md](WAYPOINTS.md).
- Marks can also be added, moved and re-measured from the **Marks & lines** page once the app
  is running, and a mark's position can be set from a phone alongside it.

### `courses.json`: fixed courses

The club's course card, each course a list of marks with a rounding side, and the
wind band it is set for. A fixed course is sailed on the club's usual start and
finish lines unless it names its own — `"start_line": "<key>"` and
`"finish_line": "<key>"`, keys from `start_finish.json` — and a race on it cannot
choose others. A club that sets every course on the day can leave the list
empty: every race is then a **made-up course**, built on the race page or suggested
by the Virtual Race Officer for the wind and the time available.

### `start_finish.json`: the lines

Lay the lines out on **Marks & lines → Start & finish lines** and save; the app
writes this file. What it writes:

```json
"lines": [{
  "key": "lyc",
  "name": "LYC line - Brunswick lock house transit",
  "description": "The usual start and finish line ...",
  "seaward": {"mark": "PLK", "label": "Pluckington (PLK)"},
  "shore": {"lat": 53.3870418, "lon": -2.9843753,
            "label": "Brunswick lock house flagstaff", "short_label": "Lock house"},
  "seaward_extension_m": 100,
  "default_start": true, "default_finish": true,
  "camera": "camera", "weather_station": "station"
}],
"cameras": [{"key": "camera", "name": "Club camera"}],
"weather_stations": [{"key": "station", "name": "Club weather station"}]
```

- Each end is a **mark** (it follows the mark when it is re-measured) or a
  **point** with its own `lat`/`lon`, which keeps a `position_history` when it is
  moved, so races already sailed are drawn and scored against where it was.
- `default_start` / `default_finish` mark the club's usual lines; exactly one of
  each. Every course runs from the centre of its start line to the centre of its
  finish line. A fixed course names its own lines, and a course made up on the
  race sheet chooses them there.
- `camera` and `weather_station` name the device at that line. A race starting or
  finishing on a line with no camera gets no clip for it. There is one of each
  today; the lists exist so a second can be sited at another line later.
- `seaward_extension_m` and `shore_extension_m` are how far past each end a finish
  crossing still counts, so a boat that passes inside a buoy that has swung is still
  finished. Left out, an end on a mark gets 150 m and an end on a fixed point none —
  so a line laid between two buoys is extended at both ends.

**Files written before the editor** describe the same thing as a `start_line`
block, a `finish_lines` list and a `bridge_window` block. They are read exactly as
they always were — a start line that is the default finish line end for end (to
25 m) becomes one line used for both — and the first save from the editor rewrites
them in the shape above. Everything else in the file (VHF channel, time limits,
notes) is kept.

## 2. Settings → Club name and branding

The first section after **Users**. Changes here show everywhere at once.

- **Club name** (in full): on the public pages, the 3D replay films and published
  results.
- **Name before "Race Officer"**: the word at the top of the race office's pages and
  on every browser tab. "Liverpool" makes it *Liverpool Race Officer*.
- **Club logo**: the side menu of the race office's pages, the public pages, the
  top-left of public videos and the live image, the start photo, the film's title
  card and published results. Upload the **colour** version, because it is shown on
  light pages as well as over the camera picture. Until one is uploaded the bundled
  Pwllheli burgee is used.
- **Public page header**: a banner across the top of the public pages and the bar
  TV, about 820 × 74 pixels. Without one the club logo is shown beside the club name.
  (Pwllheli's burgee and name in Welsh and English are shown only while the club name
  is still Pwllheli Sailing Club.) An uploaded banner stands on a white header, a logo
  and name on dark blue.
- **Sponsor logos**: rotated one at a time on public videos and the live image, all
  shown together on published results.

## 3. Settings → Web server: the public address

The address competitors use, such as `https://race.yourclub.org`. It is not only for
links: the 3D replay render machine and the live-stream relay read the club's logos
from it, and without it the films come out with no logos at all. See
[REMOTE_ACCESS_CLOUDFLARE.md](REMOTE_ACCESS_CLOUDFLARE.md) for publishing the app
through a Cloudflare Tunnel.

## 4. Settings → Cloud storage (Cloudflare R2)

One public bucket holds everything the club publishes: public video copies, the live
image, start photos, 3D films and published results. **Off-site backup** uses the
same account and keys with a second, private bucket. Both are covered in
[SETTINGS_AND_ADMIN.md](SETTINGS_AND_ADMIN.md).

## 5. Boats and ratings

- **Settings → Rating lookup sources**: the IRC listing is the RORC's national one;
  the YTC listing is a Google Sheet. Check the club's boats are in them, or point
  them at the club's own.
- **Boats**: import from those listings, or add boats by hand. The 3D views draw each boat
  at its *Hull length*, which the listings fill in; 10.5 m where there is none.
- **Settings → Polars**: the speed files course recommendation and leg analysis use.
  The bundled set covers common designs; add the club's own.

## 6. The hut: horn, wind, camera and power

All in Settings, and all specific to the club's own kit:

- **Horn settings & Test**: the serial port of the horn relay and the hut's audio.
- **Weather Station**: the address of the club's station, or manual wind.
- **Video Recording**: the camera's RTSP address and its zoom presets. The start
  photo uses the same camera login.
- **The start line drawn on videos and the start photo** finds the seaward buoy by
  colour and draws from a fixed point in the camera's picture. Both are set for
  Pwllheli's camera in `data/startline_config.json`, and a club drawing its line
  needs its own (see [VIDEO_RECORDING.md](VIDEO_RECORDING.md)). The option is off by
  default.
- **Hut power** is only for a hut on Victron solar kit.

## 7. GPS tracking, the relay and the live stream

- **GPS tracking** needs a Traccar server for bought trackers, or a tracker gateway for
  the club's own ([TRACKING.md](TRACKING.md), [TRACKERS.md](TRACKERS.md)).
- **The relay** (`deploy/live_stream`) is the one machine competitors reach the club
  through, and carries the live camera stream and Traccar. Pwllheli's copy names
  Pwllheli's hostnames; a club building its own sets its own in the Caddyfile and
  its `MANIFEST_URL` to its own public address. The
  [relay guide](../deploy/live_stream/README.md) walks through it.

## 8. 3D replay films

The render machine ([its guide](../deploy/render_machine/README.md)) needs the same
bucket as **Cloud storage**, and its own Mapbox token. It needs nothing about the
club's water: each job names where the race was, and the render machine fetches the
land and the satellite picture for that area itself. A club whose hut has no public
address can name its logo list on the render machine with `MANIFEST_URL`; otherwise
the films carry no logos. There is no built-in club.

## Still Pwllheli's

What a new club will still see, and why:

- **The software's name** in the footers, by design.
- **The guides** (the PDFs and much of this documentation) describe Pwllheli's water,
  marks and kit as their worked example.
- **The mark picker's order** puts Pwllheli's lettered marks (O, F, C, E, T, M, Y, A)
  straight after the numbers. Any other lettered marks follow, in code order.
- **The bundled burgee**, until the club's own are uploaded.

## A checklist

1. `data/marks.json`, `data/courses.json` and `data/start_finish.json` for the club's water.
2. Settings → Club name and branding: name, the word before "Race Officer", the colour logo, a header banner if wanted.
3. Settings → Web server: the public address.
4. Settings → Cloud storage: the public bucket. Then Off-site backup: the private one.
5. Rating listings, boats and polars.
6. Horn, weather station and camera.
7. Optional: GPS tracking, the relay, the render machine.
