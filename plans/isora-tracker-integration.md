# Integrating the ISORA tracker into Race Officer: plan

15 December 2026. Investigation only: nothing in either project was changed, run
or contacted. `T:` is `Projects\ISORA Tracker`, `RO:` is this repository.

Work is tagged **[TRACKER]** (firmware, gateway, dock: the "ISORA tracker design"
chat) or **[RO]** (this repository's chat). Neither chat edits the other's
repository. The interface contract in section 3 is what they share.

How it was checked: five readers mapped the code, three designs were merged, and
two reviewers checked the merged plan against the code. Their corrections are
folded in. Not inspected: the live home gateway configuration, the live relay
Caddyfile, and anything at sea or on satellite.

## 1. What exists today

- **Tracker.** Two prototypes, firmware 0.10 in the repository (unit 1 was last
  recorded on 0.8), never at sea (`T:docs/STATUS.md:5`). It sends positions, its
  own start, mark and finish claims, status and identity. It fetches a course
  (marks, lines, one start time, an end time) on phone signal only.
- **Gateway.** Stores everything, forwards positions only. It already posts to
  RO's `POST /api/track/ingest` with `protocol: "isora"`
  (`T:server/isora_gateway/forward.py:217`). Claims, status, charger log,
  commands and courses stay on its command line and a one-password page on the
  home network.
- **No tenancy.** Every fix is queued for every sink
  (`T:server/isora_gateway/store.py:357-360`). Devices and sinks are read from
  one file at start-up. The course number is one global 16-bit value.
- **Race Officer.** Stores pushed fixes and works out finishes itself as
  proposals. It has no start-crossing model, stores no rounding times, and does
  not know `isora` as a tracker family (`RO:core/track.py:158-163`). Commands
  and enrolment go through Traccar.
- **Dock.** Designed and simulated, not built. It reads the gateway's database
  and configuration on the same machine.
- **`course from-api`** on the gateway would fail on RO's real reply (virtual
  START point, warning time instead of start time, no line ends).

## 2. Target architecture

    tracker --UDP, key per unit--> GATEWAY (one, shared, run by the operator)
    Race Officer --HTTPS out, club token--> gateway club API  /club/v1/...
    (phase 1 only: gateway --HTTPS--> RO /api/track/ingest, which exists)

**One shared gateway, not one per club.** A tracker's host, port, unit number and
key can be set only at its console inside the sealed case
(`T:docs/COMMANDS.md:25,37`). With a gateway per club, lending a tracker means
opening the case. With one gateway it is a database row. A gateway per club still
works and stays the fallback, on the same contract.

**Race Officer always calls out.** The hut is outbound-only, the relay gives the
hut 5 s to answer and replaces a busy reply with a holding page
(`RO:deploy/live_stream/Caddyfile:278,287-292`, repository copy). So from phase 2
RO pulls positions, claims and status over one long-poll. A second club then
needs no public address, no relay and no Traccar. The existing push is used in
phase 1 only because it works today.

**Tenancy, all in the gateway.** RO stays single-club: one gateway address and
one token in Settings.

| Item | Rule |
|---|---|
| Club | Name, token (stored hashed), installation id of its RO copy |
| Unit ownership | Each unit belongs to one club. A dated loan gives another club its positions, status, identify and course rights for that period |
| Routing | A fix goes to the club holding the unit at the fix's own time, so late satellite data lands correctly after a loan ends |
| Course numbers | The gateway allocates them and maps each to club, race and start group. RO never chooses one: every club's race ids start at 1 |
| Isolation | Every call resolves the token to a club. A unit the caller does not hold answers "not found" |
| Operator only | Keys, adding units, raw console commands, firmware offers |
| Default course | Never applied to a club's units, enforced in code |

**The club API is a separate process** from the UDP listener, on its own database
connection, as the command line, page and dock already are. It only writes rows
the gateway picks up at the next datagram, so "the tracker speaks first" and
"standard library only" both hold.

## 3. Interface contract, version 1

HTTPS, JSON, UTC times with `Z`, `Authorization: Bearer <club token>`, a
non-default User-Agent. Readers ignore unknown fields. The contract document and
example payloads live in the tracker repository; RO copies the examples as test
fixtures.

| Call | Purpose |
|---|---|
| `GET /` | Version, club name, limits (32 marks, 3-character codes, allowed commands) |
| `GET /fleet` | Per unit: id, name, IMEI, SIM, firmware, last heard, link, battery, mode, network, signal, unsent count, charger, course held and course wanted, next mark, each with its age |
| `GET /feed?after=<cursor>&wait=20` | Ordered items from an append-only table: `fix`, `claim`, `status`, `charger`, `command_result`, `course_taken`, `track_complete`. Carries a database epoch so RO notices a restored gateway |
| `GET /fixes?unique_id&from&to` | History for back-fill |
| `PUT /races/{race_ref}/course` | The race document. Reply per start group: course number, revision, warnings; or a refusal with reasons per field |
| `PUT /races/{race_ref}/hold` | Start unknown (postponement, general recall): stay at race rates, claim nothing |
| `DELETE /races/{race_ref}/course` | Race over or abandoned: units parked in standby |
| `POST /units/{id}/identify` | `{on, for_s}`, with a capped time |
| `POST /units/{id}/command` | One of a fixed list, with an expiry; the answer arrives on the feed |

A fix item carries position, speed, heading, altitude, HDOP, satellites,
`link` (`cell` or `sat`) and `received_at`. Battery comes from `/fleet`, not
from fixes: today a backlog is stamped with the battery at forwarding time
(`T:server/isora_gateway/store.py:497-499`).

A claim item carries unit, `race_ref`, start group, course number and revision,
kind (start, mark, finish), mark index and code, method, time to the
millisecond, position, link, received time and a conflict flag.

Race document, built by RO from its own race model (not the public course API):

    {race_ref, installation_id, name, reason,
     starts: [{group, start_utc, units: [unique_id...]}],
     end_utc,
     start_line:  {a, b},
     finish_line: {a, b},            (ends already extended)
     marks: [{code, lat, lon, rounding, radius_m, gate_reach_m}]}

`marks` is the course as sailed now: laps and compound marks expanded, shortened
if shortened. There is no shortening index. RO republishes whenever a hash of
the document changes. The gateway decides between a new revision and a new
course number: **a new number whenever a start time moves**, because the
firmware keeps `started` and its next mark across a revision of the same number
(`T:firmware/app/src/main.c:192-200`).

## 4. What full use gives

