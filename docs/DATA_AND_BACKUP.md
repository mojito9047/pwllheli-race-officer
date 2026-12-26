# Data, storage and backup

## v0.68 data layout

From v0.68, the files that should be backed up are kept under the single `data/` folder:

```text
data/race_officer.db          Main SQLite database
data/track_positions.db       Every recorded tracker position
data/power_history.db         Hut power readings
data/push.db                  Phones that asked for notifications, and the club's push keys
data/gateway_feed.db          Finish claims and status from the club's own trackers
data/logs/                    The activity log, one file a day
data/courses.json             Fixed CHPSC course definitions
data/marks.json               Racing mark positions
data/start_finish.json        Start/finish definitions
data/DefaultSailChart.txt     Default sail chart for course analysis
data/polars/                  Boat polar files
data/sailcharts/              Optional per-polar sail charts, named <Polar>-SailChart.txt/csv/tsv
data/video_clips/             Start/finish/manual horn event clips
data/branding/                Public club/sponsor branding logos
data/installation_id.txt      What a tracker gateway knows this PC by; in no backup (see below)
```

### The lines in `start_finish.json`

The start and finish lines, and the camera and weather station sited on them, are
edited on **Marks & lines** and saved to `data/start_finish.json` (see
`CLUB_CUSTOMISATION.md` for the shape). Courses run from the centre of a race's
start line to the centre of its finish line, the charts draw each race's own lines, and the Virtual Race
Officer's forecast is read at the start mark. A point end that is moved keeps its
old position, so a race already sailed is drawn and scored against the line it was
sailed on. Older hand-written files still read exactly as before.

Temporary files are kept outside `data/` under `runtime/`:

```text
runtime/cache/                Downloaded IRC/YTC listing cache
runtime/video/buffer/         Temporary rolling FFmpeg buffer segments
runtime/video/live/latest.jpg Live preview frame
runtime/video/ffmpeg_recorder.log
runtime/secret_key.txt        Generated Flask session secret when RO_SECRET_KEY is not set
runtime/initial_admin_password.txt  Generated first-run admin password when needed
runtime/offsite_backup_status.json  Last off-site backup result, so the dashboard is honest after a restart
```

The `runtime/` folder is useful for troubleshooting. For a normal race-data backup it does not need to be copied, but keep `runtime/initial_admin_password.txt` until the first admin password has been changed or recorded securely. The rolling video buffer is deliberately outside `data/` because it is temporary and can grow quickly.

`runtime/secret_key.txt` is kept persistent on the race-office PC so a simple app restart does not log everyone out. Authenticated browser sessions also carry the app version, so installing a newer build still clears old race-office sessions and requires users to log in again.

## Automatic migration from older versions

On first run after upgrading, the app will gently migrate common older paths:

- If `race_officer.db` exists in the app root and `data/race_officer.db` does not, it is copied to `data/race_officer.db`.
- If old clips exist in `data/video/clips/`, they are copied to `data/video_clips/`.
- If `data/SailChart J122 North.txt` exists and `data/DefaultSailChart.txt` does not, it is renamed/copied to the new default sail-chart name.
- If an old `data/J122.txt` polar exists and `data/polars/J122.txt` does not, it is copied into `data/polars/`.
- Per-polar sail charts should live in `data/sailcharts/` with names such as `J109-SailChart.txt`; old same-name charts are still accepted as a fallback.

## Marks file and compound marks

`data/marks.json` is backup-worthy race data. It may contain normal single-position marks and compound parent marks. A compound parent mark keeps the short course-board label, while `components` and `rounding_order` define the physical corner positions used for charting and leg analysis.

A mark also carries the **history of its own position**: who set it, when, from what and how accurate the fix claimed to be, plus every position it has replaced. That history is what lets a race be drawn and replayed with the marks as they stood when it was sailed, so it is not incidental &mdash; restoring an older `marks.json` over a newer one rolls back those corrections along with the positions. A mark may also carry its own **rounding radius**, overriding the one in Settings.

