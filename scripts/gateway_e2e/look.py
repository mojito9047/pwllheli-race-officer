"""DEVELOPMENT ONLY: what the sandboxed Race Officer holds from the gateway."""
import sqlite3, time
d = "runtime/gateway_e2e/data/"
db = sqlite3.connect(d + "race_officer.db")
print("heard, not added:", db.execute("select unique_id from gateway_seen_trackers").fetchall())
print("trackers:", db.execute("select unique_id, source, label from trackers").fetchall())
t = sqlite3.connect(d + "track_positions.db")
now = time.time()
for r in t.execute("select unique_id, protocol, count(*), min(fix_time), max(fix_time), max(server_time - fix_time),"
                   " min(server_time - fix_time), max(battery_pct), count(hdop), count(rssi) from track_positions group by 1, 2"):
    print("stored: %s protocol=%s fixes=%d oldest %.0f s ago, newest %.0f s ago, delay %.0f..%.0f s, battery %s, with hdop %d, with rssi %d"
          % (r[0], r[1], r[2], now - r[3], now - r[4], r[6], r[5], r[7], r[8], r[9]))
# What the feed has brought: the cursor, each tracker's last status, its claims.
import os
if os.path.exists(d + "gateway_feed.db"):
    f = sqlite3.connect(d + "gateway_feed.db")
    print("feed:", f.execute("select address, epoch, cursor, last_ok_utc, last_error, notice from feed_state").fetchall())
    print("status:", f.execute("select unit, mode, link, battery_pct, firmware, t_utc from tracker_status").fetchall())
    for r in f.execute("select unit, kind_name, method_name, mark_code, course_id, revision, t_ms from tracker_events order by t_ms"):
        print("claim: %s %s by %s, mark %s, course %s rev %s, at %s.%03d UTC"
              % (r[0], r[1], r[2], r[3], r[4], r[5], time.strftime("%H:%M:%S", time.gmtime(r[6] // 1000)), r[6] % 1000))
