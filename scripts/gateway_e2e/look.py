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
