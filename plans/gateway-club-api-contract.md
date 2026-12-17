# Club API contract, version 1: gateway and Race Officer

**Status: a proposal, 15 December 2026.** Written by the Race Officer chat from
both codebases and checked against each by a reviewer. It is for the tracker
chat to argue with. The agreed version becomes the contract document in the
tracker repository, with example payloads that Race Officer copies as test
fixtures (`plans/isora-tracker-integration.md`, section 3). Until then this
file is the working copy. Nothing in it is built.

**Since 16 December 2026 slice 1 is built on both sides.** For what is built,
the tracker repository's `docs/CLUB-API.md` and its example replies are the
contract, and they differ from this proposal in small ways listed in section 10
of the integration plan. This file stands for the slices not yet built:
positions pulled, courses from the race, commands.

It was drafted against the tracker repository as it stood that evening. Where
it disagrees with that repository's `docs/PROTOCOL.md` on claims, PROTOCOL.md
is right.

`T:` is `C:\Users\pdunlop\Projects\ISORA Tracker`, `RO:` is `C:\Users\pdunlop\Projects\pwllheli_ro_mvp_v0_129`. **NEW** = the gateway does not keep it today and must. **FIRMWARE** = needs new tracker firmware. Line numbers are those of 15 December 2026.

## 1. Scope and rules

- **Direction.** Race Officer (RO) always calls; the gateway never calls RO under this contract. Today's push to `/api/track/ingest` is outside it and may run beside the pull.
- **Transport.** `https://<gateway>/club/v1/...`, JSON, UTF-8. Plain `http` only when the API listens on 127.0.0.1 or ::1; RO refuses an `http` address whose host is not 127.0.0.1, ::1 or `localhost`.
- **Process.** The API is its own process on its own SQLite connection, standard library only. It writes only rows the UDP listener picks up at the next datagram (`T:server/isora_gateway/gateway.py:725-789`). GETs never write; rate limits and long-poll slots are kept in memory. For a write it builds any course blob first, holds the write lock for one short transaction, and answers 503 after a 2 s busy wait: the listener waits 15 s for the lock but a tracker only 6 s for its reply.
- **Auth.** `Authorization: Bearer <club token>` (stored hashed) resolves to one club. Every call except `GET /` also carries `X-Installation-Id` (section 6).
- **Tenancy.** Holding is a list of (unit, club, from, to), even while it is configuration. A unit the caller does not hold answers 404. Data is shown only where its own time falls in the caller's holding. `race_ref` and `group` are null wherever a course number belongs to another club's race. When a holding ends the gateway cancels that club's queued commands, clears its identify and gives the unit the next holder's parking course. A club's unit is never left on the gateway's default course: today an unassigned unit falls back to it (`T:store.py:749-752`, `T:gateway.py:200-209`), so each unit is given its club's parking course at enrolment (NEW).
- **Versions.** `v1` changes only on a breaking change; `contract` in `GET /` is `1.<minor>`, and minors only add.
- **Times.** UTC, ISO 8601 with `Z`; claim times carry milliseconds; fix rows use whole epoch seconds. Every reply has `now_utc`. Each `*_age_s` is measured at reply time and floored at 0.
- **Ids.** A unit is its `unique_id`, restricted to `[A-Za-z0-9_-]{1,32}` (today any non-empty string, `T:config.py:390-406`). The unit number, key and server address never appear. `race_ref` is RO's string `[A-Za-z0-9_-]{1,40}` (`race-<races.id>`, `RO:scripts/export_races_for_trackers.py:538`). `group` is 1 to 8 characters. Course numbers are the gateway's.
- **Errors.** `{"error":{"code","message","fields":[{"path","problem"}]}}`.

| HTTP | code | Meaning |
|---|---|---|
| 400 | `bad_request` | Not JSON, or a malformed parameter |
| 401 | `unauthorized` | No token or an unknown one |
| 404 | `not_found` | Unknown unit, a unit not held, unknown `race_ref`; one body, never 403 |
| 409 | `epoch_changed`, `installation_mismatch` | Sections 4 and 6 |
| 410 | `cursor_expired` | Cursor older than the feed kept; body gives `oldest` |
| 413 | `too_large` | Body over 64 kB |
| 422 | `invalid` | Document or command refused; `fields` lists every problem |
| 429 | `rate_limited` | With `Retry-After` |
| 503 | `busy` | Database locked; with `Retry-After` |

- **Idempotency.** GET, PUT and DELETE are idempotent. Each POST carries `Idempotency-Key`; a repeat within 24 hours returns the first answer.
- **Tolerance.** Both sides ignore unknown fields. `kind` and `method` go as the wire number plus a name; the number rules, and an unknown one is kept and shown.
- **Clock.** RO compares its clock with `now_utc` on each reply, less half the round trip. It warns on the race sheet over 1 s of difference and does not publish over 30 s. The hut clock sets `start_utc`; the tracker's is GPS.

