# Public competitor page

The public competitor pages are read-only pages intended for competitors, spectators or a second screen. Race-office/admin pages live under `/admin` and remain behind login.

## The look

The competitor home page, the race page and the clubhouse display share the race chart's look: night-blue bands with a red rule, capitals for headings, yellow for the open tab, the main button and first place. Results, entries and course legs stay dark on white, because they are read outdoors on a phone. The header is one dark row, the club's burgee and name in Welsh and English, and the race's own band runs on from it across the whole window. The page behind the white sheets is sea blue. A club that has uploaded a banner keeps a white header, since banners are drawn for white.

## Opening the page

The simplest public address is the site root:

```text
/
```

On Cloudflare this means competitors can use the bare hostname, for example:

```text
https://pro.pwllhelisailingclub.org
```

That redirects to the default competitor landing page:

```text
/public/current
```

The landing page shows the club's burgee and name, the current series, the list of races in that series, a direct **Current race** button, current hut wind, wind history and an optional live camera view.

The **Current race** button opens the race page that *follows the current race*:

```text
/public/race
```

A specific race can also be opened directly, pinned to it:

```text
/public/race/<race_id>
```

**The difference matters on the water (v0.277).** A competitor opens the current race from a
phone, sails it and finishes; the race officer finishes the fleet and starts the next race. On a
pinned page they stay on the race they have just sailed until they think to go back to the home
page and press the button again &mdash; which is not something to work out one-handed on a wet
phone. The unpinned page moves on by itself, says on its face that it will, and offers a link to
stay put. It is the same distinction `/bar` and `/bar/<id>` already draw for the clubhouse
television.

Nothing new drives it. The race page already polls a state signature every two seconds and
reloads when it changes; the unpinned page polls `/public/race/state`, whose signature covers the
race id, so the race officer moving on looks to the page exactly like a course change. The
positions and track endpoints stay pinned to the race being rendered &mdash; they are fetched
between reloads, and following the current race there would draw one race's boats over another's
course until the page noticed. A pinned page that is *not* the current race says so and offers
the way across; on the following page the explanation is behind the `?` beside the race name,
because three lines of it pushed the header off a phone.

**Where the reload lands.** The open tab is remembered in the URL as a `#fragment`, and a browser
honours a fragment before the page's own script runs &mdash; so every reload arrived at the
*tabs*, wherever the viewer actually was: scrolled up to the countdown when the course changed,
you were thrown down to the chart and never saw the course board or the clock change. The tab now
moves to a `?tab=` parameter on every state reload (dropped once read), so there is no anchor to
jump to, and the page lands deliberately: **a different race at the top**, because the header is
the news; **the same race exactly where the viewer was**, carried in `sessionStorage`, keyed by
race, cleared on a race change and read once. Without storage the page opens at the top.

The same page serves phones, tablets and PCs (see **Phones and tablets** below); the older `/public/mobile/...` addresses still work and redirect here.

## Competitor landing page

The default competitor page is designed as the page to share publicly. The top of the page — the race-information header — carries the current race name, its first start, a **Current race** button, and two instruments. It is one slim band, so the list of races starts near the top: on one line on a computer, and on a phone the title, then the wind beside the race's status, then the button. A small **cog** at the top of the page opens **Settings**: notifications where the club has switched them on, the favourite boats with a **Clear** button, and the offer to add the pages to the home screen. Those used to be lines of their own on every page; they are now in one place and out of the way everywhere else.

- The **wind dial**: the same analog TWD/TWS instrument the race officer sees on the dashboard (`templates/partials/wind_gauge.html` driven by `static/wind_gauge.js`, refreshing from `/api/weather/current` every 5 seconds). It is deliberately *not* wired to the weather-station status line, so raw station errors stay off the public page; it is small here, an arrow for the direction, so the direction and speed are written beside it in figures; with no wind available they simply read `—`. The Wind tab has the detail and the history.
- The **countdown** to the current race's first start, in the same words as the race page (*Counting down* / *Race started* / *Race finished* / *Start not set*). It is calculated in the browser from the server-rendered start time. With no current race, no countdown is shown.

  **It keeps up with the race office (v0.251).** Because that start time is rendered once by the server, this page used to sit on *Start not set* with a dead clock until somebody reloaded it — at the one moment everybody has it open. It now asks `/public/current/state` every five seconds for a single hash of what it was rendered from (the current race, its start, its course, the race list) and reloads when it changes. The endpoint answers nothing but `{"ok", "signature"}`.

