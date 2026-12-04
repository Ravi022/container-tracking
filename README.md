# Container tracking backend

Reads your Container Tracking Report, asks a tracking vendor for live status, finds problems
(delays, rollovers, long waits, stuck cargo) and emails them. Serves the data to the dashboard.

Python 3.9+, standard library only. `openpyxl` is needed only to read `.xlsx` (`pip install openpyxl`).

## Everyday commands

```bash
python3 -m tracker add --booking 280532708 --liner MAERSK --pod "Casablanca, Morocco" --containers 5
python3 -m tracker import report.xlsx     # or load a whole report
python3 -m tracker sync                   # ask the vendor for the latest
python3 -m tracker alerts                 # find problems, email the new ones
python3 -m tracker serve                  # dashboard at http://127.0.0.1:8080
python3 -m unittest discover -s tests     # tests use fake data kept only in tests/
```

The product itself contains no demo data. The simulated vendor and sample report live in `tests/` and are used only by the tests.

## The web app

Run `python3 -m tracker serve` and open http://127.0.0.1:8080. Pages:

| Page | What it does |
|---|---|
| Overview | Tiles, live map, what needs attention, what arrives next |
| Shipments | Search, filter, sort, export. Click one for its own page: overview, containers, events, map, vessel, alerts and notes, vendor data. Edit, delete, stop or resume tracking, refresh one shipment |
| Containers | Every container with holds, fees and last free day. Filter and export |
| Map | All ships, routes and ports, real tracks, with a list to jump to each |
| Vessels | Every ship with its latest AIS position, status, destination, ETA, last port and the vendor-plan quota |
| Alerts | Open, resolved and all. Acknowledge with a name and note, run the checks, email new alerts |
| Analytics | Arrivals by week, delays by line, time waiting at transshipment ports, top destinations, alerts by rule |
| Add / Import | Add one shipment, upload the Excel report, download the template, see vendor registration status |
| Settings | Thresholds, email recipients and test email, map option, shipping line codes, connection status, data downloads |

Putting it on a server for the CEO: set `DASHBOARD_PASSWORD` in `.env`, then `python3 -m tracker serve --host 0.0.0.0`
behind HTTPS (a reverse proxy). The server refuses to listen on a network address without a password.
Changes from the browser need a custom header, so another website cannot trigger them.

## How it fits together

```
Report (.xlsx/.csv) -> importer -> SQLite -> sync <- tracking vendor (adapter)
                                      |
                                    rules -> alerts -> email (new problems once) + daily summary
                                      |
                                  JSON API -> dashboard
```

| File | Job |
|---|---|
| `tracker/importer.py` | Reads the report, skips totals, keeps the first ETA as the "original" |
| `tracker/providers/base.py` | The contract a vendor adapter follows |
| `tracker/providers/terminal49.py` | Terminal49 adapter, checked against one real Maersk booking |
| `tracker/ingest.py` | Polls the vendor, stores events, works out the status |
| `tracker/rules.py` | All alert rules and thresholds |
| `tracker/alerts.py` | Dedupes alerts, builds and sends email |
| `tracker/geo.py` | Map data: sea-lane routes, estimated ship position, real AIS position and track (`tracker/vesselpos.py` fetches and stores them) |
| `tracker/server.py` | JSON API: `/api/summary`, `/api/bookings`, `/api/bookings/<id>`, `/api/containers`, `/api/map`, `/api/health`, `/api/alerts` |

## Report columns

Existing: Country / POD, Booking No, No of CNTR, Liner, Status, GATE IN FACTORY, DISPATCH FROM PLANT,
ETD POL, ETA POD, Transit Time, 1st/2nd REMARKS.

**Add these columns** to unlock the best features:

| Column | Why |
|---|---|
| `B/L No` | Vendors track far more reliably by B/L than by booking number |
| `Container Nos` | Comma separated, once known |
| `Free Days` | Free-time alerts at the destination port |

## Alert rules (edit numbers in `config.json` -> `thresholds`)

