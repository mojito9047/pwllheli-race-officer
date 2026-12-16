# The tracker gateway and Race Officer together on one PC

DEVELOPMENT ONLY. Stage B of `plans/isora-tracker-integration.md`: the tracker
repository's gateway and its tracker simulator, pushing into a Race Officer with
an empty sandbox of its own. No hardware, no network beyond this PC, and nothing
here touches `data/` or the hut. The sandbox is `runtime/gateway_e2e/`, which git
ignores.

It needs the tracker repository beside this one, at
`C:\Users\pdunlop\Projects\ISORA Tracker`. Nothing is written there.

## Running it

1. Start Race Officer on <http://127.0.0.1:5071>:

       python scripts\gateway_e2e\run_ro.py            (--fresh empties the sandbox first)

   It switches GPS tracking on and generates a gateway token and an admin
   password, both for this sandbox only, in `runtime/gateway_e2e/secrets.json`.
   The user is `admin`. It also sets the gateway's club API as this sandbox's
   tracker gateway (`http://127.0.0.1:8096` and a token of its own, in the same
   file) and starts the worker that reads its feed. Until step 3 has the club
   API running, the *Gateway feed:* line in Settings reads *never reached*.

2. Write the gateway's configuration and a ten-minute course:

       python scripts\gateway_e2e\setup_gateway.py

   Three simulated trackers, `ISORA1` to `ISORA3`. Units 1 and 3 go to Race
   Officer; unit 2 is left out of the sink, as another club's tracker would be.
   The gateway listens on UDP 5693, not 5683, in case a real one is running.
   It also writes the `club_api` section: one club, `pwllheli`, holding units 1
   and 3, on port 8096 (not the default 8095) with the SHA-256 of the token in
   `secrets.json`. A sandbox made before the feed existed needs this step run
   again, and then Race Officer restarted.

3. In the tracker repository's `server` folder, with `G` the folder
   `runtime\gateway_e2e\gateway` of this repository:

       python -m isora_gateway course build G\course.json -o G\course.bin
       python -m isora_gateway course set G\course.bin --config G\gateway.json
       python -m isora_gateway --config G\gateway.json                          (leave running)
       python -m isora_gateway club-api --config G\gateway.json                 (another window; leave running)

   The second is the club API, a process of its own that only reads the
   gateway's database. Race Officer calls it; it never calls Race Officer.

4. Sail a tracker (another window, same folder):

       python tools\sim_tracker.py --config G\gateway.json --unit 1 --speedup 60 --mode cell

   `--start <six hours ago, UTC> --speedup 0 --mode sat` sends an old voyage at
   once, which is a late batch.

5. `python scripts\gateway_e2e\look.py` prints what Race Officer holds;
   `python -m isora_gateway status --config G\gateway.json` what the gateway has
   sent and has waiting.

## What to see

| Do this | Expect |
|---|---|
| Sail units 1, 2 and 3 before adding any | Nothing stored. `ISORA1` and `ISORA3` under *Trackers heard through the gateway* on the Trackers page. `ISORA2` never appears. |
| Add `ISORA1`, sail it again | Its positions stored as `isora`, with battery and signal. Type reads "ISORA tracker". |
| Send a six-hour-old voyage | Stored in posts of up to 500, 20 s apart. No battery or signal on the old positions. |
| Stop Race Officer, sail, start it again | The gateway shows positions waiting, then none. Nothing lost. |
| Assign one tracker to a boat, name another as its trial on a race | The Trial trackers page sets the two side by side. |
| Open Settings with the club API running | *Gateway feed: working, last answered ...* in the GPS tracking status box. Stop the club API and it reads *Since then: could not reach the gateway*; start it and it recovers by itself. |
| Add `ISORA1`, sail it, open the Trackers page | Under *Last reported*: its mode, its link and its firmware. Its battery is the one it reported to the gateway. `ISORA3`, not added, shows nothing. |
| Sail `ISORA1` round the course (`--speedup 60`) | *What the trackers have claimed* appears under the table: a start, each mark and a finish, newest first, against course 901. Sailing the same voyage again adds nothing. |
| Press **Identify** on `ISORA1` | "ISORA1 asked to flash for 2 minutes. It should start flashing within ..." `python -m isora_gateway status --config G\gateway.json` shows it told to flash. |
| Take the push away (set `"sinks": []` in `G\gateway.json` and restart the gateway), sail `ISORA1` | Its positions still arrive, by the feed. Settings counts *positions received through it*. |
| With no push, sail `ISORA3` before it is added, then add it | It is offered under *Trackers heard through the gateway* from the gateway's own list. On adding it, "its last few days of positions and claims are being fetched", and within a few passes its earlier voyage and claims are here. |
| Copy `runtime\gateway_e2e\data\installation_id.txt` aside, delete it, restart Race Officer | *Gateway feed: stopped. This copy of Race Officer is not the one the gateway knows*. Put the file back and restart; or `python -m isora_gateway club-release pwllheli --config G\gateway.json` and restart, and the gateway takes the new one. |

A second voyage by the same unit over the same minutes adds few positions: the
gateway keeps one fix a unit a second, and the simulator times each voyage to
end now.

The first run, and what it found, is in section 10 of the plan.
