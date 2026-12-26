"""Take every race-office picture in the guides, from the guide demo.

    python scripts/guide_demo.py --live 98 --minutes-in 60     (in another shell)
    .venv/Scripts/python scripts/capture_admin_screens.py      all of them
    .venv/Scripts/python scripts/capture_admin_screens.py s_video_1 02_dashboard

One script and one source, so a page that changes is one command away from being
right in all four guides. It replaced ten scripts that each needed a different
database, several of which pointed at a working copy with real settings in it.

It refuses to run against anything but the demo: the address is fixed and the
password is read from the demo's own folder. Each picture is framed on the
element it is of, never on pixel offsets, and a picture whose element has gone is
an error rather than a skip.
"""
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
DEMO = HERE.parent / "runtime" / "guide_demo"
BASE = f"http://127.0.0.1:{os.environ.get('RO_PORT', '5075')}"
DB = DEMO / "data" / "race_officer.db"
SHOTS, REF = HERE / "screenshots", HERE / "ref_screens"
SAILED, LIVE, PURSUIT = 1, 98, 51      # race ids in the demo
README_RACE = 101                      # finishes waiting to be confirmed
PAD = 12
WANTED = set(sys.argv[1:])
# A real tracker number is 15 digits; the demo's all end 00000NN.
REAL_ID = re.compile(r"(?<![\d.])\d{15}(?!\d)")


def wanted(*names):
    return not WANTED or any(n in WANTED for n in names)


class Camera:
    def __init__(self, page):
        self.page = page

    def go(self, path, wait=900, js=""):
        self.page.goto(BASE + path, wait_until="load")
        if "/login" in self.page.url:
            raise SystemExit("not logged in")
        # The top bar is sticky, and paints itself over whatever is framed below it.
        self.page.add_style_tag(content=".topbar, .settings-actions, .save-bar {position: static !important}")
        self.page.wait_for_timeout(wait)
        if js:
            self.page.evaluate(js)
            self.page.wait_for_timeout(500)
        self.page.evaluate("window.scrollTo(0, 0)")
        self.page.wait_for_timeout(150)

    def check(self):
        text = self.page.evaluate("document.body.innerText + [...document.querySelectorAll('input')].map(e => e.value).join(' ')")
        real = [n for n in REAL_ID.findall(text) if not n[8:].startswith("00000")]
        if real:
            raise SystemExit(f"{len(real)} real tracker number(s) on {self.page.url}")

    def whole(self, folder, name, full=True, height=None):
        if not wanted(name):
            return
        self.check()
        clip = {"x": 0, "y": 0, "width": self.page.viewport_size["width"], "height": height} if height else None
        self.page.screenshot(path=str(folder / f"{name}.png"), full_page=full or bool(clip), clip=clip)
        print("saved", name)

    def part(self, folder, name, js, max_height=None, pad=PAD):
        """js: an expression giving [first element, last element]."""
        if not wanted(name):
            return
        self.check()
        box = self.page.evaluate("""() => { const [a, b] = %s; if (!a || !b) return null;
            const p = a.getBoundingClientRect(), q = b.getBoundingClientRect();
            const x = Math.min(p.left, q.left);
            return {x: x + scrollX, y: p.top + scrollY, width: Math.max(p.right, q.right) - x, height: q.bottom - p.top}; }""" % js)
        if not box or box["height"] < 40:
            raise SystemExit(f"{name}: nothing to frame on {self.page.url}")
        clip = {"x": max(0, box["x"] - pad), "y": max(0, box["y"] - pad),
                "width": box["width"] + 2 * pad, "height": min(box["height"], max_height or 1e9) + 2 * pad}
        self.page.screenshot(path=str(folder / f"{name}.png"), clip=clip, full_page=True)
        print("saved", name)


def tab(name):
    return f"document.querySelector('[data-tab=\"{name}\"]').click()"


def section(heading):
    """From a heading to the element before the next of the same or higher level."""
    return """(() => { const all = [...document.querySelectorAll('h2,h3,h4')];
        const h = all.find(e => e.textContent.trim().startsWith(%r)); if (!h) return [null, null];
        const next = all.slice(all.indexOf(h) + 1).find(e => e.tagName <= h.tagName);
        const range = document.createRange(); range.setStartBefore(h);
        next ? range.setEndBefore(next) : range.setEndAfter(h.parentElement);
        const wide = h.parentElement.getBoundingClientRect(), r = range.getBoundingClientRect();
        const end = next ? next.getBoundingClientRect().top - 14 : wide.bottom;
        const box = {left: wide.left, right: wide.right, top: h.getBoundingClientRect().top, bottom: end};
        return [{getBoundingClientRect: () => box}, {getBoundingClientRect: () => box}]; })()""" % heading