## 2. GET /club/v1/

    {"contract":"1.0","now_utc":"2027-04-10T09:00:00Z","epoch":"9f2c41d07a6e",
     "club":{"id":"pwllheli","name":"Pwllheli Sailing Club"},"installation_bound":true,
     "items":["claim","status","charger"],"commands":[],"course_numbers_left":61200,
     "limits":{"calls_per_min":120,"feed_wait_max_s":25,"feed_batch_max":500,"feed_kept_days":30,
               "identify_max_s":600,"command_expiry_max_s":3600,"start_ahead_max_s":172800,
               "marks_max":32,"code_len_max":3,"groups_max":6}}

All of club, `epoch`, `installation_bound` and `course_numbers_left` are NEW. `marks_max` is `COURSE_MAX_MARKS` (`T:proto.py:170`); `code_len_max` is the builder's check (`T:course_build.py:394`). `items` and `commands` say which slices this gateway has built.

## 3. GET /club/v1/fleet

One object per unit held now. Each group has its own age, because a tracker on satellite refreshes only battery and mode. RO polls it every 60 s while a race is live.

    {"id":"ISORA1","name":"ISORA 1",
     "heard":{"age_s":12,"link":"cell"},
     "state":{"mode":"race","battery_pct":87,"battery_mv":4012,"gps_fix":true,"rsrp_dbm":-97,"lte_mode":7,"plmn":23415,"age_s":12},
     "status":{"firmware":"0.10","unsent":0,"next_mark":3,
               "course_held":{"course_id":413,"revision":1,"race_ref":"race-52","group":"1"},"age_s":340},
     "course_wanted":{"course_id":413,"revision":1,"race_ref":"race-52","group":"1","since_age_s":5400},
     "charger":{"on":false,"charging":false,"changed_age_s":18000},
     "last_fix":{"t_utc":"2027-04-10T10:02:29Z","lat":52.8801234,"lon":-4.3905678,"age_s":14},
     "identify":{"on":false,"until_utc":null}}

| Field | Source |
|---|---|
| `id`, `name` | `Device.unique_id`, `Device.name` (`T:config.py:39-44`) |
| `heard` | `heard.last_heard`, `heard.via_sat` (null = not known) |
| `state` | `status.state`, `soc` (255 = null), `batt_mv`, `flags` bit 2, `rsrp` less 140, `lte_mode`, `plmn`; age from `status.received_at`. The three radio fields are null after a satellite summary, which overwrites them (`T:gateway.py:405-407`) |
| `status` | `status.fw`, `unsent`, `next_mark`, `course_id`, `course_rev`. Age is **NEW** `status.full_at`, the arrival of the last real STATUS. `set_status` replaces the whole row (`T:store.py:392-398`), so `full_at` must be carried across a state from a position message |
| `course_wanted` | The listener's own rule `course_for(unit)` and `courses.revision`; `since_age_s` from `course_assign.since`; `race_ref`, `group` from **NEW** `course_map` |
| `charger` | `status.flags` bits 0 and 1; `changed_age_s` is now less the newest `charger_log.changed_at` (`T:store.py:413`), not `chg_age_s`, which is the age when the STATUS was made |
| `last_fix` | `Store.last_positions()` (`T:store.py:617`), limited to the caller's holding |
| `identify` | `identify.until` |

IMEI and ICCID are left out of version 1: they identify the SIM account, which is the operator's.

**Contract 1.4 (17 December 2026, tracker repository commit 256f84c) reverses this for the IMEI only.** Each unit now carries a top-level `"imei"` between `name` and `heard`: the 15 decimal digits the tracker last reported, or null. A club's own trackers carry the club's own SIMs, and Race Officer matches each tracker to its SIM at Hologram or Monogoto by the modem's IMEI, which until now was typed in by hand. ICCID stays out of the API.

## 4. GET /club/v1/feed?after=&wait=&limit=

    {"epoch":"9f2c41d07a6e","now_utc":"...","items":[...],"next":"9f2c41d07a6e.5160.c41a","more":false}