### When the race officer changes something mid-race

Every public view is rendered once and then keeps itself up to date, so anything the server writes into the page needs telling. Three faults here were reported from the hut within a day of each other, all the same shape:

- **A shortened course** did not reach the competitor page or the clubhouse display. The race page polls a signature and reloads on a change, but shortening changed nothing in it: the sequence in that signature comes from the *unshortened* course, and the shorten columns were absent. Fixed by putting them in.
- **A start time set** did not reach the clubhouse display, whose state poll only watched the camera window and whether the current race had moved on.
- **Neither reached anybody on the Chart tab.** A reload throws away where a viewer had scrubbed the replay to, so the page holds one back while the chart is open — and it used to hold it for as long as the tab was open at all, on the reasoning that a replay of a finished race cannot go stale. The chart is exactly where somebody watches a race in progress. It now holds the reload only while the viewer has actually **wound back into the past**; at the live edge, or with no track loaded at all, it reloads.

Below the header the page is **three tabs**:

- **Races** — one calendar year's races, grouped into their series, with a tab for each year that has any. It opens on this year, or on the last year that had races until the new one has its first. A series sailed over New Year is shown whole under both years, and `/public/current?year=2026` links straight to a year. Each series is a rolled-up section showing its name and race count; they all start rolled up, the **current series first**, and the **current race is highlighted** inside it. One that has been opened stays open when the page refreshes itself. Races that are not in a series are collected into a final group. Each row gives the first start, status, entry count and a link to the race page.
- **Wind** — current start-hut TWD, TWS and gust, plus a **tall wind-history plot** (the tab gives it the height that the old stacked layout could not). The plot uses seven labelled vertical scale positions for TWD and TWS, and shows TWS as horizontal bars starting from 0 kt. History length is selectable from 5 to 60 minutes.
- **Live camera** — the hut camera view. It **starts when the tab is opened** (there is no longer a *Show live camera* checkbox) and stops when the viewer leaves the tab or backgrounds the page, so an idle viewer costs the hut no camera traffic. The card deliberately avoids showing detailed recorder/source messages to competitors.

  When a **live-stream URL** is configured (Settings → Video recording → *Public live stream page*), the tab shows **branded snapshots first and then the live stream**. The relay's stream runs on demand, so the first viewer waits while MediaMTX spins the camera up; rather than sit on a black player, the panel keeps refreshing the snapshot and swaps to the stream once it reports that it is playing. The stream is the relay's own watch page embedded in the panel, so there is one player to maintain. Snapshot refreshing stops as soon as the video takes over, and leaving the tab removes the player so the relay can drop the stream. On a phone the video fills the width of the screen (the panel drops its surrounding chrome). There is no separate *Watch live* button on the home page — the panel itself is the live view; the race page keeps a *Watch live* link in its footer. Without a live-stream URL the tab behaves exactly as before: snapshots only.

If the current race is not assigned to a series, the page still shows the current race button, and the group holding the current race comes first.

## Specific race page

The page is organised into **tabs** below the race header, so it stays short — especially on a phone. The race name with its series in small text, the first start, the number of a fixed course, the course sequence, the flag panel and the countdown sit above the tabs, in as little height as they fit in, and are always visible.

While the race is on there are three: **Entries** (or **Start times** for a pursuit race), **Chart** and **Course analysis** &mdash; and, where the hut has a camera, a fourth, **Start photo** (v1.014). Once every boat has stopped racing, **Provisional results** takes the place of **Entries**: every boat on the entries list is in the results with its class, its rating and its status, so after the finish the list was the same boats again with less to say. A pursuit race keeps its **Start times**, which its results do not show. Chart and Course analysis stay as a record of the race. **The page opens on the Chart**, before, during and after the race: it is what people come to look at. (The live handicap-corrected order during a race is the **Leaderboard** under the chart, next to the boats it is about; the *Provisional results* tab holds the result. That tab was called *Leader board* until November 2026, and two things with one name on one page was one too many.)

