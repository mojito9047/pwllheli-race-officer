import os
_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
import os
import subprocess
import zipfile
from pathlib import Path

SRC = Path(_REPO)
VERSION = (SRC / "VERSION").read_text(encoding="utf-8").strip()
TOP_FOLDER = "pwllheli_race_officer_v" + VERSION.replace(".", "_")
OUT = SRC / f"{TOP_FOLDER}.zip"

# deploy/ ships in the release (deploy/windows install scripts + deploy/live_stream
# relay setup). Only the usual runtime/build junk is excluded.
# HutData is where copies of the hut's own backups and the relay's live config
# are dropped for diagnosis. v1.011 shipped HutData/Caddyfile -- the relay's real
# Caddyfile, with the bcrypt hash of its /stats password -- in a public release.
# club_configs holds other clubs' marks, courses and lines, and a development-only
# simulated race app beside them. They are worked examples for setting the app up
# somewhere else, kept in the repository; a club's installation has its own files in
# data/, and nothing in that folder belongs on a hut PC.
# plans holds working plans for development still to be done. They are kept in the
# repository for whoever does the work, and describe things a club does not have yet.
EXCLUDE_DIRS = {".venv", ".claude", "runtime", "__pycache__", ".pytest_cache", ".git", "video_clips", "odm_frames",
                "HutData", "club_configs", "plans"}
# scripts/ is developer tooling -- PDF builders, screenshot capture, one-off
# analysis -- and does not ship. With one exception: scripts/replay3d is the 3D
# replay renderer, and a render machine is built from a release ZIP like
# everything else at this club rather than from a git checkout. Nobody setting
# up a spare desktop in a clubhouse should need git first.
#
# Two layers rather than one set, because the junk rules above must still win
# inside a kept folder: __pycache__ under scripts/replay3d is still junk.
PARTLY_EXCLUDED_DIRS = {"scripts"}
KEEP_REL_DIRS = {os.path.join("scripts", "replay3d")}


def _within(rel, roots):
    """Is this relative path one of ``roots``, or inside one?"""
    return any(rel == root or rel.startswith(root + os.sep) for root in roots)


def _leads_to_kept(rel):
    """Would pruning here also prune something we mean to keep?"""
    return any(keep == rel or keep.startswith(rel + os.sep) for keep in KEEP_REL_DIRS)
# docs/hardware holds the start-hut vendor PDF manuals (~84 MB). They are reference
# material for physically installing the hut, not needed to run the app, and dominate
# the download — keep them version-controlled in the repo but out of the release ZIP.
EXCLUDE_REL_DIRS = {os.path.join("docs", "hardware"),
                    # docs/Trackers is the same kind of thing: vendor protocol and
                    # command manuals for the GL521M and LL301 trackers (47 MB).
                    # Reference material for configuring the units, not needed to run
                    # the app, and it would more than quadruple the hut's download.
                    os.path.join("docs", "Trackers"),
                    # data/dem is scratch, not data: GeoTIFFs pulled by hand while
                    # the 3D replay was being built (a 9.6 MB elevation tile and two
                    # imagery mosaics, 30 MB together). It is untracked, so a clean
                    # clone has none of it and a developer who once ran those
                    # fetch scripts has all of it -- which is how a release built on
                    # the wrong machine goes from 14 MB to 44 MB over the hut's 4G
                    # link. Nothing installed reads it: the renderer keeps its tiles
                    # under runtime/replay3d/ and fetches what it is missing.
                    os.path.join("data", "dem"),
                    # data/logs is the activity log: who did what, by name. It moved
                    # out of runtime/ so it travels with the data folder at an
                    # upgrade, which put it inside a folder that ships. Whoever builds
                    # the release has their own in there, and it is nobody else's.
                    os.path.join("data", "logs")}