- **Table (NEW).** `club_feed(seq INTEGER PRIMARY KEY AUTOINCREMENT, unit, type, ref_id, item_time, created_at)`: references only, one fixed-shape row per stored thing, written by whichever process commits the change, in that transaction. The sites are `add_fixes`, `add_event`, `set_status` (`T:store.py:346,373,390`), `command_result` and `command_close` (`:795,803`), and the API's own expiry. The listener learns nothing about clubs and cannot fail while building an item: an error inside that transaction would roll back the fix and the tracker would re-send for ever. The API works out club, `unique_id`, `race_ref`, `group`, `mark_code`, `mark_dist_m` and `conflicts_with` when it reads. The API process prunes at `feed_kept_days`.
- **Cursor.** Opaque: `epoch.seq.check`, where `check` is a short hash of that row. No `after` means from the oldest row kept; `after=tail` means from now.
- **Restore.** A restore must issue a new epoch. Because a copied file carries the old one, the gateway also answers 409 `epoch_changed` when the row at the cursor's `seq` is missing or fails `check`. RO then raises a notice, restarts from the oldest row, and PUTs every live race document again.
- **De-duplication.** Delivery is at least once. Row ids come back with a restored file, so RO keys claims on (unit, course_id, revision, kind, mark_index, t_utc), chargers on (unit, changed_utc, on), commands on (epoch, command_id), and fixes on (unit, time).
- **Storing.** RO commits the items, then the cursor. They cannot share a transaction: fixes go to `data/track_positions.db`, the rest to the main database. A crash between replays items, which the keys absorb.
- **Ordering.** `seq` rises in commit order with gaps. One unit's items come as received, not in time order.
- **Batch.** `limit` 1 to 500, default 200, at most 1 MiB; `more:true` means call again at once.
- **Long-poll.** `wait` 0 to 25 s. One watcher thread polls `PRAGMA data_version` (`T:store.py:322`) four times a second and wakes the waiters; each runs one indexed query. A timeout answers `items:[]` with the same cursor. A new long-poll on a token ends the older one at once with `items:[]`. After an error RO waits 5 s, doubling to 5 minutes.
- **Routing.** Fixes and claims go to the club holding the unit at the item's own time; one position message spanning a change of holder is split by fix time. `status`, `charger`, `course_taken` and `track_complete` route by received time; `command_result` goes to the club that queued it (`commands.club`, NEW).

Every item has `seq`, `type`, `unit`, `received_utc`.

**claim.** One `events` row (`T:store.py:66-82`).

    {"seq":5160,"type":"claim","claim_id":3312,"unit":"ISORA1","kind":3,"kind_name":"finish","method":0,"method_name":"line",
     "mark_index":0,"mark_code":null,"mark_dist_m":null,"course_id":413,"revision":1,"race_ref":"race-52","group":"1",
     "t_utc":"2027-04-10T12:41:07.482Z","lat":52.8853312,"lon":-4.4012207,"sog_kn":6.1,"cog_deg":312.2,"seg_gap_ms":null,
     "start_utc":"2027-04-10T10:05:00Z","start_signalled_utc":"2027-04-10T10:05:00.310Z","link":"cell",
     "received_utc":"2027-04-10T12:41:09Z","conflicts_with":[]}