The current default file includes `Y` with component corners `Ya`/`Yb` and `A` with component corners `Aa`/`Ab`.

## Database contents

The main SQLite database stores operational data such as:

- Users.
- Settings.
- Boats and ratings.
- Races and entries, including race-entry IRC/YTC rating snapshots.
- Race event logs.
- Weather samples.
- Series definitions and membership.
- Video clip metadata.

## In-app backup and restore

From v0.124, the race-office app has a **Backup / restore** page at the bottom of the side menu. It creates and restores ZIP files with selectable sections:

- **Database (Races & settings)** — `data/race_officer.db`, including races, entries, boats, settings, users, event logs, weather samples and video metadata, and `data/logs/`, the **activity log** of who did what. The log goes with the database because it is the record of who changed what in it, and so it is in the nightly off-site copy too. A restore adds only the days of the log that are missing; a day already on the PC is kept as it is, so the days since the backup — the record of the restore itself among them — are never lost to it.
- **GPS tracks** — `data/track_positions.db`, every recorded tracker fix: the race map history, replays, and the evidence behind GPS finishes. This is a *separate* database from the one above, and until v0.192 it was not in any backup.
- **Hut power history** — `data/power_history.db`, battery/solar/load readings from the power monitor. Also its own database, also missing before v0.192.
- **Phone notifications** — `data/push.db`, the phones that asked for notifications and the club's push key pair. Every subscription is tied to that key pair, so without this file each phone has to turn notifications on again. A fourth database of its own, so that a subscribe request from the public internet can never hold a lock on the one the finishes are written to. An installation that was already making off-site backups keeps its saved list of sections: tick this one under **Settings → Off-site backup**.
- **Tracker claims and status** — `data/gateway_feed.db`, what the club's own trackers have claimed and last said about themselves, read from their gateway. A database of its own, and empty for a club with no tracker gateway. An installation that was already making off-site backups keeps its saved list of sections: tick this one under **Settings → Off-site backup**.
- **Marks, Courses, start/finish line** — `data/marks.json`, `data/courses.json`, `data/start_finish.json`.
- **Polars & Sail charts** — `data/polars/`, `data/sailcharts/`, `data/DefaultSailChart.txt`.
- **Branding Images** — `data/branding/`, including the branding manifest and uploaded club/sponsor logos.
- **Videos** — `data/video_clips/`, containing saved start/finish/manual-horn evidence clips. This option can make a very large ZIP and is not selected by default.

One file in `data/` is in no section and is never restored: `data/installation_id.txt`, the id a tracker gateway knows this PC by. It is in `data/` so that an upgrade, which carries the `data` folder to the new version, keeps it. It is left out of every backup, the off-site one included, because a backup opened on another PC must not make that PC the hut: the gateway answers only the installation it knows. A restore neither writes it nor removes it. See [`TRACKING.md`](TRACKING.md).

Backup ZIPs include a small `race_officer_backup_manifest.json` file describing the app version, creation time, selected sections and file counts. The ZIP member names are stable `data/...` paths so a backup can be restored into a new app folder even if Windows short paths or user names are different.

Restore only replaces the sections ticked on the restore form and present in the uploaded ZIP. Sections not present in the ZIP are skipped. Make a fresh backup before restoring and avoid editing races/settings while a restore is in progress.

**Restoring is admin only** — because it overwrites current data, only administrators see the Restore panel and the server refuses restore requests from race officers. Creating and downloading a backup is available to race officers as well.

**Every database is copied through SQLite's online backup API**, not copied as a file, so a backup taken while the tracker poller and power monitor are writing cannot catch a half-written transaction — nothing has to be stopped to take one. On Windows the temporary copies are explicitly closed before the temporary folder is cleaned up, which avoids the `[WinError 32]` file-in-use error. A database that does not exist yet (a hut that has never used tracking has no `track_positions.db`) is reported as nothing to back up rather than an error.

Restoring one of these puts it back where its module looks for it and reopens it, so the restored file is brought up to the current schema immediately rather than being trusted as-is until the next restart.

