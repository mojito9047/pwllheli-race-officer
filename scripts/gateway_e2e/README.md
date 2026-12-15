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
   The user is `admin`.

2. Write the gateway's configuration and a ten-minute course:

       python scripts\gateway_e2e\setup_gateway.py

   Three simulated trackers, `ISORA1` to `ISORA3`. Units 1 and 3 go to Race
   Officer; unit 2 is left out of the sink, as another club's tracker would be.
   The gateway listens on UDP 5693, not 5683, in case a real one is running.

3. In the tracker repository's `server` folder, with `G` the folder
   `runtime\gateway_e2e\gateway` of this repository:

       python -m isora_gateway course build G\course.json -o G\course.bin
       python -m isora_gateway course set G\course.bin --config G\gateway.json
       python -m isora_gateway --config G\gateway.json                          (leave running)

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

A second voyage by the same unit over the same minutes adds few positions: the
gateway keeps one fix a unit a second, and the simulator times each voyage to
end now.

The first run, and what it found, is in section 10 of the plan.