| Feature | Race officer and competitors get | Phase |
|---|---|---|
| Positions with link and delay | New trackers on the chart, leaderboard and replay; "by satellite, 9 min ago" instead of "stale" | 1 |
| Health | Battery, network, firmware, unsent backlog, charger, last heard on the Trackers page; a readiness check before the start | 2 |
| Identify | Flash a tracker's lights from the Trackers page or the race sheet | 2 |
| Course from the race | No hand-built course; a light per boat for "holds the current course" | 3 |
| Claims | Start, rounding and finish times to the millisecond, shown beside RO's own working. Offshore on satellite (three fixes per 10 minutes) they are the only timely source | 4 |
| Tracker finish | A finish proposal from the claim, re-checked when the full track uploads | 5 |
| Commands and firmware | A safe set of commands; firmware version shown, offers stay with the operator | 6 |
| Second club | Own token, own units, loans | 7 |
| Dock | Unattended collection sets the boat-to-tracker pairing; overdue list | 8 |

## 5. Phases

Each phase is tested without hardware: the gateway's tests drive real UDP from
simulated trackers, RO has `scripts/simulate_trackers.py`, and each side gets a
fake of the other fed from the shared example payloads.

**Phase 0: checks and things that cannot wait**
- [TRACKER] Put the trackers on a name the operator owns. They hold
  `hanara-house.myds.me` (`T:docs/STATUS.md:765`), a dynamic-DNS name; if it
  cannot be re-pointed, moving the gateway means opening every case.
- [TRACKER] Replace the example firmware signing key before any unit is sealed
  (`T:docs/STATUS.md:98`).
- [TRACKER] Decide the `unique_id`. RO types trackers by the first eight digits
  of a 15-digit IMEI; `ISORA17` gets no type. An IMEI changes if the modem board
  is swapped, so the choice is IMEI or a stable serial plus a type rule in RO.
- [TRACKER] Run the firmware's detector over RO's recorded 2026 tracks, and over
  the same tracks thinned to satellite spacing. This gates phases 4 and 5.
- [RO] Run RO's own detectors over the same thinned tracks.

**Phase 1 (small): the new trackers appear as boats**
- [TRACKER] Add the ingest sink for Pwllheli with a unit filter applied when a
  fix is stored; add `link` and `receivedAt`; send a backlog in few, spaced
  posts. Today it goes newest first with no pause
  (`T:server/isora_gateway/store.py:495-512`).
- [RO] Add the `isora` family and a type. A second, gateway-only ingest secret,
  accepted only for enrolled gateway trackers; today one secret can write fixes
  for any tracker (`RO:core/track.py:441,1119`). Add a gateway tracker by id.
  Run the background sweep without Traccar. Skip inline finish detection for a
  batch older than 300 s. Reject a fix with no readable time instead of
  stamping it "now" (`RO:core/track.py:1131`).
- [RO] A "shadow" tracker on an entry, so a prototype can ride beside the boat's
  proven tracker. Today a boat has one tracker and assigning a second displaces
  the first (`RO:core/track.py:1843-1851`).
- The club can: put a prototype on a boat and compare its track with the
  existing tracker's.

**Phase 2: club API, health, identify, pull**
- [TRACKER] The club API process: token and owned units, the append-only feed,
  `/fleet`, `/fixes`, identify. A test that club B cannot read club A. A limit
  on each sink's backlog and a disk alarm.
- [RO] Gateway address and token in Settings; a gateway client worker; a store
  for status, events and the feed cursor with its own backup section. Positions
  pulled from the feed, the phase 1 push switched off. Trackers page columns and
  Identify. Tracker-to-boat assignment kept as a dated history, so late fixes go
  to the boat that carried the tracker then (today they go to whoever holds it
  when they arrive, `RO:core/track.py:1568,1592`).
- [RO] Publishing bound to an installation id that a restored backup does not
  carry, so a hut backup opened on the development PC cannot re-course real
  trackers.

**Phase 3: course from the race**
- [TRACKER] Settle and test what a revision does; `T:server/README.md:722-726`
  contradicts the firmware. Course calls with a number allocator that can never
  repeat a (number, revision) pair, an unchanging course history, one course per
  start group, the hold state, a parking course, queued assignments for
  back-to-back races, a cap on the tracking window per club. Retire
  `course from-api`.
- [RO] The race document builder and a hash-driven publisher: real start times
  in UTC (RO stores the first warning in local time), line ends, the sailed
  mark list. Hold on postponement and general recall, delete on abandonment. A
  per-race end time, extended while any boat is racing. A warning when a course
  exceeds 32 points. Preview against a hand-built course before publishing live.
- 3a is one start with no change after the gun; 3b adds changes once the tracker
  chat has tested them.

**The tracker claims the finish (decided 15 December 2026).** The tracker's own
claim is the finish time, as with the tracking service ISORA uses now. It is
taken at 1 Hz aboard the boat and to the millisecond; the app's own working from
the track it receives is coarser and, on satellite, far coarser. So the app's
working is the check on a claim, and the fallback when there is none, not the
other way round.

**Phase 4: claims received and shown**
- [TRACKER] Claims on the feed; bench-prove a claim over satellite and a restart
  mid-race, both untested (`T:docs/STATUS.md:583,630`).
- [RO] A `tracker_events` store. The race sheet shows each boat's start,
  rounding and finish claims. A finish claim counts only if its course number
  and revision match the course in force at the claim's own time.

**Phase 5: the claim is the finish**
- [RO] A finish claim records the finish, with `finish_source` saying it came
  from the tracker. Whether it is recorded at once or offered for the race
  officer to confirm follows the race's existing auto-confirm switch. A time
  the race officer has already pressed or typed is kept, with the claim shown
  beside it and the difference (decided 15 December 2026).
- [RO] The app's own working still runs, as the check. Change the proposal
  model first: today there is one proposal per entry and a pending one stops
  the app's own detection (`RO:core/track.py:2328-2337`). Where the two differ
  by more than a tolerance the race officer is shown both. Where there is no
  claim (a missed mark stops later claims, a tracker dies) the app's working is
  what is offered, as now.
- [RO] Keep the claim's time to the millisecond in `tracker_events`; the entry's
  finish time is written rounded by a stated rule. Never change a confirmed
  time silently.
- [RO] **A finish that rests on an inferred mark goes through, with the reason
  flagged for review** (corrected by the owner, 15 December 2026). The tracker
  may claim a mark it did not see rounded (claim method 5, "inferred"; rule
  below). The finish is recorded like any other. It is provisional in the
  results, as every result is, until the race officer confirms them. What is
  different is that the reason is put in front of the race officer: the finish
  claim carries no flag, so RO tells from the boat's mark claims on that course,
  and where any is method 5 the boat's result is highlighted, saying which mark
  was inferred and how near the boat came, so it is looked at before the
  results are confirmed. The same highlighting carries any other reason to
  doubt a finish: a claim and the app's own working that differ, a claim across
  a gap in the fixes, a next mark moved on by hand. The tracker chat has
  recorded that the rule is not to go to sea in a released firmware until this
  exists.
- [RO] A start claim of method 6 ("early": the line crossed up to 30 s before
  the start time) is not a start and not a conflict with one; show it as what
  it is. Keep and show a claim whose method number is not known.