| Rule | Fires when |
|---|---|
| plant_dwell | In plant more than 7 days after gate-in with no dispatch |
| plant_to_sail | More than 10 days from plant dispatch to sailing |
| rollover | Container moved to a later vessel, or sailing date passed without departure |
| eta_slip | ETA 2+ days (warn) or 5+ days (critical) later than the original |
| hub_wait | Waiting at a transshipment port 3+ days (warn) or 6+ days (critical) |
| stale | No fresh data from the vendor for 24 hours |
| line_stale | The shipping line itself has not been reachable for 24 hours |
| split | Containers of one booking are at different stages |
| hold | A container has a terminal/customs hold at the destination (critical) |
| fees | A container has unpaid terminal fees |
| last_free_day | The vendor's last free day for a container is near or passed |
| tracking_stopped | The vendor stopped tracking the booking (critical) |

Each problem is emailed once. If it gets worse (for example warn becomes critical) it is emailed again.
When it clears it is marked resolved.

## Going live

1. `cp config.example.json config.json` and fill in the email addresses.
2. Put the real report in and load it: `python3 -m tracker import path/to/report.xlsx`
3. **Test a vendor with one real B/L first:**
   `TERMINAL49_API_KEY=... python3 -m tracker probe terminal49 --bl <B/L> --scac MAEU`
   Compare the output with the shipping line's own website.
4. Set `"provider"` in `config.json`, then run `python3 -m tracker sync`.
5. Email: set `"mode": "smtp"` and export `SMTP_USER` and `SMTP_PASSWORD`.
   Microsoft 365 often blocks password login for SMTP. Ask IT for a shared mailbox with SMTP AUTH
   enabled, or for a Microsoft Graph app registration (adapter to be added if IT prefers that).
6. Run every 4 hours (cron on a server, one line each):
   ```
   0 */4 * * *  cd /path/to/project && python3 -m tracker sync && python3 -m tracker alerts
   0 8   * * *  cd /path/to/project && python3 -m tracker digest
   ```

## What is pulled from the vendor

Per booking: B/L, line, ports with coordinates, ETD/ETA with the first-seen values, current vessel with IMO and voyage,
when the line was last checked. Per container: size, type, seal, weight, status, holds, fees, last free day,
availability and every event (empty out, gate-in, loaded, departed, transshipment, arrival) with vessel, voyage and place.

Also pulled and shown in the booking panel: a link to the line's own tracking page, which fields that line does and does not
supply, the vendor's registration status (created, failed, retrying), the terminals at each port, the ETA history,
the full event log with the carrier's own wording and the local time at each port, and every raw field per container.

## Push updates (webhooks) and vendor actions

```bash
python3 -m tracker track stop --booking 280532708     # stop vendor tracking (saves quota); marks it closed here
python3 -m tracker track resume --booking 280532708
python3 -m tracker webhook register --url https://tracker.yourcompany.com/webhooks/terminal49
python3 -m tracker webhook list
```

Registering prints a secret once. Put it in `.env` as `TERMINAL49_WEBHOOK_SECRET`. The dashboard server then accepts
`POST /webhooks/terminal49`, checks the HMAC-SHA256 signature (anything unsigned is refused with 401) and pulls fresh data.
This needs the server reachable from the internet (`serve --host 0.0.0.0` behind HTTPS and a login), so it is not on by default.
**Not tested against live Terminal49:** the signature check and endpoint are unit-tested, but the vendor call to register a
webhook and the stop/resume calls have not been run. `resume_tracking` answered 401 on the trial account.

## The map

Ports come from the vendor. The route follows a table of sea lanes in `tracker/geo.py` (round Sri Lanka, through Suez and so on).
Ship positions come from the **Zylalabs "Vessel Geo Tracker API"** (API id 6284; key `ZYLALABS_API_KEY` in `.env`), looked up
by the ship's IMO and MMSI that Terminal49 gives us. One call returns position, speed, course, heading, navigation status,
draught, destination and its LOCODE, the crew's ETA, the vendor's predicted ETA, distance remaining, sea area, emission-control
flag and whether the fix is satellite (`SAT`) or terrestrial (`TER`); with `extradata=voyage,master` it adds the last port and
departure time and the ship's owner, manager, builder, class, flag, tonnage and TEU. All of it is stored and shown:
the green **real track** on the map is built from every stored position, and the **Vessel** tab, the **Vessels** page and the
map popups show the rest. A position older than `map.max_position_age_h` (48) is shown as a grey "last heard" ship and the
route position falls back to an estimate (red ship, labelled "estimated").