- `kind`: 1 `start`, 2 `mark`, 3 `finish`, 4 `line` (the finish line crossed from the course side with marks unclaimed; not a finish; `mark_index` is the mark still to round). Kind 4 is in the tracker repository (`dde53bb`; `T:docs/PROTOCOL.md` 5.2) and in no released firmware: at least a minute apart, none within two minutes of the start time.
- `method` (`T:firmware/core/detect.h:173-183`): 0 `line`, 2 `gate`, 4 `via` are worked out between two fixes; 1 `radius` is the fix inside the radius; 3 `depart` is the fix of closest approach; 5 `inferred` (mark only: not seen rounded, the next mark was; time and place of closest approach); 6 `early` (start only: the line crossed up to 30 s before the start time, `T:firmware/core/detect.c:437-438`; not a start).
- `claim_id` is `events.id`, meaningful within one epoch only. `link` is the link last seen, null when not known (`T:gateway.py:437`).
- **Tie to a race.** `course_id` and `revision` are the tracker's. `race_ref`, `group`, `start_utc` and `start_signalled_utc` come from **NEW** `course_map(course_id, club, race_ref, grp, start_utc, signalled_utc, state)`; all null for a course no race document made. Whether a claim counts is RO's judgement from its own record of numbers (section 8).
- `mark_code` and `mark_dist_m` (metres from the claim's position to that mark, kinds 2 and 4) are **NEW** and need a **course history** table: `courses` keeps one revision per number (`T:store.py:689`). For method 5 the distance is the closest approach, so the firmware need send nothing more.
- `seg_gap_ms` (the time between the two fixes a claim was worked out between) is **FIRMWARE**: EVENT is 23 bytes with no such field (`T:proto.py:70`); a longer EVENT is already accepted (`:749`). Null until then; RO measures the gap from the track it pulls.
- **Repeats and conflicts.** An identical claim is never stored twice (`UNIQUE`, `T:store.py:81`). A claim for the same unit, course number, kind and mark index with another time is a new item whose `conflicts_with` lists the earlier ids only, so the answer never changes. Kind 4 and method 6 repeat by design and never conflict.

**status.** One per STATUS stored (an older one than that held is not stored, `T:gateway.py:452-454`), and for a state on a position message only when mode, battery percent or link changed. `full:false` carries only `mode`, `battery_*`, `gps_fix` and `link`.

    {"seq":5141,"type":"status","unit":"ISORA1","full":true,"t_utc":"2027-04-10T10:02:30Z","received_utc":"2027-04-10T10:02:31Z","link":"cell",
     "mode":"race","battery_pct":87,"battery_mv":4012,"gps_fix":true,"firmware":"0.10","rsrp_dbm":-97,"lte_mode":7,"plmn":23415,
     "unsent":6,"course_held":{"course_id":413,"revision":1},"next_mark":3,"charger":{"on":false,"charging":false}}

**charger.** One `charger_log` row (`T:store.py:104-115`); `missed` is `seq_step` less 1.

    {"seq":5142,"type":"charger","unit":"ISORA2","id":77,"on":true,"changed_utc":"2027-04-10T17:20:11Z","off_for_s":41.3,"charging":true,"battery_pct":64,"missed":0,"received_utc":"2027-04-10T17:20:12Z"}

**course_taken (NEW).** Written the first time a message from the unit names the wanted number and revision (a STATUS or an EVENT). Sending COURSE_DATA proves nothing. `taken_utc` is that message's own time. A course is fetched on phone signal only (`T:firmware/app/src/uplink.c:725`), and the tracker reports about 3 s after taking one (`:737`).

    {"seq":5150,"type":"course_taken","unit":"ISORA1","course_id":413,"revision":1,"race_ref":"race-52","group":"1","taken_utc":"2027-04-10T10:31:00Z","seen_in":"status","link":"cell","received_utc":"2027-04-10T10:31:02Z"}

**track_complete (NEW).** STATUS is built before the track upload in the same pass with `unsent = store_log_unsent()` (`T:firmware/app/src/uplink.c:538,714-716`), so it is rarely 0. The item is written when a STATUS reports `unsent` of 64 or less and either the previous one reported more, or the unit has made a finish claim since the last such item. `through_utc` is that STATUS's time. STATUS goes on phone signal only, so this never comes on satellite.

    {"seq":5200,"type":"track_complete","unit":"ISORA1","through_utc":"2027-04-10T12:52:00Z","unsent":5,"course_id":413,"race_ref":"race-52","group":"1","received_utc":"2027-04-10T12:52:01Z"}

**command_result.** One per change of a `commands` row (`T:store.py:129-141`) to `done`, `no_reply`, `cancelled` or `expired` (NEW). An answer after `no_reply` is still stored (`T:store.py:808-809`), so a `no_reply` may be followed by a `done`; the later one rules. `output` is at most 1,024 bytes, escape codes removed, and the `unit` and `server` lines of `trk status` (`T:firmware/app/src/shell_cmds.c:57-58`) stripped.

    {"seq":5300,"type":"command_result","unit":"ISORA1","command_id":"k91","command":"status","state":"done","rc":0,"refused":false,"cut":false,"output":"firmware 0.10 ...","queued_utc":"2027-04-10T09:10:00Z","sent_utc":"2027-04-10T09:10:21Z","done_utc":"2027-04-10T09:10:22Z","received_utc":"2027-04-10T09:10:22Z"}

**fix.** One item per position message: the fixes newly stored and plausible (`fixes.valid` = 1), at most 106, read from `fixes` (`T:store.py:39-55`) by reference. Extra trailing columns are ignored; null means not known. No battery here: RO must read battery from `status`, not from the newest fix as now (`RO:core/track.py:4850`).

    {"seq":5140,"type":"fix","unit":"ISORA1","link":"cell","received_utc":"2027-04-10T10:02:31Z",
     "cols":["t","lat","lon","sog_kn","cog_deg","alt_m","hdop","sats"],"fixes":[[1807351349,52.8801234,-4.3905678,6.42,231.3,2,0.9,14]]}

**History.** `GET /club/v1/units/{id}/fixes?from=&to=&limit=` returns the same `cols` and `fixes`, oldest first, with `more`. `GET /club/v1/claims?from=&to=&unit=` returns claim items from `events`. Both cover only the periods the club held the unit. On 410 RO back-fills both, then restarts at `oldest`.

## 5. POST /club/v1/units/{id}/identify

Body `{"on":true,"for_s":120}`; `for_s` is 1 to `identify_max_s`, required when `on` is true. Writes `identify` (`Store.set_identify`, `T:store.py:764`).

    {"id":"ISORA1","on":true,"until_utc":"2027-04-10T09:07:00Z","heard_age_s":12,"link":"cell","expect_within_s":300}

The flag rides only on an acknowledgement sent while now is before `until` (`T:gateway.py:690-693`). So `until` is now plus `expect_within_s` plus `for_s`, where `expect_within_s` is the unit's sending interval (30 racing, 300 standby, 600 on satellite, or the course's settings). The light may therefore run for up to both together, never longer.

## 6. The race document