- [TRACKER] Flag claims interpolated across a gap. Decide whether a finish claim
  should end satellite reporting: today a false finish sends an offshore boat
  dark (`T:firmware/core/policy.c:293-302`).

**Phase 6: commands and firmware view.** [TRACKER] fixed command list with
expiry; no restart in race mode. [RO] buttons with queued, sent and answered
states, saying how long a tracker takes to hear.

**Phase 7: second club.** [TRACKER] clubs, ownership and loans as tables
(bring forward to phase 2 if a second club is near: with file configuration, one
club's typo stops the gateway for all). Move to a hosted server; encrypted
backup; staged firmware rollout. [RO] onboarding steps in
`CLUB_CUSTOMISATION.md`.

**Phase 8: dock,** after a cabinet works on hardware. [TRACKER] the dock goes
through the tenancy layer; today it loads the gateway's whole configuration,
keys included (`T:dock/isora_dock/server/gatewayview.py:55-57`). [RO] entries
export; pairing per race from collection to return; overdue list.

## 6. What the tracker cannot do today

| Gap | Handling |
|---|---|
| One start time per course; RO allows six starts | One course per start group, assigned per unit |
| Pursuit: a start per boat | Positions and RO's own finish only |
| Postponement, general recall | Hold state, then a new course number. After AP the new start can be about 7 minutes away, so a held tracker must take a course within one race-rate send: to be proved |
| A change cannot reach a tracker on satellite | Show "old course" per boat; fall back on the track |
| A missed mark stops later claims (marks are strictly in order) | Say "no claim received", never "not finished"; consider an "advance to mark N" command |
| 32 marks, no laps, 3-character codes | RO expands laps and warns; over the limit the race runs as positions only |
| No end time in RO | New per-race setting |
| On satellite, `/fleet` fields other than battery and mode are old | Show each field's age |
| Bench start 3 s early, unexplained; no sea trial | Evidence only until understood |

## 7. Risks

1. A satellite backlog stalls the hut PC: the positions database blocks readers
   on each write and each late batch makes open replays reload. Handled on both
   sides in phase 1.
2. A wrong course gives confident wrong claims, and a false finish stops
   satellite reporting.
3. Two detectors with copied constants (`T:firmware/core/detect.h:5-9`) will
   drift. One shared test-vector file under both.
4. One gateway on a home line serves every club. Trackers buffer 4.8 days; RO
   must run a race without it.
5. The contract drifts between two chats. One versioned document, example
   payloads tested on both sides.
6. Firmware maturity: phases 3 to 5 rest on behaviour not yet proven at sea.

## 8. Decisions for the owner

1. Shared gateway or one per club? **Decided 15 December 2026: shared**, with
   each club's Race Officer calling out to it.
2. Tracker identity in RO: IMEI or a stable serial? **Decided 15 December 2026:
   a stable serial** as the id. RO recognises gateway trackers by protocol.
3. Race Officer pulls positions from phase 2, push only in phase 1?
   Recommended: yes.
4. Drop Traccar for these units? Recommended: yes; keep it for the bought fleet.
5. May a tracker finish ever auto-confirm? **Decided 15 December 2026: the
   tracker's claim is the finish.** The app's own working is the check and the
   fallback. Still open: the tolerance beyond which the two are shown to the
   race officer as disagreeing.
6. Start claims: office-only advisory evidence? Recommended: yes.
7. First live target. **Decided 15 December 2026:** club races first, then ISORA
   coastal races, then ISORA offshore races. There is no racing over winter, so
   everything is to be proved before the season without a race (section 9).
8. Who operates the gateway and owns the trackers, and is ISORA itself a club
   with its own RO copy? Needed before phase 7.
9. Where the gateway is hosted once a second club depends on it.
10. Live changes each need their own go-ahead: the gateway's sink, a public
    HTTPS port for the club API, any edit to the live relay.

## 9. Proving it over winter, without a race

There are no races until the new season, which opens with club races, then
ISORA coastals, then ISORA offshore races. Each stage below needs no race.

**What each kind of race needs proved first**

| First use | Must be proved by then |
|---|---|
| Club races (phone signal throughout) | Phases 1 to 5: the tracker claims the finish, checked against the track |
| ISORA coastal races (signal comes and goes) | Late batches and back-filled track; the link shown per boat; a course change reaching trackers |
| ISORA offshore races (hours on satellite) | Claims over satellite; finish re-checked when the full track uploads; a false finish not sending a boat dark |

**Stage A: what the trackers would have claimed last season (no hardware)**
The question is what a tracker would have done aboard each boat, not what the
app did, which is known.
- [RO] Export each recorded 2026 race as the tracker would have been given it:
  the course as a race document (section 3), each boat's recorded track, and
  the finish time that was recorded and how it was arrived at.
- [TRACKER] The firmware's own detection code, built for the PC, sailed down
  each boat's track on that course. Its start, mark and finish claims are the
  result.
- Compared per boat with the recorded finish: did it claim a finish at all, and
  how far off was the time. A boat that finished and got no claim is the case
  to find, with the mark where its claims stopped.
- What this does and does not show. It tests the tracker's logic on real
  courses and real sailing: marks in order, wide roundings, laps, a mark that is
  also the finish line's end, the direction across the line. It does not show
  the tracker's accuracy, because last season's tracks have a fix every 10 to
  60 s and a tracker aboard has one a second: times from it are a floor.
  Accuracy is stages C and D.
- Separately, the recorded tracks sent to a copy of the hut as one late batch
  is the test that a satellite backlog cannot stall the hut PC.

**Stage B: both systems together on one PC (no hardware)**
- The gateway's tracker simulator, speaking the real protocol, into a local
  gateway and on into a local Race Officer through the gateway token. First
  positions (phase 1), then health (2), courses (3) and claims (4) as each is
  built. This is the agreement test between the two chats' work.
- A dress rehearsal of a race day on that set-up: postponement, general recall,
  shortened course, a tracker dying, a second start.

**Stage C: the real tracker on the bench**
- [TRACKER] `jlink_sail.py` sails a real tracker round a course by feeding its
  GPS, so the real firmware, modem and network are in the loop. Sailed round a
  course published from Race Officer once phase 3 exists.
- The same with the link held to satellite, for claims and summaries over
  satellite and the upload of the full track afterwards.
- A restart mid-race, and a course change after the start.

**Stage D: the real tracker moving, ashore or afloat**
- A prototype carried beside a proven tracker by car, on foot or on a ferry,
  with a test course laid over the route. The Trial trackers page gives the
  comparison. This is the only stage that tests real GPS reception.
- A winter sail on any boat that is afloat, on a course set for the purpose.
- Battery and buffer: a tracker left running for the length of the longest
  offshore race.

**Stage E: on the hut**
- The released version on the hut, the gateway pointed at it, and a tracker
  ashore at the club reporting for a week before the first club race.

What cannot be proved before the season: many trackers at sea at once, and
phone signal as it really is on the offshore courses. The first club races are
the test of the first, the coastals of the second.

## 10. Record of work

Kept up as the work is done. Newest last.

### 15 December 2026

**Decided by the owner**
- One shared gateway; each club's Race Officer calls out to it.
- Tracker ids are stable serials (`ISORA1`, `ISORA2`), not IMEIs.
- The tracker's own claim is the finish. Race Officer's working from the track
  is the check and the fallback.
- Season order: club races, ISORA coastals, ISORA offshore. No racing over
  winter, so it is all to be proved without a race (section 9).

**Built, Race Officer (branch `isora-gateway-trackers`, not released)**
- Phase 1: the `isora` tracker type; a gateway-only ingest token; gateway
  trackers added from the Trackers page; late batches stored without finish
  detection in the request; the background worker running without Traccar;
  trial trackers compared on a page of their own. Tests in
  `tests/test_gateway_trackers.py`; guide in `docs/TRACKING.md`.
- Stage A export: `scripts/export_races_for_trackers.py`, tests in
  `tests/test_export_races_for_trackers.py`, guide in `docs/TRACKING.md`.

**Built, tracker repository (its `main`)**
- Phase 1 gateway (`f0573e7`): a sink limited to named units, `link` and
  `receivedAt` on each fix, battery and signal only on a fix within 15 minutes
  of its status, live fixes at once and a backlog in spaced posts, a 200 that is
  not `"ok": true` treated as a failure. The home gateway is not updated.
- Stage A replay tool (`c08943e`): `server/tools/replay_race.py`, running
  `firmware/core/detect.c` built for the PC. Format in its `docs/REPLAY.md`.

**Waiting on the owner**
- Go-ahead to point the home gateway at Race Officer (trackers must be added in
  Race Officer first: fixes for a tracker not yet added are answered as
  accepted and are not sent again).
- A host name the owner controls for the trackers; the firmware signing key.

### Stage A, first run (15 December 2026)

Data: the hut backup of 18 November 2026. 46 races, 21 with a recorded track,
from the Abersoch feeder (8 August) to Race 16 (1 November). 89 boats finished
with a track. Detector: the tracker repository at `c08943e`.

**Set aside: 8 finishes the track does not show** (no crossing of the finish
line within 120 s of the recorded time), which nothing could claim:
- Abersoch Regatta Feeder Race, 3 boats: it finished at Abersoch and the data
  has it finishing on the club line.
- Race 4 (20 September), 3 boats: the recorded times are 40 minutes or more
  after the track last crossed the line.
- FINALLY in Races 15 and 16.

**The 81 finishes the track shows, at the recorded fix rate**

| | Tracker's detector | Race Officer's own detection, unaided |
|---|---|---|
| Finish found | 79 | 79 |
| Stopped at a mark | 2 | 2 |

- The two that stopped are the same two boats at the same mark in both: MOJITO
  and CRACKAJACK in R7 Summer (15 August), at T. Both turned about 415 to 435 m
  short of where T is recorded. The race officer moved both on by hand during
  the race. The mark is recorded in the wrong place; neither detector is at
  fault.
- Of the 79 the tracker would have claimed, 75 are within 30 s of the recorded
  finish and 4 are 34 to 76 s from it. All four recorded times were typed in or
  pressed by hand, and in each the tracker's time is the track's own crossing.
- Where both found a finish, the tracker's time and Race Officer's are within
  a second of each other (median 0.6 s, greatest 1.0 s; measured on the second
  run below).
- Four boats scored DNC have a track that sails the whole course and finishes,
  and both detectors finish them: SGRECH BACH in Races 1 and 2, Erasmus in
  Races 7 and 8. A question for the results, not for the tracker.

**So on last season's club racing the tracker's rules would have found every
finish Race Officer's own detection found, at the same time, and missed only
the one Race Officer missed too.** That is the rules, on tracks with a fix
every 2 to 61 s. It is not the tracker's accuracy, its claim queue, its links
or its modem.

**Thinned tracks.** With a fix every 30 s: 74 agree, 4 differ, 3 not claimed.
With one every 200 s: 41 agree, 11 differ, 29 not claimed. A tracker aboard
always works from its own fix a second, whatever link it is on, so this is not
what a tracker on satellite would claim. It is what anyone working from a
satellite-rate track would get, and the case for the tracker claiming the
finish itself.

**Start claims could not be scored.** The time exported is when the start was
due; Race Officer records no start for a boat. In Races 5, 10 and 12 the fleet
crosses the line 2 to 32 s before that time, which reads to a tracker as over
early, and it claims a later pass through the line (whose outer end is a
mid-course mark on most club courses). 17 of 89 boats would have claimed a
start more than five minutes late and 8 none. To score starts the app would
have to record when each start signal was really made.

**Found on the way**
- Mark T's recorded position is about 430 m from where the fleet rounds it.
- A tracker caps the first mark's come-near-and-leave distance by half the leg
  from the start line; Race Officer does not. They differ at the first mark in
  12 of the 21 races (about 205 m against 400 m). No boat was affected. To be
  settled one way or the other by the tracker chat.
- The export now gives each mark Race Officer's own wrong-side reach, and a
  mark with no hand a gate of no length, so the two are told the same thing.

**A second run the same evening** used the tracker repository with uncommitted
changes to `detect.c` in progress. It claimed all 81, the two at T by a new
test. It is not a baseline: rerun when that work is committed, and decide
whether a tracker should claim a mark that Race Officer's detection, and the
track, say was not rounded.

Both runs' full output is in `runtime/tracker_export/` on the development PC
(not in the repository).

### 15 December 2026, later: the inferred mark

Reported by the tracker chat, which put the question to the owner.

**Decided by the owner:** keep the tracker's inferred-mark rule. The finish
goes through. (The tracker chat relayed this as Race Officer "holding" such a
finish for confirmation; the owner corrected that the same evening. The finish
is recorded, and is provisional in the results, as all results are, until the
race officer confirms them. The reasons for doubt are highlighted so that they
are reviewed.) His principle, as relayed: "In general, we want to get the finish
times captured accurately. It's for competitors and the race officer to decide
if the course wasn't sailed correctly, aided by the tracks and claims of the
trackers." Where a rule must choose, the tracker captures the time and flags
the doubt. It is not the judge of the course.

**Now in the tracker repository** (`34d9230` on its `main`; in no released
firmware and on no tracker). Rules in its `firmware/core/detect.h`, wire format
in its `docs/PROTOCOL.md` 5.2:
- Claim method 5, "inferred", for a mark: not seen rounded, but the boat came
  within the radius of the mark after it, having at its closest been within
  1,000 m of this one and within a quarter of the shorter leg either side.
  Time and position are those of the closest approach. Not for waypoints.
- Claim method 6, "early", for a start: the line crossed up to 30 s before the
  start time. The boat is not taken as started.
- No start is claimed once any mark has been.
- The course builder takes an extension for the start line as for the finish.

**Stage A with that detector**, over the same 81 finishes: 77 agree, 4 differ
(the hand-entered times), none unclaimed. T in R7 Summer is the only mark
inferred in 96 tracked boat-races. No boat claims a start after a mark, where
17 did.

**For Race Officer to build** (phase 5, above): record a finish that rests on
an inferred mark and highlight the reason for the race officer to review before
confirming the results; show method 6 for what it is; keep unknown methods.

**Open, proposed to the owner by the tracker chat, not built:** a finish is
still claimed only once every mark is, so a mark missed by more than 1,000 m,
or a misplaced last mark, still loses the finish time. The proposal is a
separate claim for each crossing of the finish line from the course side while
marks remain, marked as such.

### Stage B, first run: phase 1 end to end (15 December 2026)

The gateway (tracker repository at `15e17df`) and its tracker simulator, on this
PC, pushing into a Race Officer with an empty sandbox. How to repeat it:
`scripts/gateway_e2e/README.md`.

| Tried | Result |
|---|---|
| Three trackers sailed, none added in Race Officer | Nothing stored. `ISORA1` and `ISORA3` offered under *Trackers heard through the gateway*. `ISORA2`, left out of the sink as another club's tracker, never arrived |
| `ISORA1` added from the page, sailed again | Positions stored as `isora` with battery and signal; type reads "ISORA tracker" |
| A voyage six hours old sent at once (625 fixes) | Arrived as 1, then 500, then 124, 20 s apart. All stored. No battery or signal on the old fixes. The tracker's start, mark and finish claims reached the gateway and stopped there, as expected: nothing carries them on yet |
| Race Officer stopped while a tracker sailed, then started | The gateway held the positions and delivered them. None lost |
| Two trackers on one boat, one as a trial | The Trial trackers page set them side by side (0 m apart, as they sailed the same simulated route) |
| The Trackers, Settings and Trial trackers pages in a browser | Render as intended, no console errors. Settings shows "Gateway: N fixes stored since the app started" |

**Found and fixed on the Race Officer side**
- The reply to a push counted as `received` only the fixes it kept. The gateway
  compares that with what it sent, so it logged a warning for every push from a
  tracker not yet added. `received` now counts every usable fix; `ignored` says
  how many were set aside.
- A gateway tracker was offered the Commands console, which sends through
  Traccar. It no longer is.

**Seen and left as it is**
- Positions a tracker sent before it was added in Race Officer are not kept
  there, and the gateway does not send them again. They stay in the gateway.
  Pulling positions from the gateway (the feed) is what closes this.

**Not covered:** the real firmware and modem (stage C), real GPS (stage D), the
hut PC under load, and a hut reached through the relay and Cloudflare.

### The feed contract proposed (15 December 2026)

`plans/gateway-club-api-contract.md`: the club API between the gateway and Race
Officer, version 1, as a proposal. Drafted from both codebases, checked against
each by a reviewer, and sent to the tracker chat, which owns the agreed version.
It replaces section 3 above wherever the two differ.

What it settles that section 3 left open:
- The feed is a table of references written in the same transaction as the
  thing it reports, with an epoch and a cursor that notices a restored gateway.
- A claim is one item carrying its kind and method as the tracker's numbers,
  with names beside them, and enough to explain a doubt.
- Holding a unit is dated from the start, so late satellite data goes to the
  club that held the tracker when it was taken.
- A course gets a new number when a start time moves and a new revision
  otherwise; a postponement is a "held" course and a finished race a "parked"
  one, both built without new firmware (to be proved on the simulator).
- How a finish claim becomes a recorded, provisional finish, and the list of
  doubts that highlight it.
- Four build slices: health, feed and identify; positions pulled; course from
  the race; commands.

**The tracker repository meanwhile** (`dde53bb`, in no released firmware): a
claim of kind 4, "line", for each crossing of the finish line from the course
side with marks still to claim (not a finish; 53 in last season's 96 tracked
boat-races, recovering nothing that the inferred mark had not); the first
mark's come-near-and-leave distance now matches Race Officer's, which settles
that item under "Found on the way"; a start-line extension in the course
builder. Stage A is unchanged by these: 77 agree, 4 differ, none unclaimed.

**Agreed with the tracker chat, on the owner's instruction to go on with the
feed:** it builds the club API next, in its repository only, in the order feed
with claims, then fixes, then fleet and status, then identify; clubs and tokens
in configuration behind one interface; claims as ordinary items.

**Decided by the owner** (question 1 of the contract, the same evening): where
the race officer has already pressed or typed a finish time, keep the hand
time, with the tracker's claim shown beside it. The claim is the finish where
there is no hand time.

### 16 December 2026: the feed's first slice, both sides, and the first claim to arrive

**Decided by the owner (15 December, late):** where the race officer has
already pressed or typed a finish time, keep the hand time, with the tracker's
claim shown beside it.

**Built in the tracker repository** (on disk there, not committed when this was
written): the club API as its own process (`python -m isora_gateway club-api`),
clubs and tokens in a `club_api` section of the gateway's file, `GET /`, the
feed with claim, fix, status and charger items, `GET /fleet`, identify, and the
binding of a club to one installation. Its contract as built is that
repository's `docs/CLUB-API.md`, with real example replies in
`docs/club-api-examples/`. Not yet: history calls, `track_complete`, courses,
commands, rate limits, pruning.

**Built in Race Officer** (branch `isora-gateway-trackers`):
- `core/gatewayfeed.py`: the client and its store, `data/gateway_feed.db`
  (claims in `tracker_events`, latest status, charger changes, the fleet
  snapshot, the feed's cursor). It has its own backup section.
- Two settings, *Gateway address* and *Gateway token*. Plain http is allowed
  only to this PC.
- An installation id in `data/installation_id.txt`, left out of every backup
  and never restored, so a hut backup opened on another PC cannot pass as the
  hut. It was first put in `runtime/`, which is replaced at every upgrade.
- The Trackers page: mode, link and firmware under a gateway tracker's last
  report; battery and last heard from whichever of the feed and the newest fix
  is the fresher; an Identify button; "What the trackers have claimed".
- The dashboard's low-battery warning and the assistant read the same figures.
- **Nothing here records a finish or changes an entry.** Claims are stored and
  shown. Positions are still pushed; fix items on the feed are counted and not
  kept until slice 2.
- Tests: `tests/test_gateway_feed.py` against a fake gateway and against the
  tracker repository's real example replies, copied to
  `tests/fixtures/club_api/`. Guide: `docs/TRACKING.md`.

**How it was checked.** Built, then reviewed from two sides (19 findings, 17
confirmed), fixed, and each fix checked (5 further findings, fixed). Among them:
a batch of claims could be lost if the race database was locked for a moment;
with a system proxy set, a call to a gateway on this PC could go through the
proxy with its token; a faulty gateway could hold the client in a tight loop;
any web page answering 200 was taken for a working gateway.

**Stage B, second run: the feed end to end.** The real gateway, its real club
API, the tracker simulator and a sandboxed Race Officer
(`scripts/gateway_e2e/README.md`):

| Tried | Result |
|---|---|
| A simulated voyage by a tracker this club holds | Its start, two marks and finish reached Race Officer and are listed on the Trackers page, to the millisecond. **The first claims to arrive** |
| The same by a tracker of "another club" | Nothing of it reached Race Officer |
| Health | Mode, link, firmware, battery and last heard shown under the tracker |
| Identify pressed on the page | "Asked to flash for 2 minutes. It should start flashing within 1 minute"; the gateway shows the tracker marked to identify |
| The club bound to an installation | The gateway logged the binding on the first call |

**Found by that run and fixed:** a racing tracker read as in standby. A tracker
just switched on sends a status with no time of its own. Stamped with its
arrival, it sat later than the real ones that followed, whose own times were a
little behind. Statuses are now ordered by the tracker's clock where both have
one and by arrival otherwise.

**Seen and left:** the mode line under a tracker last heard hours ago still
shows the mode it had then, beside the age.

**Where the gateway as built differs from the proposal**
(`plans/gateway-club-api-contract.md`), all accepted, the client following the
gateway: `now_utc` is to the whole second; `/fleet` is `{"units": [...]}` and
any part of a unit may be null; on satellite `lte_mode` is 14; `GET /` adds the
gateway's own names for kinds and methods; without a good token every address
answers 401; the installation id is optional on a read and required on a
write; no 410 or 429 yet; a claim's `mark_index` is null for a start or finish.
The tracker repository's `docs/CLUB-API.md` is the contract from here on; the
proposal stands for the slices not yet built.

### 16 December 2026, later: slice 2, positions pulled

**Tracker repository:** slice 1 committed and running on the home gateway, inside
its container only (on the owner's word); slice 2 built and committed
(`7573f5f`): the history calls (`GET /units/{id}/fixes`, `GET /claims`) and the
`track_complete` item. Contract version 1.1. Its next piece is the courses
slice, beginning with a proof on the simulator of the held and parked courses
and of the course-number allocator.

**Race Officer** (branch `isora-gateway-trackers`):
- Positions in the feed are stored in the track store, as the push stores them,
  each kept once however it arrives. A fresh one is looked at for a finish at
  once; an old batch is left to the sweep, as a late push is.
- `track_complete` is kept, and the tracker's finish worked out again then.
- A tracker added here has its last seven days of positions and claims fetched
  from the gateway's history, a page per pass of the worker, its progress kept
  through a restart.
- A club reading the feed with no push is offered its trackers to add from the
  gateway's own list; tracking counts as active with the feed alone.
- Settings counts positions received through the feed, so the push can be taken
  away knowingly. A silent tracker reads "no claim to be expected".
- The gateway's example replies re-copied (ten now); `tests/test_gateway_feed.py`
  has 217 tests.

**Stage B, third run: no push at all.** The gateway with no sinks, its club API,
the simulator and the sandboxed Race Officer. A voyage by an added tracker: its
126 positions and its claims arrived by the feed alone. A voyage by a tracker
not yet added: nothing kept, the tracker offered from the gateway's list.
Added on the page: its earlier voyages' 16 claims and 252 positions fetched
from the history within a few passes. Settings read "378 positions received
through it since the app started". Nothing found to fix.

**Not yet:** finishes recorded from claims, and courses published from a race
(slice 3); commands (slice 4). The live push is still the hut's route until the
owner decides to take it away.

### 16 December 2026, evening: slice 3, the course from the race and finishes from claims

**Decided by the owner:** go ahead with slice 3, including recording finishes
from claims. And: the club never starts a race by hand; the app sounds every
start horn itself at the scheduled time. So no signal time is recorded or sent
(`signalled_utc` is always null) and the scheduled start is the start. A
recording of it, first built, was removed and `core/startsequence.py` left as
it was. The proposal's wording on `signalled_utc` is superseded.

**Tracker repository** (contract 1.2, not committed when this was written): the
course calls (`PUT`/`GET`/`DELETE /club/v1/races/{race_ref}/course`), the
course-number allocator with a jump of 1,024 after a restore, the course
history, `course_taken`, and claims tied to their race and start. Held and
parked courses proved on the firmware's own code with no firmware change. A
held course lasts 90 minutes from each PUT and is renewed by a fresh PUT, so a
long postponement cannot keep boats offshore on satellite at race rates for
hours. With `force`, marks changed after the start give a new revision, not a
new number (accepted: a new number sends every boat back to the first mark).

**Race Officer** (`core/gatewaycourses.py`, `tests/test_gateway_courses.py`):
- Each race's course is rebuilt every pass from 24 hours before its first
  warning and sent when anything the trackers use changes: start times, marks,
  lines, shortening, which trackers are in which start. Held while postponed or
  after a general recall of that start, renewed every 30 minutes; released when
  over, abandoned or the tracking window (a new setting, 8 hours after the last
  start) ends.
- A later race does not take shared trackers from an earlier one while the boat
  carrying the tracker is still racing, unless its own first warning is under 30
  minutes away; the earlier race's page then says which were taken.
- A finish claim is tied to the boat the tracker was on, by start group, course
  number and the time the pairing came into force. Recorded with source
  `tracker` under the race's auto-confirm switch, otherwise offered for one-tap
  confirmation; never over a time the race officer pressed or typed (or one
  imported); kept and shown for a retired boat; never from a trial tracker, a
  "line" crossing or an early start; nothing changed once the series results
  are published after the race is over.
- Reasons for doubt are shown on the race page: an inferred mark, the app's own
  working from the track disagreeing by more than 3 seconds or finding no
  finish, fixes more than a minute apart around the claim, a mark moved on by
  hand, an older revision, the course taken after the start, a hand time that
  differs, conflicting claims.

**How it was checked:** built, reviewed (12 findings, all real), fixed, checked
(4 partly fixed and 1 new), fixed again. The findings that mattered most: a
tracker moved between boats could move a finish; a later race could take the
trackers from an earlier one; a stale proposal could be confirmed over a hand
time; publishing a series mid-race blocked that race's claims; a general recall
of a later start could hold a racing group; a re-sailed race could take a
finish from the first sailing; a rare second finish horn. Full suite passed
after each round.

**Stage B, three runs against the real course calls:** a race published, taken
by both simulated trackers, both finishes recorded from their claims (source
`tracker`), the trackers parked when it was over; two races sharing trackers,
the later one waiting and then sent once the first was over; and a final run
after the last fixes. The only reason for doubt shown was "took the course
after its start", which is true of the simulator, which sails after the gun.

**Not built then:** asking the race officer before sending a changed course
with `force` after the start; a warning before editing the start plan of a race
already sent to the trackers. Both built on 16 December, night (below).

### 16 December 2026, late: a copy of the hut on the development PC, on the home gateway

`scripts/gateway_e2e/run_hut_copy.py` runs this branch on a cleaned copy of the
newest hut backup (15 December, after the v1.022 upgrade) at
`http://127.0.0.1:5066`, with the hut's own logins. Every secret is blanked and
the horn, camera, video, uploads, off-site backup, phone notifications (whose
store is not copied), Traccar and Hologram are off. Only GPS tracking and the
gateway feed run.

It reads the **home gateway** through an SSH tunnel from this PC to the gateway
container's club API (no change to the gateway), with the club `pwllheli`'s
token kept in the git-ignored `runtime/hut_copy/gateway.json`. On its first
call the gateway bound the club `pwllheli` to this copy's installation id.
ISORA1 and ISORA2, set up in the hut as Traccar trackers, were moved over to
gateway trackers in the copy, and their history came back from the gateway:
49,210 positions for ISORA1 since 12 December and 10,168 for ISORA2 since 13
December, with four claims.

**Go-live checklist, new item:** before the real hut reads the home gateway, run
`club-release pwllheli` on the gateway, or the hut is refused as an unknown
installation.

The owner deleted ISORA1 and ISORA2 from Traccar the same evening. The home
gateway still has its Traccar sink (`club-relay`), so it goes on forwarding their
positions to Traccar; removing that sink is for the tracker chat, with the
owner's go-ahead.

### 16 December 2026, evening: the desk run (stage C) — a real tracker's finish becomes the result

The first run of real tracker firmware through Race Officer. ISORA2 on the
bench with a bench build from the tracker repo's current main ("0.10, commit
56ce69c+bench", which has the inferred-mark, early-start and finish-line rules),
its GPS fed by the tracker chat's J-Link tool at 7 knots. ISORA1 was left on its
battery run, untouched. The hut copy (`run_hut_copy.py`) read the home gateway;
the race was made with `scripts/gateway_e2e/desk_race.py`.

Race 113, "Desk run ISORA2", club course 15 (F, O, 1, finish through the line
with O to starboard), one boat with ISORA2, auto-confirm on:

| UTC | What happened |
|---|---|
| 17:07:39 | The copy published the course; the gateway gave it course 902 |
| 17:11:39 | ISORA2 took 902 at its standby report |
| 17:12:49 | Start brought forward to 17:28; the gateway gave it course 903 |
| 17:16:57 | ISORA2 took 903 and went into race mode |
| 17:28:57 | Start claim (line), received 3 s later |
| 17:34:39 / 17:40:34 / 17:42:22 | Mark claims F, O, 1 (radius, 46.5 to 47.7 m) |
| 17:44:24.2 | Finish claim (line), received at 17:44:31 |
| 17:44:31 | The copy recorded the finish from the claim, source tracker, no reasons for doubt, auto-confirmed; the race being over, it deleted the course (reason "over") |

Everything arrived through the feed with no conflicts. A start moved after the
course was taken produced a new course number, which the tracker took at its
next contact.

**Found:** the copy's per-tracker course table (`race_course_units`) did not
pick up the takes. Both `course_taken` items were stored, but the table kept
saying ISORA2 held 902 and had not taken the course, until the next PUT or GET
refreshed it. **Fixed the same evening:** a course-taken item from
the feed now updates the race's row for that tracker at once (forwards only;
"taken" only for the group's newest course and revision), with two tests.
Replayed on the desk run's data: 902 taken leaves it "not taken" (the start had
moved to 903), 903 taken makes it "holds the current course".

**Found:** SSH from this PC to the gateway was blocked for about ten minutes
(16:56 to 17:04) by something on the network path, not the container (the VPN
router or the Proxmox host firewall), after both chats made frequent SSH
connections. The tunnel now keeps one long connection. A club API reachable on
the gateway's LAN address would be steadier than an SSH tunnel for the copy.

### 16 December 2026, late: after the desk run, a finished race holds its trackers (contract 1.3, coming)

Found in the desk run: Race Officer's DELETE (reason "over"), sent 7 s after the
finish, parked ISORA2 at once, so it dropped to standby about 30 s after its
finish and its 10-minute post-finish track came at standby rates. In standby it
would also take a quick next race's course only every 5 to 10 minutes.

Agreed by the owner with the tracker chat: in contract 1.3 a DELETE with reason
"over" (and, to be confirmed, "abandoned") gives each tracker the club's
"between races" course: no marks, at race rates, ending after the club's
between-races time (gateway configuration, default 60 minutes). A new reason
"day_over" parks at once. Answers gain a "holding" list beside "parked".

Race Officer side, planned, to be built against the 1.3 text and examples:
- send "day_over" instead of "over" only when no later race that day names the
  same trackers;
- each race's course end time from the race's own time limit plus an hour, so an
  offshore race to Ireland does not drop its trackers to standby mid-race (the
  owner's concern); this needs a new optional time limit on a race with a series
  default (owner's yes needed), the club's tracking window staying as the
  fallback for races without one;
- store and show the holding list on the race page.

**Built the same evening, at the owner's word ("Yes add it and make the default
36 hours"):** an optional **time limit** (hours after the last start) on each
race's Course & start tab and on each series (its races' default; a race's own
wins). A race's course now ends, and Race Officer keeps it published, until an
hour after its time limit; with none, the club's cut-off in Settings, renamed
"Tracking cut-off for races with no time limit" and now 36 hours by default
(was 8). New columns `races.time_limit_h` and `race_series.time_limit_h`;
`core.gatewaycourses.tracking_hours`; tests in `tests/test_time_limit.py` and
`tests/test_gateway_courses.py`.

**Contract 1.3, Race Officer side, built the same night** from the tracker
repo's CLUB-API.md 1.3 and its regenerated examples (copied into
`tests/fixtures/club_api`, the fourth copy, equal to the tracker repo's
336e9e6): an over race always sends `over`, the day's last race too, and
`abandoned` stays as it was; both hold the trackers between races at the
gateway. `day_over` is never sent: it parks at once and would cut the end of
the day's last tracks short, as in the desk run (the tracker chat, with the
owner's yes; a hand "close the day" could send it later, after the tracks are
in). The race page says the trackers "stay at race rates for the next race
until HH:MM" (from the answer's `holding_until_utc`, which a later race's
release can move on), then "are back in standby" once that has passed, or when
the gateway parked them. Contract 1.3 went live on the home gateway at 18:49
UTC (336e9e6).