EXCLUDE_FILES = {
    str(Path("data") / "race_officer.db"),
    # What a tracker gateway knows the building PC by (core/gatewayfeed.py).
    # Shipped, every hut that installed the release would call its gateway as
    # the PC the release was built on. Each installation makes its own.
    str(Path("data") / "installation_id.txt"),
    # The club's papers -- the costs document, its printable copy, and the note
    # for members and the committee -- are for people at the club, not for the
    # hut. Nothing installed reads them, and another club installing the app has
    # no use for Pwllheli's spending and plans. They are kept in the repository so
    # they are versioned with the system they describe.
    str(Path("docs") / "SYSTEM_COSTS.md"),
    str(Path("docs") / "Pwllheli_System_Costs.pdf"),
    str(Path("docs") / "What_the_Race_Hut_System_Does_for_the_Club.docx"),
}
# Naming a database by its suffix has now failed three times. ".db" did not catch
# "race_officer.db-wal", and a developer whose database had been in WAL mode shipped
# the sidecar while the database itself was correctly excluded -- a stale WAL beside
# a fresh install is replayed over it, the failure documented in core/db.py. Adding
# "-wal" and friends then did not catch "race_officer.db.devcopy", which
# scripts/use_hut_data.py parks beside the hut's data; and none of them caught
# "race_officer.db.before-v0248-finish-fix", a whole club database that has sat in
# data/ under a name nobody thought to list.
#
# So the rule is the thing itself rather than the spelling: a file with ".db"
# anywhere in its name is a database, whatever has been appended to it, and no
# database ships. Every such file in this repo is one.
EXCLUDE_NAME_CONTAINS = (".db",)
# ".env" is here because a filled-in one shipped in the v1.002 release: the
# render machine's renderer.env, with live R2 keys and a Mapbox token in it.
# It was in .gitignore, which was the mistake -- this script walks the working
# tree and has never consulted git, so "not committed" and "not published" are
# different questions and only the rules in this file answer the second.
# ".env.example" is deliberately not caught: it ends ".example" and is meant to
# ship. Anything holding real credentials must end ".env".
EXCLUDE_FILE_SUFFIXES = (".pyc", ".pyo", ".zip", ".env")
EXCLUDE_FILENAMES = {".DS_Store", "Thumbs.db"}

included = []
excluded_dirs_hit = set()
excluded_files_hit = []

if OUT.exists():
    OUT.unlink()

def git_ignored(paths):
    """Of these repo-relative paths, the ones git ignores -- or None without git.

    Not committed and not published are different questions, and the rules in
    this file have answered the second one alone since renderer.env shipped in
    v1.002. They also failed twice for want of a name nobody had listed: that
    file, and the relay's Caddyfile in v1.011. Both were in .gitignore, so a
    file git ignores is a file somebody decided was not part of the app, and it
    does not ship either -- on top of the rules, never instead of them.
    """
    try:
        listed = "\n".join(p.replace(os.sep, "/") for p in paths)
        result = subprocess.run(["git", "check-ignore", "--stdin", "--no-index"], cwd=SRC,
                                input=listed, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode not in (0, 1):            # 1 is "nothing ignored"
        return None
    return {line.strip().replace("/", os.sep) for line in result.stdout.splitlines() if line.strip()}


# Every file the rules let through, before git is asked about any of them.
candidates = []
for root, dirs, files in os.walk(SRC):
    rel_root = Path(root).relative_to(SRC)
    # prune excluded directories in-place so os.walk doesn't descend into them
    pruned = []
    for d in list(dirs):
        rel_dir = str(rel_root / d) if str(rel_root) != "." else d
        if d in EXCLUDE_DIRS or rel_dir in EXCLUDE_REL_DIRS:
            pruned.append(d)
            dirs.remove(d)
        elif _within(rel_dir, PARTLY_EXCLUDED_DIRS) and not _leads_to_kept(rel_dir):
            pruned.append(d)
            dirs.remove(d)
    for d in pruned:
        excluded_dirs_hit.add(str(rel_root / d))

    for f in files:
        rel_path = rel_root / f if str(rel_root) != "." else Path(f)
        rel_str = str(rel_path)
        # We now walk into scripts/ for the renderer, so the files sitting
        # directly in it have to be turned away by name rather than by
        # never being reached.
        if (_within(str(rel_root), PARTLY_EXCLUDED_DIRS)
                and not _within(str(rel_root), KEEP_REL_DIRS)):
            excluded_files_hit.append(rel_str)
            continue
        if rel_str in EXCLUDE_FILES:
            excluded_files_hit.append(rel_str)
            continue
        if (f in EXCLUDE_FILENAMES or f.endswith(EXCLUDE_FILE_SUFFIXES)
                or any(part in f for part in EXCLUDE_NAME_CONTAINS)):
            excluded_files_hit.append(rel_str)
            continue
        candidates.append(rel_path)

ignored = git_ignored([str(c) for c in candidates])
if ignored is None:
    print("WARNING: git could not be asked which files it ignores; packaging on the rules alone.")
    ignored = set()
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as zf:
    for rel_path in candidates:
        rel_str = str(rel_path)
        if rel_str in ignored:
            excluded_files_hit.append(rel_str + " (git-ignored)")
            continue
        zf.write(SRC / rel_path, str(Path(TOP_FOLDER) / rel_path))
        included.append(rel_str)

print(f"VERSION: {VERSION}")
print(f"Top folder: {TOP_FOLDER}")
print(f"Files included: {len(included)}")
print(f"Directories excluded: {sorted(excluded_dirs_hit)}")
print(f"Files excluded: {excluded_files_hit}")
print(f"Output zip: {OUT} ({OUT.stat().st_size / 1024 / 1024:.2f} MB)")