### PUT /club/v1/races/{race_ref}/course

    {"name":"Race 3","reason":"shortened","end_utc":"2027-04-10T16:00:00Z","force":false,
     "starts":[{"group":"1","start_utc":"2027-04-10T10:05:00Z","signalled_utc":"2027-04-10T10:05:00.310Z","units":["ISORA1"]},
               {"group":"2","start_utc":null,"signalled_utc":null,"units":["ISORA2"]}],
     "start_line":{"a":[52.8851,-4.4010],"b":[52.8822,-4.3961]},"finish_line":{"a":[52.8851,-4.4010],"b":[52.8820,-4.3957]},
     "marks":[{"code":"T","name":"Tudwal","lat":52.8012,"lon":-4.4701,"rounding":"port","radius_m":50,"gate_reach_m":750,"wrong_side_m":50}]}

| Field | Where RO gets it |
|---|---|
| `X-Installation-Id` | NEW in RO: made once per installation, kept out of backups. The gateway binds the club to the first it sees. From any other, every call but `GET /` answers 409 `installation_mismatch` and takes no long-poll slot, so a hut backup opened on a development PC can neither park a race nor starve the hut. Rebinding (a replaced hut PC) is the operator's action |
| `reason` | `set`, `corrected`, `postponed`, `recalled`, `resumed`, `shortened`, `unshortened`. For the log and the history |
| `starts[].group`, `start_utc` | `classconfig.race_start_schedule(race)` `index` and `dt`, local time converted to UTC (`RO:core/classconfig.py:570-596`). `group` is a position in the start plan, so RO warns before a start-plan edit on a published race. `start_utc` is null exactly when `races.postponed_at` is set and `postponement_ends_at` is empty; the schedule still returns the old times then, so the builder forces null |
| `starts[].signalled_utc` | NEW in RO: taken immediately before `fire_horn` is called, in milliseconds. Today's log is written after the blast, in whole seconds (`RO:core/startsequence.py:354-358`). For a combined signal it is the time of the one that sounded. Null when the app made no signal; null after `start_utc` is not an error |
| `starts[].units` | Each entry's tracker now, from `tracker_assigned_for_entry` (`RO:core/track.py:2529`), and its trial tracker (`entries.trial_tracker_unique_id`, `:2551-2566`), where either is a gateway tracker (`gateway_tracker_ids`, `:2308`). Not `effective_tracker_for_entry`, which falls back to the last device seen (`:2526`) and so names a moved unit twice. Listed whatever the entry's status: a retired boat stays tracked |
| `end_utc` | NEW per-race setting: the time limit plus a margin, set once and changed only by a race officer's action. Each change costs a revision and never reaches a boat on satellite, which drops to standby at the old end (`T:firmware/core/policy.c:297-298`) |
| `start_line`, `finish_line` | Both as detection should use them, `b` the seaward end; the gateway extends nothing. The finish is already extended (`race_finish_line_for_detection`, `RO:core/track.py:830-846`). The start line is not (`race_start_line_points`, `:707-710`): extending it by `lines.end_extension_m` (`RO:core/lines.py:441`) is NEW in RO |
| `marks` | `track.course_rounding_sequence(race)` less its last element (`RO:core/track.py:2968`) through `course_marks()` (`RO:scripts/export_races_for_trackers.py:242-269`). `rounding` is `port`, `starboard` or `via`; `wrong_side_m` is absent for `via`; a mark with no hand goes as `port` with `gate_reach_m` 0 and `wrong_side_m` 0. The API strips `name` before the builder, which rejects unknown keys (`T:course_build.py:386-387`) |

RO publishes from 24 hours before the first warning, never while `course_set` is 0 or a course point has no position (the sequence silently drops such a mark), and never a pursuit race. The gateway refuses a `start_utc` beyond `start_ahead_max_s`. Zones and timings are the operator's.

**What the gateway decides, per group**

| Change since the document last accepted | Result |
|---|---|
| First document, a PUT after a DELETE, or `start_utc` differs in any way | **New course number**, revision 0 |
| `end_utc`, a line, or mark positions and figures differ; or the mark list equals the old one over the shorter of the two (a shortening or its undoing) | **New revision**: the tracker keeps started, next mark and finished (`T:firmware/app/src/main.c:192-200`) |
| Marks added, removed or reordered otherwise | Before the start, a new number. After it, 422 unless `force` is true; RO asks the race officer first (`T:server/README.md:744-747`) |
| Only `units`, `name`, `reason` or `signalled_utc` differ | Neither; assignments follow `units` |
| Nothing differs | `unchanged` |

Revisions are 0 to 255. At 255 the PUT is refused with 422; the gateway never rolls to a new number mid-race by itself.

**Allocator (NEW).** The next number is above the highest of its own counter, every `courses.course_id`, every `events.course_id` and every `status.course_id`, which also covers numbers the operator picked by hand. A new epoch moves the counter on by 1,024, because a tracker compares only number and revision (`T:firmware/app/src/uplink.c:586-587`) and would keep an old course under a re-issued number. A number may be reused once no unit reports holding it, it is in no live race and its last claim is over 400 days old. Superseded courses leave `courses` for the history table, so the listener does not reload them.