### 16 December 2026, night: the second desk run — a finished race holds its trackers (contract 1.3 on real hardware)

ISORA2 on the bench again with the bench build, the hut copy on the home
gateway at contract 1.3 (336e9e6), Race Officer at 39e672c. Course 15 each time.

| Race | Start claim | Finish claim | Recorded | Release |
|---|---|---|---|---|
| A (114, 7 kn) | 19:19:02 | 19:34:33.2 | from the claim; two reasons for doubt at first (the claim arrived before the track around it), cleared by the once-a-minute review once the track was in | `over` 19:34:35, holding ISORA2 until 20:34:36 |
| B (115, 14 kn) | 19:49:56 | 19:57:43.1 | from the claim, no reasons for doubt | `over` 19:57:45, holding until 20:57:45 |

All marks claimed by radius; every claim reached the copy in 1 to 3 s. After
A's finish the track stayed at race rates (463 fixes from 19:34 to 19:42).

B's course was taken 5 s after its PUT (19:34:56), but the gateway's log showed
that was inside the tracker's own 10 minutes at race rates after A's finish, so
it did not test the hold. **Race C tested it:** created 20:10:02, more than 12
minutes after B's finish; its course (910) was taken at 20:10:35, 9 s after it
was in force, where a tracker in standby takes a course only at its 10-minute
report. Race C was not sailed and was deleted at 20:10:58 (released `over`), so
the tracker was not left on a 36-hour course.