How the quota is protected (the plan has a monthly call limit; only HTTP 200 answers count, a 404 is free):
terrestrial is asked first with `interval=60` (free unless the ship is near a receiver with a fresh fix), then one paid
satellite call. `interval` accepts only 1 to 60 minutes. Each ship is polled at most every `zylalabs.min_gap_minutes` (360),
longer if the remaining calls would not last the period, and up to 4x longer while polls bring nothing new. A 401 or 403 stops
polling until the cause is fixed. Run `python3 -m tracker vessels` (add `--force` to ignore the gap). The scheduled cycle does it.

Extras built on that data: alerts when a ship is silent for 48 h (`vessel_dark`), when the ship's ETA differs from the line's
ETA at your discharge port (`vessel_eta`, compared only when the ship is bound for that port), and when it sits at anchor for 24 h
(`vessel_anchored`); and the ship's last port and departure time confirm a transshipment or loading departure the line never
reported (stored as an event with source `ais`, so the status moves to Mid Sea). To draw routes round Africa instead of through
the Red Sea set `"map": {"avoid_red_sea": true}` in `config.json`.
Known limits: terrestrial AIS is stale far from land and some ships go quiet (MTT SAMALAJU was silent for 9 days); the API gives
no route line, so the planned route stays our own sea-lane estimate; the vendor does not say where its data comes from.
The map tiles come from OpenStreetMap, so the computer opening the dashboard needs internet.

## Known gaps

- Single shared password, no per-person accounts or roles yet. Acknowledging an alert records a typed name, not a login.
- The login session store is in memory, so restarting the server logs everyone out.

- `terminal49.py` has been checked on one Maersk booking only. Other lines may report fields differently.
- Shipping lines the vendors may not cover (ESL, Vasco Maritime, Cordelia): their SCAC codes are
  not in `scac_map` yet. Add them once the vendor confirms which codes it supports.
- Rail legs inside India are not tracked by shipping-line vendors. The plant and rail dates come from the report.
- Transpacific and South American lanes are not in the sea-lane table; those routes are drawn as straight lines.
- Only one real booking (Maersk, 5 containers) has been tested. Other lines are untested.


## Cheaper tracking vendor: TimeToCargo (optional)

`tracker/providers/timetocargo.py` tracks the same bookings through TimeToCargo (about $1.50 per shipment per month, API included)
instead of Terminal49. A booking or B/L number counts as one shipment however many containers it has.

Try it before switching (nothing is saved, no booking changes):

1. Start the free 7-day trial at timetocargo.com and create an API key in your account under "API for Developers".
2. Put it in `.env` as `TIMETOCARGO_API_KEY=...`.
3. `python3 -m tracker probe timetocargo --booking <number> --scac MAEU` for each line you use (MAEU, ONEY, PCIU, ESPU).
   Compare the events, vessel, voyage and ETA with the Terminal49 dashboard.
4. To switch for real, set `"provider": "timetocargo"` in `config.json`. The next sync replaces the old vendor's events, so the
   timelines never show two copies. Ship-position (AIS) data is kept.

Differences to know about: TimeToCargo gives no IMO/MMSI for ships (ships already known keep working, matched by name; for a new
ship add `"vessel_ids": {"SHIP NAME": {"imo": "...", "mmsi": "..."}}` under `providers.timetocargo`), no container holds or terminal
fees or last free day, and no original ETA (only how far the ETA has shifted). Stopping tracking from the dashboard is not
supported for it yet. Maersk is code MAEI there (translated automatically). The vendor allows 8 calls a minute, so a sync of many
bookings is spaced out. The code was written from the vendor's documentation and its demo answers and is tested on a recorded
answer; the trial is the real check.

## Groups and buyer share links

**Groups** (Groups page): shipments grouped by a "Group / order" name you type in Edit on each shipment, or by
destination, with containers, how many are at sea or arrived, and the arrival window.

**Share links** (`tracker/sharing.py`, Share button on a shipment or a group): a link like `/s/<long random code>` that opens a
read-only page for the buyer, with no login: route and ports, status, expected arrival, vessel, container numbers and
(if you leave it on) the ship's position on a map. It is built from an allow-list, so alerts, notes, penalties, free days,
remarks, other buyers and other shipments are never included. Each link has an expiry (7 days to 1 year, or none), can be switched
off any time, and counts its views. A group link follows the group: a shipment added later appears on the same link.
Wrong, expired and switched-off links all give the same "not valid" answer, and repeated wrong guesses are slowed down.