**Held.** `start_utc:null` gives a hold course under a new number: no lines, no marks, `start_time` the time of the PUT, `end_time` six hours on. The tracker runs at race rates (`T:firmware/core/policy.c:295-299`) with nothing to claim, and drops to standby at the end. **Parked** is one course per club: no lines, no marks, start time 0, so standby. Both are built directly with `proto.Course` and `course_encode` (`T:proto.py:888-897`), because the course builder requires a start time and both lines (`T:course_build.py:331-348`). Parking cannot be "no course": number 0 in an acknowledgement means keep what you hold. No firmware change; to be proved on the simulator.

**What RO sends**

| In Race Officer | RO sends |
|---|---|
| Course and start time set | PUT, `set` |
| Postponement (`postponed_at`, `RO:core/raceadmin.py:968`); it is refused once the first start has passed (`:954-965`), so it covers every group | PUT, every `start_utc` null |
| AP over A | DELETE, `reason=abandoned` |
| Resume (`start_time` rewritten, `RO:core/raceadmin.py:1062`) | PUT with the new times at once, though the flag is still up. The gun is at least 7.5 minutes off for AP (`RO:core/racesignals.py:36`); AP over H has no floor. Each change of the lowering time is a further PUT and number |
| General recall (NEW in RO) | PUT with that group null, then with its new time |
| Shortening (`RO:core/raceadmin.py:843`), un-shortening (`:1106`), a mark or line corrected | PUT. A tracker finished on the short course stays finished; the reply names it |
| Abandonment (NEW in RO), or the race over: it has entries and none is RACING (`race_has_finished_for_sequence`, `RO:core/races.py:228`; not `race_ended_dt`, which is not None for a race with no entries) | DELETE |

**Reply (200)**

    {"race_ref":"race-52","doc_hash":"sha256:5e1f...","groups":[
      {"group":"1","state":"armed","course_id":413,"revision":1,"change":"new_revision","in_force_from_utc":"2027-04-10T11:20:04Z",
       "start_utc":"2027-04-10T10:05:00Z",
       "units":[{"id":"ISORA1","taken":false,"holds":{"course_id":413,"revision":0},"link":"cell","heard_age_s":12,"taken_from":null}],
       "warnings":[]},
      {"group":"2","state":"held","course_id":415,"revision":0,"change":"new_number","in_force_from_utc":"2027-04-10T11:20:04Z","start_utc":null,
       "units":[{"id":"ISORA2","taken":false,"holds":{"course_id":414,"revision":0},"link":"sat","heard_age_s":410,"taken_from":null}],
       "warnings":["ISORA2 is on satellite and cannot take a course until it has phone signal"]}],
     "warnings":[]}

Warnings also name a unit added after its group's start, a unit whose `next_mark` is above 0 when a start time moves, and a parked unit that will hear of the course only at its next send, up to 300 s. RO keeps every (group, number, revision, `in_force_from_utc`). A unit named in two groups is refused. The latest PUT naming a unit takes it, and `taken_from` says from which race.

**GET** returns the document last accepted, the reply refreshed, and `history:[{group, course_id, revision, in_force_from_utc, reason}]`, so RO can rebuild its record. **DELETE** `?reason=over|abandoned` parks only the units whose wanted course is still this race's, and answers `{"race_ref","parked":["ISORA1"],"moved":[{"id":"ISORA2","race_ref":"race-53"}]}`; a repeat answers the same.

## 7. POST /club/v1/units/{id}/command

Body `{"command":"status","expires_in_s":600}`; `command` is one name from `GET /`, and RO never sends text. Version 1: `status`, `restart`, `link_auto`, `link_cell`, `light_auto`, `light_day`, `light_night` (`T:docs/COMMANDS.md:14-22`). `restart` and `link_*` are refused with 422 while the unit's mode is race: `link_cell` would pull an offshore boat off satellite. Reply 202:

    {"command_id":"k91","state":"queued","expires_utc":"2027-04-10T09:20:00Z"}

Source: `commands` plus NEW `club` and `expires_at`. The queue is one per unit, shared with the operator, so a club's command may wait behind the operator's. Expiry applies only to a command still `queued` and is done by the API process: the listener looks only when that unit sends (`T:gateway.py:527-544`), and a command already handed over must end as `done` or `no_reply`, since the tracker may have run it. Commands are fetched on phone signal only.

## 8. What each side does with each item