def sql(*statements):
    db = sqlite3.connect(DB, timeout=30)
    with db:
        for text, values in statements:
            db.execute(text, values)
    db.close()


def race_row(race):
    db = sqlite3.connect(DB)
    row = db.execute("SELECT start_time, postponed_at, postponement_kind, postponement_ends_at FROM races WHERE id = ?", (race,)).fetchone()
    entry = db.execute("SELECT id, status, finish_time FROM entries WHERE race_id = ? ORDER BY id LIMIT 1", (race,)).fetchone()
    db.close()
    return row, entry


SET_RACE = "UPDATE races SET start_time = ?, postponed_at = ?, postponement_kind = ?, postponement_ends_at = ? WHERE id = ?"


def main():
    password = (DEMO / "password.txt").read_text(encoding="utf-8").strip()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
        cam = Camera(page)

        page.goto(BASE + "/login", wait_until="load")
        page.wait_for_timeout(300)
        if wanted("crop_login"):
            box = page.locator("main .card, .login-card, form").first
            box.screenshot(path=str(SHOTS / "crop_login.png"))
            print("saved crop_login")
        page.fill('input[name="username"]', "admin")
        page.fill('input[name="password"]', password)
        page.click('button[type="submit"]')
        page.wait_for_load_state("load")

        # --- Dashboard
        cam.go("/admin", 3500)
        cam.whole(SHOTS, "02_dashboard")
        for name, card in (("dash_battery_warning", "trackerBatteryCard"), ("dash_versions", "versionsCard"),
                           ("s_power_card", "powerCard")):
            el = f"document.getElementById('{card}')"
            page.evaluate(f"{el}.style.alignSelf = 'start'")      # or it is as tall as its neighbours
            cam.part(SHOTS if name == "dash_battery_warning" else REF, name, f"[{el}, {el}]", pad=0)

        # --- Series
        cam.go("/admin/series")
        cam.whole(SHOTS, "03_series_list", full=False)
        cam.go("/admin/series/1")
        cam.whole(SHOTS, "04_series_detail_top", full=False)
        if wanted("06_series_detail_results"):
            page.evaluate("[...document.querySelectorAll('h2,h3,h4,summary')].find(h => /^Series results/i.test(h.textContent.trim())).scrollIntoView()")
            page.wait_for_timeout(300)
            cam.whole(SHOTS, "06_series_detail_results", full=False)
        page.evaluate("document.querySelector('main details').open = true")
        page.wait_for_timeout(400)
        cam.part(SHOTS, "crop_classes", section("Series discards"))
        cam.part(SHOTS, "crop_classes2", section("Rating-band classes"))
        cam.part(SHOTS, "crop_startplan", "[[...document.querySelectorAll('h3,h4')].find(h => h.textContent.trim() === 'Default start plan'),"
                 " [...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Save series')]")
        cam.go("/admin/series/1/publish.html")
        cam.whole(SHOTS, "13_publish_html", full=False)

        # --- New race
        cam.go("/admin/race/new", 400)
        cam.whole(SHOTS, "07_new_race_form", full=False)
        page.select_option("#raceType", "pursuit")
        page.wait_for_timeout(300)
        cam.whole(SHOTS, "pursuit_new_race")

        # --- A race sheet
        race = f"/admin/race/{SAILED}"
        cam.go(race, js=tab("tab-entries"))
        cam.whole(SHOTS, "09_race_tab2_entries")
        cam.go(race, js=tab("tab-admin"))
        cam.whole(SHOTS, "11_race_tab4_finish")
        cam.go(race, js=tab("tab-results"))
        cards = "[...document.querySelectorAll('#tab-results .result-card')]"
        cam.part(SHOTS, "crop_results_top", f"(c => [c[0], c[Math.ceil(c.length / 2) - 1]])({cards})")
        cam.part(SHOTS, "crop_results_bottom", f"(c => [c[Math.ceil(c.length / 2)], c[c.length - 1]])({cards})")

        # The start console with a start to come, then with AP flying. The race is
        # put back afterwards.
        if wanted("10_race_tab3_start", "race_tab_start_postponed", "crop_course_top"):
            before, entry = race_row(SAILED)
            now = datetime.now().replace(second=0, microsecond=0)
            warning, down = (now + timedelta(minutes=m) for m in (8, 7))
            try:
                sql(("UPDATE entries SET status = 'RACING', finish_time = NULL WHERE id = ?", (entry[0],)),
                    (SET_RACE, (warning.isoformat(), None, None, None, SAILED)))
                cam.go(race)
                pane = "document.getElementById('tab-course')"
                cam.part(SHOTS, "crop_course_top", f"[{pane}.querySelector('.section-head'), {pane}.querySelector('form.wide-form')]")
                cam.go(race, js=tab("tab-start"))
                cam.whole(SHOTS, "10_race_tab3_start")
                sql((SET_RACE, (warning.isoformat(), now.isoformat(), "AP", down.isoformat(), SAILED)))
                cam.go(race, js=tab("tab-start"))
                page.wait_for_timeout(1200)
                cam.whole(SHOTS, "race_tab_start_postponed")
            finally:
                sql((SET_RACE, (*before, SAILED)),
                    ("UPDATE entries SET status = ?, finish_time = ? WHERE id = ?", (entry[1], entry[2], entry[0])))

        # --- The README's race sheet: a wider window, saved at three quarters
        if wanted("readme_race_sheet"):
            page.set_viewport_size({"width": 1600, "height": 900})
            cam.go(f"/admin/race/{README_RACE}", 1500, tab("tab-admin"))
            cam.whole(HERE.parent / "docs" / "images", "readme_race_sheet", full=False)
            path = HERE.parent / "docs" / "images" / "readme_race_sheet.png"
            with Image.open(path) as im:
                small = im.convert("RGB").resize((1200, 675), Image.LANCZOS)
            small.save(path, optimize=True)
            page.set_viewport_size({"width": 1440, "height": 900})

        # --- The race being sailed now
        live = f"/admin/race/{LIVE}"
        cam.go(live, 6000)
        cam.part(SHOTS, "crop_course_bottom", "[document.querySelector('details.course-chart-details'), document.getElementById('raceLegAnalysisTable')]")
        cam.part(SHOTS, "race_track_map", "(e => [e, e])(document.querySelector('details.course-chart-details'))", pad=0)
        cam.part(SHOTS, "race_track_leaderboard", "(e => [e, e])(document.getElementById('raceFleet'))", pad=0)
        cam.go(live, js=tab("tab-shorten"))
        cam.whole(SHOTS, "race_tab_shorten")

        # --- A pursuit race, part way down its start ladder
        if wanted("pursuit_start_console"):
            db = sqlite3.connect(DB)
            entries = db.execute("SELECT id, start_time_override FROM entries WHERE race_id = ? AND start_time_override IS NOT NULL", (PURSUIT,)).fetchall()
            was = db.execute("SELECT start_time FROM races WHERE id = ?", (PURSUIT,)).fetchone()[0]
            db.close()
            shift = (datetime.now() - timedelta(minutes=9)).replace(second=0, microsecond=0) - datetime.fromisoformat(was)
            sql(("UPDATE races SET start_time = ? WHERE id = ?", ((datetime.fromisoformat(was) + shift).isoformat(), PURSUIT)),
                *[("UPDATE entries SET start_time_override = ?, status = 'RACING', finish_time = NULL, pursuit_position = NULL WHERE id = ?",
                   ((datetime.fromisoformat(t) + shift).isoformat(), i)) for i, t in entries])
            cam.go(f"/admin/race/{PURSUIT}", 1500, tab("tab-start"))
            page.wait_for_timeout(1000)
            cam.whole(SHOTS, "pursuit_start_console", height=1300)

        # --- Boats, trackers, hut power, backup, activity log
        cam.go("/admin/boats", 400)
        cam.whole(SHOTS, "14_boats_list", full=False)
        cam.whole(REF, "boats_list", full=False)
        cam.go("/admin/boats/new", 400)
        cam.whole(REF, "boat_form")
        cam.go("/admin/trackers", 3500)
        cam.part(SHOTS, "trackers_page", "(e => [e, e])(document.querySelector('section.card'))", pad=0)
        cam.go("/admin/backup", 400)
        cam.whole(REF, "backup_restore")
        cam.go("/admin/settings/activity-log", 400)
        cam.whole(SHOTS, "activity_log", full=False)
        if wanted("s_power_history"):
            page.set_viewport_size({"width": 1440, "height": 1130})
            cam.go("/power/history", 1400)
            page.select_option("#powerHistoryRange", "1440")
            page.wait_for_timeout(1600)
            box = page.locator("#powerHistoryCanvas").bounding_box()
            page.mouse.move(box["x"] + box["width"] * 0.62, box["y"] + box["height"] * 0.5)
            page.wait_for_timeout(400)
            cam.whole(REF, "s_power_history", full=False)
            page.set_viewport_size({"width": 1440, "height": 900})

        # --- Marks & lines
        cam.go("/admin/marks", 3500)
        cam.part(REF, "marks_map", "[document.querySelector('.marks-lines .tab-nav'), document.getElementById('marksHint')]", pad=4)
        rows = "[...document.querySelectorAll('#tab-marks table tr')]"
        add = "[...document.querySelectorAll('h2,h3,h4')].find(e => e.textContent.trim().startsWith('Add a mark')).closest('form, .card, section, div')"
        cam.part(REF, "marks_top", f"[{rows}.slice(-6)[0], {add}]")
        compound = f"{rows}.filter(r => /^\\s*(Y|A|Ya|Yb|Aa|Ab)\\s/.test(r.innerText))"
        cam.part(REF, "marks_compound", f"(c => [c[0], c[c.length - 1]])({compound})")
        if wanted("marks_edit"):
            page.evaluate("document.querySelectorAll('details.mark-edit')[2].open = true")
            page.wait_for_timeout(300)
            cam.part(REF, "marks_edit", "(d => [d.closest('tr').previousElementSibling || d, d])(document.querySelectorAll('details.mark-edit')[2])")
        if wanted("marks_lines"):
            page.evaluate("window.scrollTo(0, 0)")
            page.click('.marks-lines .tab-button[data-tab="tab-lines"]')
            page.wait_for_timeout(3000)
            page.query_selector("#lineList li, #lineList button, #lineList a").click()
            page.wait_for_timeout(1500)
            cam.part(REF, "marks_lines", "[document.getElementById('tab-lines'), document.querySelector('#tab-lines .ml-actions')]", pad=2)
        if wanted("marks_ping"):
            # A phone in a RIB, a little way off mark 2.
            phone = browser.new_context(viewport={"width": 430, "height": 860}, device_scale_factor=2, storage_state=page.context.storage_state(),
                                        permissions=["geolocation"], geolocation={"latitude": 52.87345, "longitude": -4.42600, "accuracy": 5})
            ping = phone.new_page()
            ping.goto(BASE + "/admin/marks/ping", wait_until="load")
            ping.wait_for_timeout(1500)
            ping.select_option("select", "2")
            ping.wait_for_timeout(600)
            ping.add_style_tag(content=".ping-diag {display: none}")       # the demo's own address
            ping.screenshot(path=str(REF / "marks_ping.png"), full_page=True)
            phone.close()
            print("saved marks_ping")

        # --- Settings, one section open at a time
        cam.go("/admin/settings", 800)
        for name, ident in (("s_users", "users"), ("s_branding", "branding"), ("s_hardware", "hardware"), ("s_power_settings", "power"),
                            ("s_gps_tracking", "gps-tracking"), ("s_weather", "weather"), ("s_r2", "r2"),
                            ("s_offsite", "offsite-backup"), ("s_rating", "rating-sources"), ("s_polars_top", "polars"), ("video", "video")):
            page.evaluate("i => document.querySelectorAll('.settings-section').forEach(s => s.open = s.id === i)", ident)
            page.wait_for_timeout(250)
            page.evaluate("window.scrollTo(0, 0)")
            el = f"document.getElementById('{ident}')"
            if ident != "video":
                cam.part(SHOTS if name == "s_gps_tracking" else REF, name, f"[{el}, {el}]", pad=0,
                         max_height=720 if name == "s_polars_top" else None)
                continue
            group = "[...document.querySelectorAll('#video h4')].find(h => h.textContent.trim().startsWith('%s')).parentElement"
            for shot, first, last in (("s_video_1", "Camera input", "Live preview"), ("s_video_2", "Public video", "Public video"),
                                      ("s_video_3", "Camera zoom", "Public live stream")):
                cam.part(REF, shot, f"[{group % first}, {group % last}]")
        browser.close()


if __name__ == "__main__":
    main()