Backups are built as a temporary ZIP in `runtime/` and streamed to the browser, then deleted. Anything left behind by an interrupted download is swept by the next backup once it is more than six hours old.

Automated tests cover the close behaviour, the presence of every database in a backup, a full round trip for each, and the default rule that saved videos stay opt-in because they can make very large ZIP files.

## Off-site backup (from v0.238)

A backup downloaded from the Backup/restore page is a copy in the same building as the original. From v0.238 the app can also push an **encrypted copy off-site**, nightly, to Cloudflare R2. Settings &rarr; **Off-site backup**.

It is the *same ZIP*, with the same `data/...` member names, so an off-site copy restores through the same restore as any other backup — there is no second format to keep working. The Backup/restore page can fetch it from the bucket itself (below).

### What to set up

1. In the Cloudflare dashboard, create a **second R2 bucket** for backups, with **no public access**. Do not reuse the bucket that serves public race videos.
2. In Settings &rarr; Off-site backup, enter that bucket name. The account ID and access keys are the ones already in Settings &rarr; Cloud storage (Cloudflare R2); there is only one set to look after.
3. Choose a **passphrase** and record it in the club password manager, next to the admin login.
4. Press **Save and back up off-site now**, and read the result. An unattended 3 am job that has never succeeded is not a backup.

The app **refuses to use the public video bucket** for backups. That bucket is reachable from the public base URL, so an archive in it would be one guessed object key away from being anyone's download — and a backup contains every user account and password hash in the club.

### Encryption

The archive is **AES-256 encrypted before it leaves the hut**, in the WinZip AES format. That is deliberate rather than incidental: **7-Zip or WinRAR will extract the `data/` folder given the passphrase**, with this app not installed and no script to run. A format only this code understood would have made the off-site copy depend on the very thing it exists to survive.

Nothing can open an off-site backup without the passphrase — not the app, not Cloudflare, not the developer. Changing the passphrase does not re-encrypt archives already uploaded, so keep the old one until they have aged out of retention.

### Restoring one

On the Backup/restore page, under **Restore from**, choose **An off-site backup in Cloudflare R2** and pick one from the list: it is what is in the bucket now, newest first, and it is the default whenever the bucket has any. Leave **Backup passphrase** blank to use the one saved in Settings &rarr; Off-site backup, or type it: for a copy made under an older passphrase, or on a new PC where none has been saved. To list the bucket the app needs only the R2 keys (Settings &rarr; Cloud storage) and the bucket name (Settings &rarr; Off-site backup), so a replacement PC can see the club's backups before anything else is set up.

The hut downloads the archive itself, in the background, and the page shows it coming down, then being checked, then restored. That is deliberate: through the relay a page has 90 seconds before Cloudflare gives up, and a backup coming down a busy 4G link can take longer. Leaving the page does not stop it, and coming back shows where it has got to or how it ended.

Before anything is cleared, the download is checked against the size in the bucket's listing and the SHA-256 in the manifest stored beside it, so a download cut off half way, or a damaged object, restores nothing. Only a backup the bucket lists can be fetched. A wrong passphrase is refused *before* anything is deleted — the restore clears the target folders before extracting, so that check is what stops a typo costing you the branding folder. The activity log records the restore, the archive and who started it when it finishes. A restore will not start while the nightly off-site backup is being made, because that job is reading the same files.

**A ZIP from this computer** — the other choice under *Restore from* — is for a backup downloaded from this page, or an off-site archive downloaded from R2 by hand. It is restored as it is uploaded, and is limited by the upload limit (`RO_MAX_UPLOAD_MB`, 64 MB by default); an off-site restore from the bucket is not. Without the app at all, 7-Zip will extract the `data/` folder given the passphrase; copy it in with the app stopped.

### When it runs

Nightly at the configured time (03:15 by default), and **held back** while:

- boats are still racing,
- a start is within the next three hours,
- race videos are still uploading.

The hut is on 4G shared with a caravan park, and start videos have already been lost to Saturday-evening contention. A backup must never be the reason one is lost. A held-back run tries again about twenty minutes later; a failed one waits about forty-five minutes.