| Item | Gateway | Race Officer |
|---|---|---|
| `fix` | Reference row with the fixes | Store with `insert_positions(..., accept_late=True)` (`RO:core/track.py:1641`; the default drops late fixes), protocol `isora`, one item per commit, since that database's writer shuts out readers. Then `run_finish_detection(only_devices=...)` only when the newest fix is under 300 s old |
| `status` | With the status row | Latest per unit with each age; battery from here; a unit unheard for three sending intervals is shown "tracker silent since HH:MM, no claim to be expected" |
| `charger` | With the log row | Keep; show on the Trackers page |
| `course_taken` | Once per unit, number and revision | "Holds the current course"; taken after `start_utc` is a reason for doubt, and no claims then reads "no claim expected" |
| `claim`, start | Never drop; flag conflicts | Keep in NEW `tracker_events` to the millisecond; show against `start_signalled_utc`; method 6 is shown as early and is neither a start nor a conflict |
| `claim`, mark | Add `mark_code`, `mark_dist_m` | Keep and show |
| `claim`, finish | As above | Below |
| Kind 4, or an unknown kind or method | Pass through | Keep and show the number; record nothing |
| `track_complete` | On the STATUS that shows it | Run the check of step 4 again |
| `command_result` | With the answer, close or expiry | Queued, answered, refused, no reply or expired; a later `done` replaces `no_reply` |

**A finish claim becomes a finish** as follows.
1. **Entry.** The entry in `race_ref` whose assigned tracker is this unit now. RO holds only the present assignment (`trackers.boat_id`); a dated history is NEW, and until it exists a claim from a unit reassigned since is evidence only. A claim from an entry's trial tracker is never recorded: it is shown beside the finish with the difference.
2. **Counts?** Yes if its course number is one RO was given for that entry's group and in force at `t_utc`. An older revision is a reason for doubt ("claimed on revision N; revision N+1 (reason) was issued at HH:MM:SS and not yet taken"), not an exclusion: a tracker on satellite cannot take a revision. Another number is "claimed on an old course", evidence only.
3. **Record.** Only for an entry that is RACING, or FINISHED from another source; for RET, DNF, DNS or OCS the claim is kept and shown ("claimed a finish at HH:MM:SS; entry is RET"). `record_gps_finish` (`RO:core/track.py:2830`) is an unconditional UPDATE, so the guard is NEW. The source is `tracker` (NEW value); the time is truncated to the second as every RO time is, with the millisecond in `tracker_events`. It replaces `gps-auto` and `gps-confirmed` and closes a pending proposal. Against `manual-now`, `manual` or `race-log-event-*` it does **not** replace the finish: a time the race officer pressed or typed stands, and the claim is shown beside it with the difference (decided by the owner, 15 December 2026). A difference beyond the tolerance is a reason for doubt on that entry, like any other. The horn sounds only if the claim arrives within 300 s of `t_utc` (`GPS_FINISH_HORN_MAX_LATE_S`, `:3431`). After NEW `races.results_confirmed_at`, or a `published_results` row later than the race, no claim alters an entry: it is kept and a notice raised.
4. **Doubts** (NEW, per entry; the result is highlighted while any stands):
   - a mark claim by this unit on this number has method 5 (name `mark_code` and `mark_dist_m`);
   - RO's own working, by `boat_course_progress` (`RO:core/track.py:3293`) called directly over the track to `t_utc` + 120 s, gives none or differs beyond the tolerance on unrounded values. `run_finish_detection` cannot be used, as it looks only at RACING entries;
   - a gap: `seg_gap_ms` over 10,000, or while null, the fixes either side of `t_utc` more than 60 s apart (`MARK_SEGMENT_MAX_GAP_S`, `:509`) or not yet received;
   - the next mark was moved on by hand (`entry_next_mark_override`, `:3835`);
   - an older revision, a course taken after the start, a hand time differing beyond the tolerance, `conflicts_with` not empty, or an unknown method.

## 9. Build slices

| Slice | Gateway builds | RO builds | Each tests alone with |
|---|---|---|---|
| 1. Health, feed, identify | `GET /`, `/fleet`, `/feed` with `claim`, `status`, `charger`; identify; token, holdings, installation binding; `club_feed`, epoch, cursor check; `full_at`; isolation test. `race_ref`, `group`, `mark_code`, `mark_dist_m` null | Settings, client worker, cursor store, `tracker_events`, de-duplication keys, clock check, Trackers page, Identify | Gateway: a scripted client. RO: a fake serving these examples, including `epoch_changed` |
| 2. Positions pulled | `fix`, both history calls, `track_complete` | Fixes into the track store; battery from `status`; silent-unit rule. The push is removed by the operator only after RO reports `fix` items arriving | The simulator sending a backlog; the fake replaying a late batch |
| 3. Course from the race | PUT, GET, DELETE; allocator; course history; `course_map`; hold and parking courses; `course_taken`; claims gain race fields | Document builder and publisher; `signalled_utc`; `end_utc`; extended start line; history of numbers; finish from claim with guards and doubts; `results_confirmed_at` | The simulator through a postponement, a recall, a shortening and an abandonment |
| 4. Commands | `POST command`, `command_result`, expiry | Buttons and states | The simulator answering and not answering |