The link opens only where the dashboard can be reached. For a buyer outside your network, host the dashboard on an address they can
reach (with `DASHBOARD_PASSWORD` set, since the dashboard itself stays login-protected) and set `"public_url": "https://..."`
in `config.json`, so copied links start with that address. Anyone who has a link can open it: send it only to its buyer.

## Watching the ship: route, risk areas, crawling

`tracker/watch.py`, from the ship's real AIS positions only (a stale position is never judged):

* **Off its route** (`deviation`): distance from the ship to the sea-lane route of its current leg. Warning at 200 nm, critical at 500.
  The lanes are hand-placed, so the limits are wide on purpose: it catches a ship that has really gone elsewhere (another port
  of call, a diversion), not a few miles of drift. Not judged within 120 nm of either port.
* **Risk areas** (`zone`): a notice when a ship enters a watch zone (Red Sea and Gulf of Aden, Hormuz and Gulf of Oman, Black Sea,
  the Somali piracy area). Boxes are in `config.json` under `"watch_zones"` (south, west, north, east, reason); see
  `config.example.json`. If `map.avoid_red_sea` is on, the Red Sea notice is a warning, otherwise information.
  Switch all of them off with `zone_alerts` = 0 in Settings. A zone alert is raised once per ship and zone.
* **Slow at sea** (`slow_at_sea`): under way below 6 knots for 12 hours or more, away from any port and not at anchor: warning.
  Under 1 knot (stopped, drifting): critical.

All limits are in Settings.

## Stuck cargo and dwell time

`tracker/dwell.py` measures how long each box sits at the loading port, at a transshipment port and at the discharge port,
from the line's reported events (planned events are ignored; a late "loaded" report after the ship sailed is not a new stay).
The same code feeds the alerts and the Analytics page, so they always agree.

Alerts (thresholds in Settings): `pol_wait` (gated in or loaded, vessel not sailed: warning 5 days, critical 10),
`hub_wait` (waiting at a transshipment port: 3 / 6), `pod_wait` (arrived, not yet gated out: 3 / 7). They clear when the cargo moves.
Analytics shows what is waiting now, the average and longest stay per port, and the same by shipping line.

## Vessel on each leg and our own ETA

`tracker/legs.py` (Vessel tab, "Vessel on each leg"): every port-to-port leg gets its own ship, voyage and status, taken from
the vessel and voyage on the line's events. When the voyage number changes inside one leg, the card says another ship takes over
at a port the line has not listed.

Our own ETA (at-sea leg only) = time of the ship's last real AIS fix + sea-lane distance left / the ship's average speed over
the last 48 hours while under way. It is also worked out to the port the ship's own AIS says it is heading for, to cross-check the
vendor's ETA. It assumes no stops and no slowing and is measured to the port, not the berth, so it is the earliest realistic
arrival. It is shown in the arrival notices and in `compare`. No estimate is given when the last fix is over 72 hours old
or the ship is not moving.

### Best estimate of arrival

`legs.best_eta` gives the one ETA to plan with. The shipping line's ETA is the default. It switches to the vendor's predicted
ETA only when the ship is heading for our discharge port, its position is under 24 hours old, the prediction is not already in
the past, and arrival is within 7 days. The reason is always shown (Overview and Vessel tab), and the arrival notices use it.
The crew's typed ETA and our own distance-and-speed ETA never replace it; they are shown as cross-checks.

## Arrival notices and port calls

**Arrival notices** (rule `arrival`, `tracker/rules.py`): once a ship has sailed, a new notice is created every day from
`arrival_notice_days` (7) before the ETA until the cargo arrives: "arrives in 6 days", ... "tomorrow (about 27 hours)", "today".
Notices are `info` until 2 days before, then `warn`. The day counter turns over at `arrival_alert_hour` (8, local time), so the
daily email arrives in the morning, not at midnight; each day's notice replaces the previous one. The text includes the ship's
own ETA, distance and speed when the ship is bound for your discharge port. **Arrived** is raised when the line reports an arrival
or discharge at the discharge port, or when the ship's own AIS shows it within `arrival_radius_nm` (10) of the port, moored or
slower than 1.5 knots (the line has often not reported it yet). If the ETA passes with no arrival, a daily **overdue** alert
follows (critical after 3 days). All thresholds are on the Settings page.