**Start photo** holds the camera's own 3840 x 2160 still taken at each start signal, with the start line drawn from the pole to the outer distance mark and the club logo. It appears a few seconds after the gun &mdash; during the race, unlike the start and finish videos &mdash; and the page reloads itself to show it — so leave a phone on the **Start photo** tab before the gun and the photo arrives on its own, scrolled into view. Tapping it opens the full-size photo to zoom in on. It is an early guide only; the race officer's calls stand. See [`VIDEO_RECORDING.md`](VIDEO_RECORDING.md#start-photo-v1014).

The selected tab is remembered in the page address (`#ptab-entries`, `#ptab-chart`, `#ptab-analysis`, `#ptab-startphoto`, `#ptab-results`), so a link can point at a particular tab. A link to `#ptab-entries` on a race that has finished opens the results, which is where somebody sitting on Entries finds themselves when the last boat finishes.

The specific race page shows race-level information before and during racing:

- Race name and summary.
- The first start (the warning is five minutes before it) and the race timer/status. A pursuit race gives its finish signal too.
- Dynamic flag panel using the current signal plan.
- An **Entries** list showing each boat in the race: boat name, sail number, class, IRC rating, YTC rating and current status. This is shown above the course analysis while the race is in progress and is hidden once every competitor has finished (the same behaviour as the course analysis), so the results take its place. The ratings shown are the per-race entry rating snapshots.
- Course chart and course sequence.
- Compound marks such as `Y` and `A` remain compact in the public course sequence, but the course chart and leg analysis draw/analyse their physical corner marks.
- Course leg analysis when available. Hut wind is shown in the course-analysis controls rather than repeated in the race-information box.
- If the race officer **shortens the course**, a **Shortened course** banner appears naming the mark to finish at, Code flag **S** (blue square on white) shows in the flag panel until all boats stop racing, and the course chart is redrawn to end at that mark with a dashed line straight to the finish.
- **GPS boat positions** while the race is on and tracking is enabled: each tracked boat is drawn on the course chart as a hull in plan view, turned to its COG, in the same colour as its track, with its name and speed beside it; and the Entries list gains **Marks / Next / To go / SOG / Fix** columns showing how far round the course each boat is, refreshing every few seconds. A boat with no tracker shows dashes and *No tracker*. This is the order **on the water** — not corrected for handicap. Nothing appears when GPS tracking is switched off in Settings. See [`TRACKING.md`](TRACKING.md).
- **A corrected-time leaderboard while the race is on**, under the chart. The **Leaderboard** picker offers *Line honours* — the order on the water, as above — or *IRC corrected* / *YTC corrected*, either overall or narrowed to one rating class. It opens on *IRC corrected*, or *YTC corrected* when no boat has an IRC rating, or *Line honours* when no boat has either and for a pursuit race. Until the first estimates, ten minutes after the start, the order on the water is shown in its place and a line under the board says so. Only the systems the fleet is actually rated in are offered, and the class filter only appears when the race has classes.

  For a boat still racing the app has to **project a finish time**, and there is no single honest way to do it, so the competitor chooses the method:

  - **Average pace since the start** *(the default)* — how much of the course the boat has covered, and how long that has taken. Nothing else comes into it: no wind, no polar.
  - **Recent pace (last 20 minutes)** — how fast the boat has actually been closing on the finish lately, carried over the distance it has left. This is the one that notices a boat parking, and the jumpiest.
  - **Polar pace factor** — how the boat's time so far compares with the *target* time for the legs it has sailed, applied to the legs it has not. The only method that knows the legs ahead are a different point of sail from the legs behind. It needs a wind, and the only wind the club measures is on the hut.

  **Whichever method is picked drives the order *and* the times printed beside it.** A board whose ranking came from one estimator and whose finish times came from another would contradict itself as you read down it.

  The simplest method is the default, and the reason is not that it is the most accurate — it is not. Its errors are much the same for every boat at any given moment, because the whole fleet has just sailed the same slow beat or the same fast reach. A leaderboard ranks boats *against each other*, so an error they all share cancels out, while a per-boat one moves the order about. Over the night race of 8 August it had the finishing order right in 99% of the race against 63-83% for the alternatives, despite a larger error on each individual boat's finish time.

  The rating is then applied — `x TCC` for IRC, `x 1000 / YTC` for YTC — by the same code the published results use, so a live board and the final result cannot disagree. A boat that has already finished shows its **real** elapsed time, not a projection.

  Some things are deliberately withheld rather than guessed. **Nothing is estimated for the first ten minutes of racing** — the usual convention on race trackers, and sound, because before the first mark a boat's pace is mostly which end of the line it started. A boat whose tracker has been quiet for three minutes, or that is sailing *away* from its next mark, is listed without a position rather than projected from bad data. An estimate implying the boat will crawl the rest of the course is dropped rather than shown. Every corrected board is captioned as an estimate, not a result.

  Those ten minutes are counted **from the gun**, and so is the chart's own elapsed clock, so ten minutes on the clock is ten minutes of racing. The replay *window* opens at the warning signal five minutes earlier; the clock used to count from there, which made the estimates look five minutes late when they were not.

  **Boats are compared as at the same moment.** Trackers do not report together — one boat's may speak every two seconds and another's every minute — so ranking each boat's last known position against the others compares them at different times, and at 6 knots two minutes of that is 400 m. That is enough to invert an order, and it was why the board could be seen swapping boats round while nothing on the water was changing. Each boat is now carried forward from its last report on its last known course and speed, to the moment on screen. A boat unheard from for three minutes is left where it last actually was, and shown as stale.

  The picker works in the replay too, so the corrected order can be watched changing through a race already sailed.

- **A wind gauge on the chart, following the playback.** The same dial the race office and the landing page carry, floated transparently in the chart's top corner. Direction and speed are the dial's two readouts; the **gust** is a marker on the speed scale rather than a caption, because it is a reading of the same quantity as the speed needle and belongs on the same scale — and it appears only when it is actually gusting. It is driven by the replay clock rather than by the live poll: wind it back to the start and the gauge shows the wind at the start. The wind through a race comes down with the track (one reading every 30 seconds), so there is no request per frame — the same arrangement as the order on the water beside it.

  Two honest limits are on the face of it. The caption says **Wind at the hut**, because that is what the club measures and it is not the wind where the boats are once a course rounds a headland. And a reading more than ten minutes older than the moment on screen is not shown at all: the gauge disappears rather than presenting a stale reading as current, which is how the board already treats a boat whose tracker has gone quiet.

- **Tap a boat for its details.** Tapping a boat on the chart, or its row in the leaderboard, opens a **card** for that boat, rings it on the chart and dims every other boat's track. The card reads at the moment the chart is showing, so it follows the replay as well as the live race: place on the water, next mark, distance to go, speed and heading, **VMC**, distance **sailed**, the estimated elapsed and corrected times, and the two nearest boats, each of which can be tapped to move the card to that boat. Above the readings it says what the boat is: design, club, class and ratings. It does **not** show the owner's name, which the race office holds and a public page has no business printing beside where a boat is.

  The card has four buttons. **Follow** keeps the boat in view as it moves: the chart shifts only when the boat nears the edge, and dragging the chart stops it. **Finish video** opens that boat's finish, once there is one to watch. **Share** hands over a link to this race with this boat already picked out (`?boat=` and the sail number), through the phone's own share sheet where it has one. **✕** closes the card. On a phone the card opens small, across the bottom of the chart, with the first four readings; **More** opens the rest. It stands aside while the leaderboard is rolled up.

- **Favourite boats.** A **☆** beside a boat, on the card, in the leaderboard and in the Entries and results tables, makes it a favourite. A favourite carries a **★** on the chart, its rows are flagged, and when a favourite is sailing in the race the page opens with it already picked out. Favourites are kept **on the phone that chose them** and nowhere else: nothing is sent to the club, and another phone has its own. They are remembered by sail number, so a boat starred in one race is still starred in the next. A favourite is ringed and its track stands out when the page opens; its card opens when it is tapped, so the chart is not half covered on arrival. **Settings** on the competitor home page (the cog) lists the favourites, with a **Clear** button.

- **Night, chart or satellite.** The chart opens dark, with the course and the boats bright on it. The list beside **3D** changes the map; the choice is kept on the viewer's own device. Night is the club's own chart tiles (Settings) darkened in the browser, not another map service.

- **The order is always up:** place, boat and gap, down the side of the chart, or along the foot of it on a phone. It follows whichever order the leaderboard is set to. A boat with no tracker has a dash for its place.

- **3D.** The same boats, tracks, course and clock over the real coast, with the sun or moonlight of that date and time. Drag to turn, pinch or wheel to zoom, tap a boat for its card; **View…** and **Follow** work as on the flat chart. Position, heading and speed are data. Heel and sail trim are worked out from the hut's wind for the look of it, the sea has no tide or measured waves, and boats, marks and hills are drawn larger than life. Boats are in proportion to one another, from the hull length on each boat's record (10.5 m where there is none). three.js, the heights and the imagery are fetched from public map services by the viewer's own phone, only when **3D** is pressed, and never through the hut's 4G. Each mark is drawn from its *Buoy* and *Top mark* on **Marks & lines** (barrel, can, cone, striped, cardinal; ball or X on top; its colour), and its label is red or green for the side it is left on. With neither filled in, it is a yellow barrel with a ball.

- **Weather during the race.** A list of six weather models: Met Office UKV, Météo-France AROME, DMI HARMONIE, DWD ICON-EU, ECMWF IFS and NOAA GFS. The one chosen is laid over the flat chart or the 3D view and moves with the timeline: colour for wind strength, streaks for direction, falling lines for rain, and a box with wind, gust, temperature, rain or cloud and pressure where the boats are. It is **a model, not a measurement**; the gauge beside it is still the hut's own instrument, and the two will differ. It comes from [Open-Meteo](https://open-meteo.com/) (CC BY 4.0, credited on the chart; the free service is for non-commercial use). The hut asks once per race and model and keeps the answer in `runtime/cache/race_weather`, so any number of viewers are one request.

- **Playback speed and views.** Speed is a list: **1×, 2×, 5×, 10×, 30×, 60×**. A club race plays through in a few minutes at 10×; 60× is there for a passage race, where seven hours takes 42 minutes at 10×. **View…** moves the chart to the **start line**, the **whole course**, the **finish line** or **all boats**, and to the **favourites** when one is racing. The first three are places, and the chart simply goes there. The page **opens on All boats**, in 3D as well. **All boats** and **Favourites** are boats, so the chart **stays with them as the race plays** (or is wound back, or runs live): it moves when one of them reaches the edge and closes in when they bunch up, and at 60× it keeps enough sea round them that they are not off the chart before it can follow. The list goes on showing which is being held. Dragging the chart, zooming it by hand, following a single boat from its card, or choosing **View…** itself lets it go. The speed, the boat picked out and whether it is being followed all survive the page reloading itself when the race officer changes something.

- **VMC and Sailed on the line-honours board.** **VMC** is how fast the distance left to sail has been falling, over the last 20 minutes or the race so far: the same recent pace the *Recent pace* estimate carries forward, and negative when a boat is sailing away from its next mark. **Sailed** is distance along the boat's own track since the start signal, stopping at its finish. It ignores moves of less than 10 m, because a tracker reporting every two seconds is a few metres out each time and adding all of that up counts miles the boat never sailed. On the night race of 8 August it read 33.6, 33.1 and 34.2 nm for the three boats, against 34, 32 and 34 from the satellite trackers the same boats were carrying.

- **The chart owns the tab, and the leaderboard floats over it.** The chart used to be a capped square with the board stacked underneath, which on a phone meant a 300-pixel chart and most of the display spent on everything except the thing you opened. The panel now gives the chart everything left after the playback controls, and the board is a **translucent roll-up** over the bottom of it. It starts **rolled away** — opening the Chart tab is a request to see the chart — and one tap on the *Leaderboard* tab brings it up, one more puts it back. It never covers the playback controls, and it never takes more than about half the panel. Open on a wide screen it is a panel in the bottom left corner, only as big as its contents, and the chart goes on beside it; on a phone it is two or three short lines to a boat. The boats being kept in view are kept clear of it.
- **Where it opens.** A race in progress opens live. A finished race opens at its **warning signal**, paused, ready to be played. Somebody watching live when the last boat finishes stays at the finish when the page reloads. A boat whose tracker first reported a little after the warning signal is shown at that first position for up to 90 seconds before it.

- **⛶ Full screen** is the same layout pinned to the whole display, for when the chart is all you want. A **✕** in the corner leaves, as does Escape; it has a control of its own because the roll-up board can cover the one in the control bar.

  It works by filling the browser window rather than by asking for true full screen, because iOS Safari refuses that on anything but a video, and a phone is exactly where this matters. Where the browser does support it, it is asked for as well, so the address bar goes too. Switching between any of the options is instant: the estimates and rating factors arrive with the track, so nothing is re-fetched.

The flag panel uses the same state as the race-office page. It only displays flags that are currently up: configured numeral class pennants, P during the preparatory period, and Code flag S while a course is shortened.

## What it shows after racing

When all entries are no longer racing, **Provisional results** takes the place of Entries:

- Provisional IRC/YTC results, split by configured rating class where available.
- Public video links when configured and allowed: **View start video** above the results and, beside it, **Watch the 3D replay** once the film exists.
- For a pursuit race, the finishing-order table instead of corrected times.

The Chart and Course analysis tabs then become a **record of the conditions**: instead of the live hut wind they use the **average wind over the race**, measured from the first warning signal to the last boat finishing. TWD is vector-averaged (a plain mean would be wrong across north), TWS is a mean with its range shown alongside, and the gust figure is the highest seen in that window. The chart's wind arrow uses the same averaged direction, and nothing on those tabs refreshes any more, because the numbers no longer change. The live GPS tracking columns are dropped from the Entries tab at the same time.

Wind samples inside a race window are exempt from the normal 24-hour history purge, so an old race's averages are still available months later.

### The 3D replay film (v1.002)

Once a race has been rendered as a [3D replay film](RACE_REPLAY_3D.md), a link to it appears by itself: a **3D replay** button beside *Open* in the races list, and **Watch the 3D replay** on the race page's **Provisional results** tab, beside the start video. It is also in each race's section of a published results document.

Nothing appears until the film is actually in the bucket, so an unrendered race looks exactly as it did before, and race day is unchanged — a film exists about an hour after the racing, usually by the time the crews are ashore, not on the water. The link goes straight to the storage bucket rather than through the hut, so it plays whether or not the clubhouse PC is switched on and a large download never crosses the hut's 4G connection.

## Phones and tablets

There is now **one responsive public page** for every device. On a phone the wide data tables (entries, results, leg analysis, pursuit start times) become **one card per boat/leg** with the column heading beside each value, so nothing is cut off and the page never scrolls sideways; the course chart, countdown and wind chips size themselves to the screen. On a tablet or PC the same page shows the familiar tables.

**Held sideways, a phone is a tablet.** It is wider than the point where the cards give way to ordinary tables, so a phone in landscape and a tablet get the same layout — and there the results table is nine columns. If it does not fit, **the table scrolls sideways inside its own panel**; the page itself never moves, so the rest of the screen stays put while you drag the columns across. Before v0.257 it was simply cut off at the right-hand edge, with nothing on the page to say the *Finish video* column was there at all.

The page also stops spending a third of a phone screen on borders. The results used to sit inside three nested frames — the tab panel, a card round each class's results, then a card per boat — each with its own border and padding. On a phone the middle frame keeps its heading and gives up its box, and the page gutter now scales with the screen instead of giving a sideways phone the margin meant for a desktop.

**Laid out for a phone held in one hand (November 2026).** Looked at as an app, the pages were spending most of a phone screen on things that were not the race, and the chart was a screen and a half down. On a phone now:

- the header is **one slim row** (the club's name and **Home**, or the Settings cog), and the tabs stay on screen beneath it as the page scrolls;
- the race summary is a few lines, the flag board shows **only while a flag is flying**, and the clock is one line across the page;
- each card reads as **a line of facts** (`ELAPSED 5:13:12  CORRECTED 5:39:31  IRC TCC 1.084`) rather than a row per fact with the label at one edge and the value at the other, so a boat's result is three lines where it was eight;
- the races list puts each race and its buttons on one line;
- the explanatory sentences under each heading are gone (they are in the competitor's guide), and the footer is two short lines, the same on both pages.

### On the home screen, like an app

The competitor pages can be **added to a phone's home screen**, where they get the club's logo as an icon and open full-screen, without the browser's bars, on the competitor home page.

- **Android (Chrome):** a line above the page offers **Add to home screen**. It can also be found in the browser's menu.
- **iPhone and iPad:** an iPhone gives a page no way to ask, so the line says where the button is: **Share**, then **Add to Home Screen**.

The line appears once and stays away when dismissed, and it never shows inside the installed app. Turned down, the offer can still be found under **Settings** on the competitor home page. The app's name and icon are the club's own from **Settings → Club name and branding**, so another club's installation gets its own. Only the competitor pages are part of it: the race office stays a web page behind its login.

It needs the internet exactly as the page in a browser does. Nothing is kept on the phone except the favourites, the dismissed line and the notification choices below.

### Notifications

Where the club has switched them on (**Settings → Phone notifications**), **Settings** on the competitor home page (the cog at the top) has **Turn on notifications**. The phone asks its owner's permission, and from then on it is told, whether or not the page is open:

- **Race notices**: a race has **started**, been **postponed** (and when the postponement is ending, with the new warning time), had its **course shortened**, been **abandoned**, and when **all boats are in** and the provisional results are up.
- **My favourite boats**: when a starred boat **finishes**, with its finish time.

The two can be ticked separately, and **Turn off** stops them. Tapping a notification opens that race.

- **Android and computers:** it works in the browser straight away.
- **iPhone and iPad:** Apple only allows notifications for a page that has been **added to the home screen**. In Safari the page says so; add it to the home screen, open it from there and turn them on.

A finish is announced about a minute after it is recorded. That is deliberate: an automatic GPS finish can be wrong, the race officer removes it, and a notification cannot be taken back, so a finish is only announced if it is still there 45 seconds later. Only the **first** start of a race is announced; a second fleet's start minutes later is the same race still starting.

Nothing is asked for but the say-so. There is no name, no email address and no account: the hut keeps the phone's push address, the two choices and the sail numbers of its starred boats, and forgets them when notifications are turned off or the phone's browser stops accepting them.

The old separate mobile addresses (`/public/mobile/current`, `/public/mobile/race/<id>`) still work — they now redirect to the responsive page — so links already shared with competitors keep working. There is no longer a desktop/mobile toggle to choose between.

## Security note

Public pages are deliberately read-only. The race-page **Competitor home** link returns to the landing page. Do not put private administrative notes in public-facing race fields, because those fields may be visible to competitors. Race-office controls, settings, user administration, boat management, finish-time entry and hardware controls remain behind `/admin` login.

The public live camera route only serves the latest branded preview JPEG and a sanitised status message. It does not expose video settings, FFmpeg command lines or logs. When R2 live-image mode is enabled, competitor browsers fetch the JPEG from the configured R2/custom-domain URL instead of this hut route.

## Results display

When a race is finished, the public specific race page uses the same classed IRC/YTC result groups as the race-office Results tab. Each configured class is shown as its own table, with start label, start time, status, elapsed time, corrected time and finish-video links. Entries missing ratings or outside the configured bands are shown in the same excluded/unclassed cards as the race-office view.

## Public read-only API

External displays — the Mojito range-and-bearing app, a chart plotter showing the current race —
read the course, the marks and what the race officer has decided from `/api/current_race_course`,
and poll `/public/race/state` for changes. The API is documented field by field, with how a
display should poll it, in [`PUBLIC_API.md`](PUBLIC_API.md).

## Public media and bandwidth

If Cloudflare R2 public-video publishing is enabled, public video links redirect to the uploaded R2 object after the race is finished. This keeps repeated crew viewing off the hut 4G connection. Until the R2 copy is ready, the public page shows the clip as processing/uploading instead of linking to the local evidence-quality file.

The public live-camera image can also be served via R2. With **Settings → Video Recording → Public live image → Upload latest JPEG to Cloudflare R2**, the hut uploads one branded JPEG to `<prefix>/live/latest_public.jpg` every few seconds and competitor browsers refresh the public R2/custom-domain URL. The public page still comes from the Race Officer app, but the high-frequency live image requests no longer hit the hut origin. Public branding keeps the club logo at top-left and rotates one sponsor logo at a time in the top-right; the live JPEG uses the sponsor selected for the current 5-second slot. The wind-history TWS axis is anchored at 0 kt so wind-speed changes are shown against a consistent baseline. The plot uses seven labelled scale positions for both TWD and TWS, and the TWS trace is drawn as horizontal bars from 0 kt to the measured wind speed.

## Pursuit races

For a pursuit race the specific race page shows a **Start times** panel instead of the class entries list and course analysis. It lists every boat with its sail number, its rating in the race's chosen system (IRC or YTC) and its individual start time, sorted with the earliest (slowest boat) first. The **next boat due to start is highlighted** and each row shows a live countdown to its start, so a competitor can see exactly when to start. The single finish-signal time is shown below the list. Once the race officer has recorded the finishing order, the page switches to a **finishing-order** results table (position, boat, sail number, status) — there is no corrected-time table, because a pursuit is decided by the boats' order on the water.

## Remote access

For Cloudflare Tunnel setup, see `docs/REMOTE_ACCESS_CLOUDFLARE.md`. The tunnel should forward the whole app service to `http://localhost:5050`; do not configure the tunnel to forward only `/public`, because the public page also needs `/static/...` CSS, JavaScript and image files.

---
Copyright © 2026 CapeNet Ltd. MIT licence; see LICENSE.
