"""What the release ZIP must not contain.

The packaging script excludes files by suffix, and ".db" does not catch a SQLite
sidecar: "race_officer.db-wal" does not end in ".db". So a developer whose local
database had been in WAL mode shipped data/race_officer.db-wal and -shm in the
v0.241 candidate while the database itself was correctly excluded.

That is worse than untidy. A stale WAL beside a database is replayed over it on
the next open — the same mechanism recorded in core/db.py — so an install could
come up with somebody else's pages laid over a fresh database.

These check the exclusion rules rather than building a 14 MB ZIP.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "build_release_zip.py"

# Literal exclusion constants, read with ast rather than by importing the script:
# importing it would run the packaging and write a 14 MB ZIP.
_LITERAL_RULES = ("EXCLUDE_FILE_SUFFIXES", "EXCLUDE_NAME_CONTAINS", "EXCLUDE_DIRS",
                  "EXCLUDE_FILENAMES")


def _rules():
    tree = ast.parse(_SCRIPT.read_text(encoding="utf-8"))
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in _LITERAL_RULES:
                found[target.id] = ast.literal_eval(node.value)
    missing = set(_LITERAL_RULES) - set(found)
    assert not missing, f"the packaging script no longer defines {missing}"
    return found


def _excluded(name: str) -> bool:
    rules = _rules()
    return (name.endswith(tuple(rules["EXCLUDE_FILE_SUFFIXES"]))
            or any(part in name for part in rules["EXCLUDE_NAME_CONTAINS"])
            or name in rules["EXCLUDE_FILENAMES"])


class TestNoDatabaseEverShips:
    @pytest.mark.parametrize("name", [
        "race_officer.db", "track_positions.db", "power_history.db",
        # Phone notifications: the subscribed phones and the club's private push key.
        "push.db",
    ])
    def test_the_databases_are_excluded(self, name):
        assert _excluded(name)

    @pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
    def test_and_so_are_their_sidecars(self, suffix):
        """The bug: ".db" does not match "race_officer.db-wal"."""
        assert _excluded(f"race_officer.db{suffix}"), \
            f"a stale {suffix} file would be replayed over a fresh install's database"

    @pytest.mark.parametrize("name", [
        "race_officer.db.devcopy", "track_positions.db.devcopy", "power_history.db.devcopy",
        "push.db.devcopy",
    ])
    def test_and_so_are_the_developer_copies_kept_beside_them(self, name):
        """scripts/use_hut_data.py parks the developer's own databases as
        race_officer.db.devcopy while the hut's data is in place. That ends in
        ".devcopy", so ".db" misses it exactly as it missed "-wal" -- and a
        release cut on that machine would ship a whole club database."""
        assert _excluded(name)

    @pytest.mark.parametrize("name", [
        "race_officer.db.before-v0248-finish-fix",   # sitting in data/ right now
        "race_officer.db.bak", "track_positions.db.2026-08-18",
    ])
    def test_and_so_is_a_database_saved_under_any_name_at_all(self, name):
        """Three suffix rules in a row missed a database somebody had renamed, so
        the rule is now the thing rather than the spelling: ".db" anywhere in the
        name means it is one, and no database ships."""
        assert _excluded(name)

    def test_the_runtime_folder_is_excluded_so_no_secret_key_or_password_ships(self):
        """runtime/ holds secret_key.txt and initial_admin_password.txt."""
        assert "runtime" in _rules()["EXCLUDE_DIRS"]

    def test_saved_video_clips_do_not_ship(self):
        assert "video_clips" in _rules()["EXCLUDE_DIRS"]

    def test_a_nested_zip_does_not_ship(self):
        """The repo root holds every previous release ZIP."""
        assert _excluded("pwllheli_ro_mvp_v0_240.zip")


class TestVendorManualsDoNotShip:
    """Two directories of manufacturer PDFs live in the repo as reference material —
    84 MB for the start-hut hardware and 47 MB of tracker protocol manuals. Neither is
    needed to run the app, and together they would be six times the size of everything
    else in the download, over the hut's 4G link.

    EXCLUDE_REL_DIRS is built with os.path.join, so it cannot be read with
    ast.literal_eval like the other rules; assert on the assignment's source instead.
    """

    def _exclude_rel_dirs_source(self):
        source = _SCRIPT.read_text(encoding="utf-8")
        assert "EXCLUDE_REL_DIRS" in source, "the packaging script no longer defines it"
        after = source.split("EXCLUDE_REL_DIRS", 1)[1]
        return after.split("EXCLUDE_FILES", 1)[0]

    @pytest.mark.parametrize("directory", ["hardware", "Trackers"])
    def test_it_is_excluded(self, directory):
        assert f'"{directory}"' in self._exclude_rel_dirs_source()

    def test_the_directories_are_where_the_rule_expects(self):
        """A renamed folder would leave the rule matching nothing, silently."""
        for directory in ("hardware", "Trackers"):
            path = _ROOT / "docs" / directory
            if not path.exists():
                pytest.skip(f"docs/{directory} is not in this checkout")
            assert path.is_dir()

    def test_the_rule_is_applied_to_directories_as_it_walks(self):
        source = _SCRIPT.read_text(encoding="utf-8")
        assert "rel_dir in EXCLUDE_REL_DIRS" in source, (
            "the exclusion list is defined but no longer consulted")


class TestTheRendererShips:
    """scripts/ is developer tooling and does not ship -- except the renderer.

    A render machine is built by unzipping a release like everything else at
    this club. It used to be a git checkout, which meant a second way to
    install the same software and a clubhouse volunteer needing git to set up
    a spare desktop. These guard the one-folder exception, because it is a
    single entry in a rule whose whole purpose is to keep scripts/ out.
    """

    def _source(self):
        return _SCRIPT.read_text(encoding="utf-8")

    def test_scripts_is_no_longer_excluded_wholesale(self):
        assert "scripts" not in _rules()["EXCLUDE_DIRS"], (
            "scripts is back in EXCLUDE_DIRS, which prunes it before the renderer "
            "inside it can be reached")

    def test_the_renderer_is_named_as_the_exception(self):
        source = self._source()
        assert "PARTLY_EXCLUDED_DIRS" in source and "KEEP_REL_DIRS" in source
        assert '"replay3d"' in source, "the kept folder is no longer named"

    def test_the_rest_of_scripts_is_still_turned_away(self):
        """By name now, not by never being walked into."""
        source = self._source()
        assert "_within(str(rel_root), PARTLY_EXCLUDED_DIRS)" in source, (
            "files sitting directly in scripts/ are no longer excluded, and the "
            "walk now descends into it")

    def test_everything_the_renderer_needs_is_in_the_release(self):
        """The two core modules, the typefaces and the setup guide.

        The renderer converts the app's woff2 faces itself; without them the
        film comes out in PIL's default bitmap face and nothing says so until
        somebody watches it.
        """
        for path in ("scripts/replay3d/renderer.py",
                     "scripts/replay3d/build_scene.py",
                     "core/r2.py",
                     "core/replay3d_protocol.py",
                     "static/fonts/plex-mono-600-latin.woff2",
                     "deploy/render_machine/requirements.txt",
                     "deploy/render_machine/README.md"):
            assert (_ROOT / path).is_file(), f"{path} is missing from the repo"

    def test_the_scratch_geotiffs_do_not_ship(self):
        """30 MB of hand-pulled tiles, untracked, in a folder that ships.

        A release built on the machine that once ran the fetch scripts came out
        at 44 MB instead of 14, over the hut's 4G link.
        """
        source = _SCRIPT.read_text(encoding="utf-8")
        after = source.split("EXCLUDE_REL_DIRS", 1)[1].split("EXCLUDE_FILES", 1)[0]
        assert '"dem"' in after, "data/dem is no longer excluded from the release"


class TestNoCredentialsShip:
    """v1.002 went out with deploy/render_machine/renderer.env inside it.

    Live R2 keys and a Mapbox token, in a public GitHub release asset. The file
    was in .gitignore, and that was the whole mistake: this packager walks the
    working tree and has never consulted git, so "not committed" and "not
    published" are different questions and only the rules in the script answer
    the second one.
    """

    def test_dot_env_is_excluded_by_suffix(self):
        assert ".env" in _rules()["EXCLUDE_FILE_SUFFIXES"], (
            "a filled-in .env in the working tree would be packaged again")

    def test_the_example_files_still_ship(self):
        """They end .example, so the suffix rule must not catch them."""
        for path in ("deploy/render_machine/renderer.env.example",
                     "deploy/live_stream/lxc/relay.env.example"):
            p = _ROOT / path
            if not p.exists():
                continue
            assert not p.name.endswith(tuple(_rules()["EXCLUDE_FILE_SUFFIXES"])), (
                f"{path} would be left out of the release, and it is meant to ship")

    def test_nothing_the_packager_would_include_holds_a_secret(self):
        """Walk the tree under the packager's own rules and read what survives.

        The suffix rule is the fix; this is the check that it worked, and it
        would catch a credential file that happens not to be called .env.

        Deliberately narrow: a bare KEY=value assignment whose value looks like
        a real credential. Code reading a key out of the environment, and the
        placeholders in the guides, are not findings -- a check that cries wolf
        on ``os.environ.get`` is one somebody switches off.
        """
        import re

        rules = _rules()
        names = ("R2_SECRET_ACCESS_KEY", "R2_ACCESS_KEY_ID", "R2_ACCOUNT_ID",
                 "MAPBOX_TOKEN", "TUNNEL_TOKEN", "HUT_ACCESS_SECRET", "HUT_ACCESS_ID")
        secret = re.compile(r"^(" + "|".join(names) + r")=([A-Za-z0-9_.-]{20,})$", re.M)
        skip_suffix = (".png", ".jpg", ".jpeg", ".pdf", ".woff2", ".ico", ".mp4",
                       ".tif", ".tiff", ".zip", ".gz", ".example")
        found = []
        for path in _ROOT.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(_ROOT)
            if set(rel.parts[:-1]) & set(rules["EXCLUDE_DIRS"]):
                continue
            if rel.name.endswith(tuple(rules["EXCLUDE_FILE_SUFFIXES"]) + skip_suffix):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for match in secret.finditer(text):
                found.append(str(rel) + ": " + match.group(1) + "=...")
        assert not found, ("the release would carry credentials:" + chr(10)
                           + chr(10).join(found))


class TestOtherClubsDoNotShip:
    """club_configs is tracked, as worked examples for another club, but a hut
    installs Pwllheli's data/ and nothing else. It also holds a development-only
    app (a simulated race, a test login in a text file, plain-http cookies) that
    has no place on a race office PC."""

    def test_the_folder_is_excluded(self):
        assert "club_configs" in _rules()["EXCLUDE_DIRS"]

    def test_the_folder_is_where_the_rule_expects(self):
        """A renamed folder would leave the rule matching nothing, silently."""
        assert (_ROOT / "club_configs" / "liverpool_yc" / "marks.json").is_file()


class TestDevelopmentPlansDoNotShip:
    """plans/ is tracked, for whoever does the work it describes. A plan is not
    documentation for an install: it describes what the app does not do yet."""

    def test_the_folder_is_excluded(self):
        assert "plans" in _rules()["EXCLUDE_DIRS"]

    def test_the_folder_is_where_the_rule_expects(self):
        """A renamed folder would leave the rule matching nothing, silently."""
        assert (_ROOT / "plans" / "isora-tracker-integration.md").is_file()


class TestTheClubHandoutsDoNotShip:
    """docs/ ships, but three files in it are papers for the club rather than
    documentation for an install: the costs document, its printable copy, and
    the note for members and the committee. Pwllheli's spending and plans have
    no place on a hut PC or in another club's download.

    EXCLUDE_FILES is built with Path, so it cannot be read with
    ast.literal_eval; assert on the assignment's source instead.
    """

    HANDOUTS = ("SYSTEM_COSTS.md", "Pwllheli_System_Costs.pdf",
                "What_the_Race_Hut_System_Does_for_the_Club.docx")

    def _exclude_files_source(self):
        source = _SCRIPT.read_text(encoding="utf-8")
        assert "EXCLUDE_FILES = {" in source, "the packaging script no longer defines it"
        return source.split("EXCLUDE_FILES = {", 1)[1].split("}", 1)[0]

    @pytest.mark.parametrize("name", HANDOUTS)
    def test_it_is_excluded(self, name):
        assert f'str(Path("docs") / "{name}")' in self._exclude_files_source()

    @pytest.mark.parametrize("name", HANDOUTS)
    def test_the_file_is_where_the_rule_expects(self, name):
        """A renamed or moved file would leave the rule matching nothing, silently."""
        assert (_ROOT / "docs" / name).is_file()

    def test_the_rule_is_applied_to_files_as_it_walks(self):
        source = _SCRIPT.read_text(encoding="utf-8")
        assert "rel_str in EXCLUDE_FILES" in source, (
            "the exclusion list is defined but no longer consulted")


class TestNothingGitIgnoresShips:
    """v1.011 shipped HutData/Caddyfile -- the relay's live config, with the
    bcrypt hash of its /stats password -- in a public release, the second
    credential to leave this way after renderer.env in v1.002. Both were in
    .gitignore; the packaging never asked."""

    def test_the_folder_of_hut_copies_is_excluded(self):
        assert "HutData" in _rules()["EXCLUDE_DIRS"]

    def test_and_anything_git_ignores_is_left_out(self):
        source = _SCRIPT.read_text(encoding="utf-8")
        assert '"check-ignore", "--stdin", "--no-index"' in source
        assert "(git-ignored)" in source, "an ignored file is reported as left out, not dropped quietly"