Confirmed from the gateway's log: after B's finish ISORA2 took the
between-races course (909) at 19:57:49 and held it in race mode, a fix every
5 s sent each minute, until it took race C's course at 20:10:32; deleting race
C gave it a new between-races course (911) at 20:11:02. A tracker is answered
from fresh data on its own next message, so the take time is simply that
message: at most about 30 s at race rates. ISORA2 was back on the ordinary 0.10
build at 20:11:35.

Found on the way: a later race created well ahead takes a shared tracker once
its own first warning is under 30 minutes away, even while the boat in an
earlier race is still sailing. For two races 30 minutes apart that is before
the first has finished. It did not matter here (race B was made after A
finished), but it is worth looking at before club racing with races close
together.

**Fixed the same night, at the owner's word:** the later race now takes a
shared tracker only 5 minutes before its own first warning (was 30), since a
tracker still in a race is at race rates and takes a new course within about
30 s; and a tracker that has claimed its finish in the earlier race is free for
the next race at once, even while its boat still reads RACING because the race
officer has not confirmed the finish. Three tests in `TestTheLaterRaceDoesNotWaitTooLong`.

### 16 December 2026, night: the small jobs

- **`scripts/use_hut_data.py` cleaned only `app_settings`**, so the Traccar and
  gateway tokens and the Hologram and assistant keys, which live in
  `hardware_settings`, were left in a developer's copy of hut data. It now
  blanks every setting whose name says it is a secret in both tables (the
  activity log's rule), switches off Traccar, Hologram, the gateway, the horn,
  the camera, uploads, the off-site backup and phone notifications, and refuses
  if any secret is left. `run_hut_copy.py` uses the same clean.
  `tests/test_use_hut_data.py`.
- **A course changed after the start.** When the gateway refuses marks added,
  removed or reordered after a start, the race page offers *Send the changed
  course anyway* (asked first), which sends that document with `force`.
- **Editing the start of a race the trackers hold.** Once boats have started,
  the Course & start tab warns that a new start time or plan sends the trackers
  back to the start line, and saving such a change asks first. The confirm is
  page script, tested for its presence, not run in a browser.

**Decided by the owner, 16 December 2026:** slice 4 (commands from Race
Officer: status, restart, back to automatic) is skipped for now. Commands to a
tracker stay on the gateway's own web page.

### 16 December 2026, night: Monogoto SIMs on the Trackers page

The owner asked for the club's own trackers' Monogoto SIMs to be shown as the
Hologram ones are, with either provider's SIM possible in either kind of
tracker (a Hologram SIM in an ISORA tracker cannot use Skylo but is fine
inshore). Built (`core/monogoto.py`, `core/sims.py`): both providers asked,
each tracker matched by its modem IMEI (typed in for gateway trackers, since
the gateway withholds it; a bought tracker's id is its IMEI); one SIM column
naming the provider; a suspended SIM warned like a paused one, on the page and
the dashboard; "inshore only, no satellite" on a gateway tracker with a
Hologram SIM. Settings has a Monogoto username and password (Monogoto has no
API keys); a Monitor user is advised. `tests/test_monogoto_sims.py`.

Seen through the Monogoto connector (read-only), the account's five SIMs, two in
use: ISORA2's SIM ends 1129 with modem IMEI 355025937454229 (it reconnected
five seconds after the tracker chat's reset at 20:11:35), ISORA1's ends 1131
with IMEI 355025937423547. **Not proved:** the app has not yet signed in to
Monogoto itself (it needs a user and password the owner has to provide); the
v1 list's field names are taken from the connector's answers and read
tolerantly, as Monogoto documents only some of them. Open: whether the club's
Race Officer may sign in to the CapeNet Monogoto account.

### 16 December 2026, late night: released as v1.023

Everything above, from phase 1 to the Monogoto SIMs, went into release v1.023
(guides, the four PDFs and the code comments brought up to date; full suite
4,541 passed, 1 skipped). Nothing changes at the hut until it is upgraded and
the gateway's address and token are set in its Settings; before the hut reads
the home gateway, `club-release pwllheli` must be run on the gateway (the hut
copy on the development PC holds the club now).

### 17 December 2026: the Trackers page — the IMEI from the gateway, SIM costs per provider, released as v1.024

- **The IMEI comes from the gateway** (club API 1.4, tracker repository commit
  256f84c): each unit in `/club/v1/fleet` carries `imei`. Race Officer keeps it
  with the tracker (`core.track.adopt_gateway_imeis`, after each fleet fetch,
  written only when it changes; the gateway's value wins over one typed earlier,
  a null clears nothing) and shows it read-only; the typed box is gone. Checked
  live on the hut copy through the tunnel: both bench units' IMEIs arrived, a
  cleared one was put back within a minute, and both still match their Monogoto
  SIMs. The example replies in `tests/fixtures/club_api/` were copied again and
  all 15 match that commit.
- **SIM costs and balance** has a tab per provider. Monogoto: every SIM on the
  account with its network now, this month's data and its plan's fee
  (`GET /v1/rate-plans`: $0.35 a month per active SIM, no price per MB, no
  balance), and this month's Skylo satellite data for the whole account
  (`/v1/reports/data-usage` filtered to the Skylo network; the per-SIM report
  ignores that filter, so there is no per-tracker figure). Hologram: a SIM with
  no data in its period now takes its renewal date from its link's
  `whenexpires`; before, seven of eight SIMs had none and the top-up forecast
  counted one fee in eight.
- Released as v1.024 (guides and the four PDFs brought up to date, the Trackers
  page figure re-taken from the gateway sandbox, so no real IMEI is in it).
  Nothing changes at the hut until it is upgraded.