**Port calls** (`tracker/portcalls.py`, Vessel tab): for each port on the route, when the line says the ship arrived and left,
when boxes were loaded or discharged, the ship's own AIS departure time (from its voyage data), and the time in port. A flag
shows when the line and the AIS differ by 6 hours or more.

## Shipments added in the TimeToCargo portal

With `"provider": "timetocargo"`, every sync cycle first asks your TimeToCargo account for its shipment list (not billed) and adds
any booking, B/L or container we do not have yet, with its line, route and container numbers. Run it by hand with
`python3 -m tracker portal`. Buyer, penalty and free-days fields were removed; the last free day from the vendor still raises alerts.

## Ships without numbers ("needs ship number")

TimeToCargo names the ship but gives no IMO or MMSI, and live positions need both. When a shipment moves to a ship whose numbers are
unknown, the Overview shows an "Action needed" banner, the Shipments list tags the shipment "needs ship number", and the Vessels page
lists the ship with two boxes. Type the 7-digit IMO and 9-digit MMSI and press "Check and save": the IMO check digit is verified,
the pair is confirmed with the position service (one call), and nothing is saved if it belongs to a different ship. The numbers are
stored in `config.json` under providers > timetocargo > vessel_ids and used from then on. The same list is at `/api/vessels/missing`.

### Automatic ship-number lookup (VesselAPI free plan)

With `VESSELAPI_API_KEY` in `.env`, every sync cycle tries to fill in the numbers of ships that are flagged "needs ship number":
it searches the ship's name at VesselAPI (container ships first, then any cargo ship, then a wildcard for names spelled differently
by AIS), and saves the pair **only if exactly one candidate remains and the position service confirms it is that ship**. Anything else
stays flagged with a note saying why (several ships share the name, none found, or the check failed). Each ship is tried at most once
a week, and calls are counted in `data/vesselapi_state.json` and stop at 100 a month (the free plan allows 150). The button
"Try automatic lookup" on the Vessels page does it on demand. `python3 -m tracker vesselapi` compares VesselAPI with Zylalabs positions.

## Management views

* **Summary** (`#/summary`): one page for the CEO: totals, where everything is, port congestion, top 5 problems, next arrivals, biggest ETA delays. "Print / save as PDF" uses the browser's print dialog. Set `email.summary_to` (Settings, "Morning summary goes to") and the same summary is emailed once a day with the digest.
* **Calendar** (`#/calendar`): expected arrivals by day for any month; grey means already arrived.
* **Delays** (`#/delays`): how far each ETA moved since first seen, with the change history and a small chart (click a row), and a **carrier reliability** table per line (share of shipments within 2 days of the first ETA, average and worst change, rollovers).
* **Track replay**: on a shipment's Vessel tab, plays back every stored position of the ship on a map (needs two or more stored positions).

## Extra alerts and messages

* **Empty not returned** (`empty_return_warn` / `empty_return_crit`, default 5 / 8 days): a box left the discharge port and no "empty returned" event has come. TimeToCargo does not report free days, so these limits are your own.
* **Port congestion** (`congestion_wait_days`, `congestion_ships`, `congestion_radius_nm`, `congestion_notice_days`): judged from your own shipments only: cargo waiting long at the port, or two or more of your ships at anchor close by. Shipments still due there within 10 days get a warning.
* **Escalation** (`escalate_hours`, default 24, and `email.escalate_to`): a critical alert nobody acknowledged is emailed once to a second person.
* **SMS / WhatsApp** (`config.json` -> `sms`: `mode` `dry-run` or `twilio`, `channel`, `from`, `to`; `.env`: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`): each critical alert (not arrival notices) is texted once. Dry-run saves the text in `data/outbox`. For WhatsApp, the sending number must be a Twilio WhatsApp sender.
* **Buyer emails** (`group_emails`: `{"Group name": ["a@x.com"]}`, Settings -> "Email updates to buyers"): when a shipment in that group changes status, those people get a short update (booking, route, status, ETA; no alerts or notes). A shipment's first status is only recorded. Uses the normal email mode, so nothing leaves while it is `dry-run`.
* **Stop tracking** on TimeToCargo now deletes the shipment from your TimeToCargo account (found by its tracking number in the active list) so it stops counting against the plan. It cannot be undone there; "Resume" registers it again at the next refresh.