## 10. Open questions

1. **A claim against a hand finish. DECIDED by the owner, 15 December 2026:** keep the hand time, with the tracker's claim shown. A time the race officer pressed or typed is not replaced by a claim (section 8, step 3).
2. **The tolerance** between a claim and RO's own working or a hand time. Recommendation: 3 s where the fixes around the claim are 5 s apart or less; wider is reported as a gap.
3. **The gap behind a claim (FIRMWARE).** Recommendation: a two-byte field on EVENT, accepted in both lengths.
4. **Kind 4** is built in the tracker repository and in no released firmware. Recommendation: RO offers it as a possible finish only when the boat has no finish claim, and never records it unasked.
5. **Hold and parking courses** are untested, as is a held tracker taking the real course within one 30 s send. Marks and finish do not need a start claim (`T:firmware/core/detect.c:484,507`), so a tracker taking the course after the gun loses only its start claim. Prove on the simulator in slice 3; whether the simulator can take a course mid-voyage was not verified.
6. **One unit in two races the same day.** The latest PUT wins and RO includes a unit in the later race once its earlier entry is no longer RACING. What RO does at the later race's warning when it still is RACING is for the owner.
7. **Whether unsent claims on a tracker survive a change of course number**, and how soon an EVENT is sent after a crossing, are not verified; the second decides whether a horn on a claim is timely.
8. **"Advance to mark N"** is not in the firmware and is left out of version 1.

## Review points not taken

- Gateway B9 as worded (count `until` from the first acknowledgement, or force a long `for_s`): closed instead by adding the wait to `until`, which needs no listener change.
- Gateway A2's parsed fields for `status`: the two lines are stripped instead, which is less to maintain as the firmware's output changes.
- RO B4's automatic move of a unit at the later race's first warning: it takes a tracker off a boat still racing and loses its finish, against decision 5; left to the owner (question 6).
- RO B5's "no `end_utc` step under one hour": replaced by the stricter gateway B2 rule, changed only on a race officer's action.
- RO B1's "unless the owner rules otherwise" as contract text: the contract states one rule and puts the doubt in question 1.

## New work on the gateway side

- [1] Club API process: token to club, holdings as (unit, club, from, to), installation binding and the operator's rebind command, error table, rate limits, in-memory long-poll with one watcher thread.
- [1] `club_feed` reference table written at every commit site, epoch, cursor with `check`, pruning by the API.
- [1] `status.full_at` carried across position-carried states; `unique_id` pattern check; ages floored and limited to the holding.
- [1] `GET /`, `/fleet`, `/feed` (`claim`, `status`, `charger`), identify with the wait added; isolation test.
- [1] A club's parking course given at enrolment; no fall-back to the default course.
- [2] `fix` items split by holder; fixes and claims history calls; `track_complete` with the 64-record rule.
- [3] Allocator with its floor, epoch jump and reuse rule; course history table; `course_map`; superseded courses out of `courses`.
- [3] PUT, GET with `history`, DELETE with `parked` and `moved`; revision rules, `force`, refusal at 255; hold and parking courses built with `course_encode`; `name` stripped.
- [3] `course_taken` with `taken_utc`; claims gain `race_ref`, `group`, `mark_code`, `mark_dist_m`, `start_signalled_utc`.
- [4] Named commands, `commands.club` and `expires_at`, expiry of queued commands by the API, race-mode refusals, output stripping, a feed row at every close.
- FIRMWARE: `seg_gap_ms` on EVENT; kind 4 released.

## New work on the Race Officer side

- [1] Gateway address and token in Settings with the http rule; installation id kept out of backups; client worker with back-off.
- [1] Cursor and epoch store; items then cursor; de-duplication keys; `tracker_events`; clock check; Trackers page columns; Identify.
- [2] Fix items through `insert_positions(accept_late=True)`, one item per commit, detection only on fresh fixes; battery from `status`; silent-unit notice; 410 back-fill; reporting that the pull works before the push is removed.
- [3] Document builder: `tracker_assigned_for_entry` plus trial trackers, null start times during a postponement, extended start line, `rounding` values, refusal to publish without a course or a mark position, publication from 24 hours ahead.
- [3] Publisher on every action in the section 6 table; `signalled_utc` taken before the horn; per-race `end_utc`; general recall and abandonment actions; a warning before a start-plan edit.
- [3] History of numbers with `in_force_from_utc`, rebuilt from GET.
- [3] Finish from claim: status guard, source `tracker`, hand time kept beside it, horn limit, `results_confirmed_at`, the per-entry doubts and their display, the direct `boat_course_progress` check, the dated tracker-assignment history.
- [4] Command buttons with queued, answered, refused, no-reply and expired states.