Each of those checks is bounded by a time window, which matters more than it looks: an abandoned race sheet left with boats marked `RACING`, or a clip stuck in `uploading` since last season, would otherwise defer the backup every night for ever — and it would look like a deferral rather than a failure.

A backup missed because the PC was switched off at 03:15 (the normal state of a hut PC) is taken when the app next starts, rather than skipped for that day.

### What is included

Everything except the saved videos: the race database and activity log, GPS tracks, hut power history, phone notifications, tracker claims and status, marks/courses/start-finish, polars and sail charts, and branding. Roughly a few tens of megabytes.

**Videos are left out on purpose.** The public web copies are already on R2, so backing them up would pay twice for the same bytes. The consequence is worth stating plainly: those R2 copies are *branded, re-encoded web versions*, so **the unbranded evidence clips on the hut PC are not off-site**. If a particular clip matters as evidence, copy it off by hand.

### Checking it, and retention

- The **dashboard** carries the age of the last success, and says so when the answer is "never" or "40 days". A backup job that quietly stopped months ago is worse than none, because the club believes it has one.
- Settings lists **what is actually in the bucket**, rather than what the app believes it put there.
- Each upload is **verified with a HEAD request** against the expected byte count. An upload that returns success without the bytes arriving is the failure nobody notices until a restore.
- An unencrypted **sidecar manifest** (`....manifest.json`) goes up beside each archive with the sections, file counts, size and SHA-256, so the club can see what is off-site and check a downloaded archive without decrypting anything. It contains counts only, never race data.
- **Retention** keeps the newest 30 archives by default; older ones are removed with their manifests after each successful upload.

Encrypted backups need the `pyzipper` package from `requirements.txt`. Without it the app refuses to run an off-site backup rather than uploading a readable archive.

### Not included yet

The agreed design also called for **a few copies on the relay**, as a second destination. That is not built: it needs a file transport to the relay LXC that does not exist yet. R2 is the off-site half, and the relay would not be an off-site copy on its own — it is one machine, and it is the club's front door.

## Backup before racing

Before racing, back up the whole `data/` folder. At minimum, this includes:

```text
data/race_officer.db
data/track_positions.db  the recorded GPS tracks
data/power_history.db    hut battery/solar history
data/push.db             phones subscribed to notifications, and the push key pair
data/gateway_feed.db     tracker claims and status, for a club with a tracker gateway
data/polars/
data/sailcharts/
data/DefaultSailChart.txt
data/video_clips/        if there are clips you need to keep
data/branding/           if public branding logos have been uploaded
```

## Backup after racing

After racing, back up:

- The whole `data/` folder.
- Exported race/series CSV or HTML results, if saved outside the app.

Do not include `runtime/video/buffer/` in normal backups. It is only the temporary rolling buffer used to create event clips.

## Moving to a new PC

1. Install the same app version on the new PC.
2. Stop the app on both PCs.
3. Copy the old PC's `data/` folder into the new app folder. For a club with a tracker gateway this carries `data/installation_id.txt`, so the gateway takes the new PC for the old one; the old PC must then not be run again with the same folder. A new PC set up from a backup ZIP instead has a new id, and the gateway's operator has to accept it. When the copy is for anything other than replacing the hut PC, delete `installation_id.txt` from it.
4. Check Settings, especially serial ports, camera names, FFmpeg path and weather station network address. These are often PC-specific.

## Resetting the app

To start with a clean database, stop the app and rename or remove `data/race_officer.db`. Keep a backup first.

Packaged releases should not include a development/test `data/race_officer.db`, `runtime/secret_key.txt` or `runtime/initial_admin_password.txt`; those are generated on the race-office PC.

## Windows deployment logs

The Windows deployment scripts write the app log to:

```text
runtime/logs/race_officer.log
```

This file is useful for troubleshooting, but it is not part of the normal race-data backup. Back up `data/`; keep `runtime/` only if you want diagnostics.

---
Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE.
