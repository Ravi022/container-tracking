import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tracker import alerts, ingest
from tracker.cli import load_config
from fakes_mock import MockProvider, make_sample
from tracker.db import connect, iso
from tracker.importer import import_file, parse_report, split_pod, to_date
from tracker.rules import evaluate
from tracker import actions, geo, server, vesselpos, compare, sharing


class ImporterTests(unittest.TestCase):
    def test_split_pod(self):
        self.assertEqual(split_pod("ABIDJAN, IVORY COAST"), ("Abidjan", "Ivory Coast"))
        self.assertEqual(split_pod("GDANSK, POLAND - Seamless"), ("Gdansk", "Poland"))
        self.assertEqual(split_pod("KUWAIT"), ("Kuwait", ""))

    def test_dates(self):
        self.assertEqual(to_date("05/12/2026"), datetime(2026, 12, 5))
        self.assertIsNone(to_date("n/a"))

    def test_totals_skipped_and_pod_carried_forward(self):
        rows = [["Country / POD", "Booking No", "No of CNTR", "Liner", "Status", "ETD POL", "ETA POD"],
                ["ABIDJAN, IVORY COAST", "B1", 5, "MAERSK", "Mid Sea", "01/11/2026", "10/12/2026"],
                ["", "B2", 5, "MAERSK", "Mid Sea", "02/11/2026", "11/12/2026"],
                ["ABIDJAN, IVORY COAST Total", "", 10, "", "", "", ""],
                ["Grand Total", "", 10, "", "", "", ""]]
        out, warn = parse_report(rows)
        self.assertEqual([b["booking_no"] for b in out], ["B1", "B2"])
        self.assertEqual(out[1]["pod"], "Abidjan")
        self.assertEqual(out[0]["status"], "Mid Sea")
        self.assertEqual(warn, [])


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        make_sample(os.path.join(self.tmp, "s.csv"))
        import_file(self.conn, os.path.join(self.tmp, "s.csv"), self.cfg["_scac"])

    def test_report_only_gives_numbers_not_status_or_dates(self):
        rows = self.conn.execute("SELECT status, etd_pol, eta_pod, plant_gate_in, plant_dispatch, remark1, transit_days, pol FROM bookings").fetchall()
        self.assertTrue(rows)
        self.assertTrue(all(all(v is None for v in r) for r in rows))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_reimport_keeps_original_eta(self):
        first = self.conn.execute("SELECT eta_pod_original FROM bookings WHERE booking_no='SAMPLE-1001'").fetchone()[0]
        self.conn.execute("UPDATE bookings SET eta_pod=?", (iso(datetime.now() + timedelta(days=99)),))
        import_file(self.conn, os.path.join(self.tmp, "s.csv"), self.cfg["_scac"])
        again = self.conn.execute("SELECT eta_pod_original FROM bookings WHERE booking_no='SAMPLE-1001'").fetchone()[0]
        self.assertEqual(first, again)

    def test_sync_and_alert_dedupe(self):
        stats = ingest.sync(self.conn, MockProvider())
        self.assertEqual(stats["errors"], 0)
        self.conn.execute("UPDATE bookings SET eta_pod_original=?, eta_pod=?, status='Mid Sea'",    # a vessel delay reported by the vendor
                          (iso(datetime.now() + timedelta(days=10)), iso(datetime.now() + timedelta(days=25))))
        self.conn.commit()
        a = alerts.refresh_alerts(self.conn, datetime.now(), {})
        self.assertGreater(a["new"], 0)
        again = alerts.refresh_alerts(self.conn, datetime.now(), {})
        self.assertEqual(again["new"], 0)          # the same problem is never created twice
        msg = alerts.send_new_alerts(self.conn, {"email": {"mode": "dry-run", "to": ["x@y.z"]}}, self.tmp)
        self.assertIn("saved to", msg)
        self.assertEqual(alerts.send_new_alerts(self.conn, {"email": {"mode": "dry-run"}}, self.tmp), "nothing new to send")

    def test_no_penalty_or_free_days_alerts(self):
        now = datetime(2026, 12, 3)
        b = {"closed": 0, "status": "Mid Sea", "liner": "MAERSK", "pod": "Gdansk", "etd_pol": None, "etd_pol_original": None,
             "eta_pod": "2026-12-20T00:00", "eta_pod_original": "2026-12-10T00:00", "plant_gate_in": None, "plant_dispatch": None,
             "latest_delivery": "2026-12-12T00:00", "penalty_per_day": 400.0, "free_days": None, "last_sync": iso(now)}
        found = {f.rule: f for f in evaluate(b, [], now)}
        self.assertNotIn("penalty", found)
        self.assertNotIn("free_time", found)
        self.assertEqual(found["eta_slip"].severity, "crit")


def _ev(typ, place, ts, lat, lon, box="C1", planned=0, locode=""):
    return {"type": typ, "location": place, "ts": ts, "lat": lat, "lon": lon, "container_no": box, "planned": planned, "locode": locode or place}


class MapTests(unittest.TestCase):
    def test_route_follows_sea_not_land(self):
        direct = geo.haversine_nm((6.94, 79.85), (33.6, -7.6))
        via_suez = geo.length_nm(geo.sea_route((6.94, 79.85), (33.6, -7.6)))
        via_cape = geo.length_nm(geo.sea_route((6.94, 79.85), (33.6, -7.6), avoid_red_sea=True))
        self.assertGreater(via_suez, direct)           # never shorter than the straight line
        self.assertGreater(via_cape, via_suez + 2000)  # avoiding the Red Sea means going round Africa

    def test_estimated_position_moves_with_time(self):
        evs = [_ev("DEPARTED_POL", "Haldia", "2026-11-18T20:00", 22.0, 88.1), _ev("ARRIVED_POD", "Casablanca", "2026-12-23T12:00", 33.6, -7.6, planned=1)]
        b = {"id": 1, "booking_no": "B", "status": "Mid Sea", "pol": "Haldia", "pod": "Casablanca", "vessel": "X", "voyage": "1", "eta_pod": "2026-12-23T12:00"}
        early = geo.build_booking_map(b, evs, None, None, datetime(2026, 11, 25))["position"]
        late = geo.build_booking_map(b, evs, None, None, datetime(2026, 12, 15))["position"]
        self.assertEqual(early["source"], "estimated")
        self.assertLess(early["progress"], late["progress"])

    def test_real_position_wins_when_fresh(self):
        evs = [_ev("DEPARTED_POL", "Haldia", "2026-11-18T20:00", 22.0, 88.1), _ev("ARRIVED_POD", "Casablanca", "2026-12-23T12:00", 33.6, -7.6, planned=1)]
        b = {"id": 1, "booking_no": "B", "status": "Mid Sea", "pol": "Haldia", "pod": "Casablanca", "vessel": "X", "voyage": "1", "eta_pod": None}
        ves = {"lat": 12.0, "lon": 50.0, "position_ts": "2026-12-01T11:00", "speed_knots": 14, "heading": 280}
        p = geo.build_booking_map(b, evs, ves, None, datetime(2026, 12, 1, 12))["position"]
        self.assertEqual((p["source"], p["lat"]), ("ais", 12.0))


class ContainerRuleTests(unittest.TestCase):
    BASE = {"closed": 0, "status": "Mid Sea", "liner": "MAERSK", "pod": "Casablanca", "etd_pol": None, "etd_pol_original": None,
            "eta_pod": None, "eta_pod_original": None, "plant_gate_in": None, "plant_dispatch": None, "latest_delivery": None,
            "penalty_per_day": None, "free_days": None, "last_sync": None}

    def test_hold_fee_and_split(self):
        now = datetime(2026, 12, 3)
        boxes = [{"container_no": "A", "holds": '["customs"]', "fees": "[]", "pickup_lfd": None, "full_out_at": None},
                 {"container_no": "B", "holds": "[]", "fees": '[{"type":"demurrage","amount":10}]', "pickup_lfd": "2026-12-02", "full_out_at": None}]
        evs = [_ev("DEPARTED_POL", "Haldia", "2026-11-20T00:00", 0, 0, box="A"), _ev("ARRIVED_TS", "Colombo", "2026-11-24T00:00", 0, 0, box="B")]
        found = {f.rule: f for f in evaluate(dict(self.BASE), evs, now, None, boxes)}
        self.assertEqual(found["hold"].severity, "crit")
        self.assertIn("fees", found)
        self.assertEqual(found["last_free_day"].severity, "crit")
        self.assertIn("split", found)

    def test_no_container_alerts_when_all_clear(self):
        boxes = [{"container_no": "A", "holds": "[]", "fees": "[]", "pickup_lfd": None, "full_out_at": None}]
        self.assertEqual(evaluate(dict(self.BASE), [], datetime(2026, 12, 3), None, boxes), [])


class WebhookTests(unittest.TestCase):
    def test_signature(self):
        import hashlib, hmac
        body = b'{"data":{}}'
        good = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
        self.assertTrue(server.verify_signature("s3cret", body, good))
        self.assertFalse(server.verify_signature("s3cret", body, "0" * 64))
        self.assertFalse(server.verify_signature("", body, good))        # no secret configured: nothing is trusted
        self.assertFalse(server.verify_signature("s3cret", body, ""))

    def test_endpoint_rejects_bad_and_accepts_good(self):
        import hashlib, hmac, json, threading, urllib.error, urllib.request
        from http.server import ThreadingHTTPServer
        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, "w.db")
        connect(db).close()
        started = []
        server.resync_in_background = lambda *a, **k: started.append(1) or True     # never call the real vendor in a test
        os.environ["TERMINAL49_WEBHOOK_SECRET"] = "s3cret"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(db, tmp, {}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/webhooks/terminal49" % srv.server_address[1]
        body = json.dumps({"data": {"attributes": {"event": "container.transport.vessel_loaded"}}}).encode()

        def post(sig):
            req = urllib.request.Request(url, data=body, method="POST", headers={server.SIGNATURE_HEADER: sig})
            try:
                return urllib.request.urlopen(req).status
            except urllib.error.HTTPError as e:
                return e.code
        try:
            self.assertEqual(post("bad"), 401)
            self.assertEqual(started, [])
            self.assertEqual(post(hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()), 200)
            self.assertEqual(started, [1])
            rows = connect(db).execute("SELECT valid FROM webhook_log ORDER BY id").fetchall()
            self.assertEqual([r[0] for r in rows], [0, 1])
        finally:
            srv.shutdown()
            os.environ.pop("TERMINAL49_WEBHOOK_SECRET", None)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = load_config()
        self.cfg["_path"] = os.path.join(self.tmp, "config.json")
        import json
        json.dump({"thresholds": {}, "email": {"mode": "dry-run", "to": []}, "scac_map": {"MAERSK": "MAEU"}}, open(self.cfg["_path"], "w"))
        self.conn = connect(os.path.join(self.tmp, "a.db"))

    def test_add_validate_update_delete(self):
        with self.assertRaises(actions.ActionError):
            actions.add_booking(self.conn, self.cfg, {"booking_no": "", "liner": "MAERSK"})
        with self.assertRaises(actions.ActionError):
            actions.add_booking(self.conn, self.cfg, {"booking_no": "B1", "liner": "NO SUCH LINE"})
        bid = actions.add_booking(self.conn, self.cfg, {"booking_no": "B1", "liner": "MAERSK", "pod": "Casablanca, Morocco", "container_nos": "AAAU1111111 BBBU2222222"})
        with self.assertRaises(actions.ActionError):
            actions.add_booking(self.conn, self.cfg, {"booking_no": "B1", "liner": "MAERSK"})       # duplicate
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM containers WHERE booking_id=?", (bid,)).fetchone()[0], 2)
        actions.update_booking(self.conn, bid, {"group_name": "Order 9", "remark1": "x"})
        b = self.conn.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
        self.assertEqual((b["group_name"], b["remark1"]), ("Order 9", "x"))
        for bad in ({"closed": 1}, {"buyer": "ACME"}, {"penalty_per_day": 5}, {"n_containers": "many"}):
            with self.assertRaises(actions.ActionError):
                actions.update_booking(self.conn, bid, bad)
        actions.add_note(self.conn, bid, "called buyer", "HK")
        actions.delete_booking(self.conn, bid)
        for t in ("bookings", "containers", "notes"):
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0], 0)

    def test_ack_and_settings(self):
        bid = actions.add_booking(self.conn, self.cfg, {"booking_no": "B2", "liner": "MAERSK"})
        self.conn.execute("INSERT INTO alerts(booking_id,rule,key,severity,title,created_at) VALUES (?,?,?,?,?,?)", (bid, "r", "k", "warn", "t", "2026-12-01T00:00"))
        aid = self.conn.execute("SELECT id FROM alerts").fetchone()[0]
        actions.ack_alert(self.conn, aid, "HK", "on it")
        self.assertEqual(self.conn.execute("SELECT ack_by FROM alerts").fetchone()[0], "HK")
        actions.unack_alert(self.conn, aid)
        self.assertIsNone(self.conn.execute("SELECT ack_at FROM alerts").fetchone()[0])
        actions.save_settings(self.cfg, {"thresholds": {"hub_wait_warn": 4}, "email": {"to": ["a@b.co"]}, "scac_map": {"ONE": "ONEY"}})
        import json
        disk = json.load(open(self.cfg["_path"]))
        self.assertEqual((disk["thresholds"]["hub_wait_warn"], disk["email"]["to"], disk["scac_map"]), (4, ["a@b.co"], {"ONE": "ONEY"}))
        for bad in ({"thresholds": {"hub_wait_warn": 99999}}, {"thresholds": {"nope": 1}}, {"email": {"to": ["x"]}}, {"scac_map": {"X": "toolongcode"}},
                    {"thresholds": {"eta_slip_warn": 9, "eta_slip_crit": 3}}):
            with self.assertRaises(actions.ActionError):
                actions.save_settings(self.cfg, bad)


class AuthTests(unittest.TestCase):
    def test_login_and_csrf(self):
        import json, threading, urllib.error, urllib.request
        from http.server import ThreadingHTTPServer
        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, "x.db")
        connect(db).close()
        os.environ["DASHBOARD_PASSWORD"] = "pw123"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(db, tmp, {}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % srv.server_address[1]

        def call(method, path, body=None, headers=None):
            h = {"X-Requested-With": "tracker"}
            h.update(headers or {})
            req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=h)
            try:
                r = urllib.request.urlopen(req)
                return r.status, r.headers.get("Set-Cookie")
            except urllib.error.HTTPError as e:
                return e.code, None
        try:
            self.assertEqual(call("GET", "/api/bookings")[0], 401)                        # closed without a login
            self.assertEqual(call("POST", "/api/login", {"password": "wrong"})[0], 401)
            code, cookie = call("POST", "/api/login", {"password": "pw123"})
            self.assertEqual(code, 200)
            self.assertIn("HttpOnly", cookie)
            sess = cookie.split(";")[0]
            self.assertEqual(call("GET", "/api/bookings", headers={"Cookie": sess})[0], 200)
            self.assertEqual(call("POST", "/api/bookings", {"booking_no": "Z", "liner": "X"}, headers={"Cookie": sess})[0], 400)   # logged in, but invalid data
            req = urllib.request.Request(base + "/api/bookings", data=b"{}", method="POST", headers={"Cookie": sess})              # no CSRF header
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req)
            self.assertEqual(cm.exception.code, 403)
        finally:
            srv.shutdown()
            os.environ.pop("DASHBOARD_PASSWORD", None)

    def test_refuses_open_network_without_password(self):
        os.environ.pop("DASHBOARD_PASSWORD", None)
        with self.assertRaises(SystemExit):
            server.serve(os.path.join(tempfile.mkdtemp(), "y.db"), ".", 0, {}, "0.0.0.0")



class HubWaitTests(unittest.TestCase):
    def _e(self, box, typ, ts):
        return {"container_no": box, "type": typ, "ts": ts, "planned": 0, "location": "Singapore"}

    def test_stops_waiting_once_loaded_on_onward_vessel(self):
        from tracker.ingest import hub_waiting
        ev = [self._e("A", "DISCHARGED_TS", "2026-11-23T17:35"), self._e("A", "LOADED_TS", "2026-11-30T22:37")]
        self.assertEqual(hub_waiting(ev, datetime(2026, 12, 4, 13, 0))[1], 0.0)

    def test_one_box_still_waiting_is_reported(self):
        from tracker.ingest import hub_waiting
        ev = [self._e("A", "DISCHARGED_TS", "2026-11-23T17:35"), self._e("A", "LOADED_TS", "2026-11-30T22:37"),
              self._e("B", "DISCHARGED_TS", "2026-11-25T00:00")]
        hub, days = hub_waiting(ev, datetime(2026, 12, 4, 0, 0))
        self.assertEqual(hub, "Singapore")
        self.assertAlmostEqual(days, 9.0, places=1)

    def test_box_at_destination_is_not_waiting_at_a_hub(self):
        from tracker.ingest import hub_waiting
        ev = [self._e("A", "DISCHARGED_TS", "2026-11-25T22:00"), self._e("A", "DISCHARGED_POD", "2026-11-26T00:00"),
              self._e("A", "DISCHARGED_TS", "2026-11-29T17:38")]      # line mislabels the destination terminal as a hub
        self.assertEqual(hub_waiting(ev, datetime(2026, 12, 7, 0, 0))[1], 0.0)



SAMPLE_SAT = [{"AIS": {"MMSI": 538005732, "TIMESTAMP": "2026-12-03 23:39:52 UTC", "LATITUDE": 12.07169, "LONGITUDE": 45.56266,
                       "COURSE": 259.0, "SPEED": 14.9, "HEADING": 254, "NAVSTAT": 0, "IMO": 9698628, "NAME": "SAN FELIPE",
                       "CALLSIGN": "V7GN7", "TYPE": 71, "A": 228, "B": 72, "C": 32, "D": 16, "DRAUGHT": 13.7,
                       "DESTINATION": "EGSCN", "LOCODE": "EGSCN", "ETA_AIS": "12-07 20:00", "ETA": "2026-12-07 20:00:00",
                       "SRC": "SAT", "ZONE": "Arabian Sea", "ECA": False, "DISTANCE_REMAINING": 1398,
                       "ETA_PREDICTED": "2026-12-07 21:30:17 UTC"},
               "MASTERDATA": {"IMO": 9698628, "NAME": "SAN FELIPE", "FLAG": "MH", "TYPE": "Container Ship", "BUILT": 2014,
                              "OWNER": "SFL LOIRE INC", "MAXDRAUGHT": 14.5, "GT": 97367, "DWT": 120964, "TEU": 8714},
               "VOYAGE": {"LOCODE": "LKCMB", "DEPARTURE": "2026-11-28 06:01:27 UTC", "LASTPORT": "Colombo", "LASTCOUNTRY": "Sri Lanka"}}]


class VesselPosTests(unittest.TestCase):
    def setUp(self):
        self.conn = connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        self.conn.execute("INSERT INTO bookings(booking_no, vessel, vessel_imo, status, closed) VALUES ('B1','SAN FELIPE','9698628','Mid Sea',0)")
        self.conn.execute("INSERT INTO vessels(imo,name,mmsi) VALUES ('9698628','SAN FELIPE','538005732')")
        self.conn.commit()

    def test_parse_every_field(self):
        p = vesselpos.parse_response(SAMPLE_SAT)
        self.assertEqual((p["src"], p["zone"], p["navstat"], p["eca"]), ("SAT", "Arabian Sea", 0, 0))
        self.assertEqual((p["length_m"], p["beam_m"], p["draught"], p["distance_remaining"]), (300.0, 48.0, 13.7, 1398.0))
        self.assertEqual((p["destination"], p["dest_locode"], p["callsign"], p["ship_type"]), ("EGSCN", "EGSCN", "V7GN7", 71))
        self.assertEqual(p["master"]["teu"], 8714)
        self.assertEqual(p["voyage"]["last_port"], "Colombo")
        self.assertTrue(p["eta_predicted"] and p["eta_ais"] and p["ts"] and p["voyage"]["last_departed"])
        self.assertEqual(vesselpos.navstat_name(1), "At anchor")
        self.assertEqual(vesselpos.ship_type_name(71), "Cargo ship")

    def test_not_available_values_are_dropped(self):
        d = [{"AIS": dict(SAMPLE_SAT[0]["AIS"], HEADING=511, COURSE=360, SPEED=102.3)}]
        p = vesselpos.parse_response(d)
        self.assertEqual((p["heading"], p["course"], p["speed"]), (None, None, None))
        self.assertIsNone(vesselpos.parse_response([{"AIS": dict(SAMPLE_SAT[0]["AIS"], LATITUDE=91)}]))
        self.assertIsNone(vesselpos.parse_response([]))

    def test_store_keeps_history_and_newest(self):
        now = datetime(2026, 12, 4, 12, 0)
        newer = vesselpos.parse_response(SAMPLE_SAT)
        older = dict(newer, ts="2026-11-28T19:30", src="TER", lat=7.8, lon=76.4)
        self.assertTrue(vesselpos.store(self.conn, newer, now))
        self.assertTrue(vesselpos.store(self.conn, older, now))
        self.assertFalse(vesselpos.store(self.conn, newer, now))                 # same fix twice is not stored twice
        v = self.conn.execute("SELECT * FROM vessels").fetchone()
        self.assertEqual((v["pos_src"], v["lat"], v["flag"], v["last_port"]), ("SAT", 12.07169, "MH", "Colombo"))   # newest wins
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM vessel_positions").fetchone()[0], 2)

    def test_gap_stretches_when_quota_is_short(self):
        now = datetime(2026, 12, 4)
        cfg = {"min_gap_minutes": 360, "reserve_calls": 25}
        self.assertEqual(vesselpos.min_gap_minutes({}, 4, now, cfg), 360)
        rich = vesselpos.min_gap_minutes({"remaining": 490, "period_end": "2027-01-03T00:00"}, 4, now, cfg)
        poor = vesselpos.min_gap_minutes({"remaining": 60, "period_end": "2027-01-03T00:00"}, 4, now, cfg)
        self.assertGreater(poor, rich)
        self.assertEqual(vesselpos.min_gap_minutes({"remaining": 10, "period_end": "2027-01-03T00:00"}, 4, now, cfg), 1e9)

    def test_fresh_terrestrial_is_kept_and_satellite_is_the_fallback(self):
        calls = []

        class Fake:
            def position(self_, imo, mmsi, sat=None, interval=None, extradata="x"):
                calls.append((sat, interval))
                return (None, {}) if sat == 0 else (vesselpos.parse_response(SAMPLE_SAT), {"remaining": "490", "limit": "500", "used": "10"})
        st = {}
        r = vesselpos.poll_vessel(self.conn, Fake(), {"imo": "9698628", "mmsi": "538005732", "name": "SAN FELIPE"}, datetime(2026, 12, 4, 12), st, log=lambda m: None)
        self.assertEqual(calls, [(0, 60), (1, None)])        # free terrestrial check with interval=60, then one satellite call
        self.assertEqual((r["new"], r["paid"], st["remaining"]), (1, 1, 490))

    def test_ais_confirms_a_departure_the_line_never_reported(self):
        now = datetime(2026, 12, 4, 12, 0)
        bid = self.conn.execute("SELECT id FROM bookings").fetchone()[0]
        self.conn.execute("UPDATE bookings SET status='Transshipment' WHERE id=?", (bid,))
        self.conn.execute("INSERT INTO events(booking_id,container_no,source,type,location,ts,planned,locode) VALUES (?,?,?,?,?,?,0,?)",
                          (bid, "C1", "terminal49", "LOADED_TS", "Colombo", "2026-11-27T20:00", "LKCMB"))
        self.conn.commit()
        vesselpos.store(self.conn, vesselpos.parse_response(SAMPLE_SAT), now)
        self.assertEqual(vesselpos.confirm_departures(self.conn, now, log=lambda m: None), 1)
        self.assertEqual(vesselpos.confirm_departures(self.conn, now, log=lambda m: None), 0)     # not twice
        self.assertEqual(self.conn.execute("SELECT status FROM bookings").fetchone()[0], "Mid Sea")

    def test_silent_ship_and_eta_drift_rules(self):
        now = datetime(2026, 12, 4, 12, 0)
        b = {"closed": 0, "status": "Mid Sea", "liner": "X", "pod": "Port", "pod_locode": "EGSCN", "vessel": "SAN FELIPE", "etd_pol": None,
             "etd_pol_original": None, "eta_pod": "2026-12-03T12:00", "eta_pod_original": None, "plant_gate_in": None, "plant_dispatch": None,
             "latest_delivery": None, "penalty_per_day": None, "free_days": None, "last_sync": iso(now)}
        ev = [{"type": "LOADED_POL", "planned": 0, "ts": "2026-11-20T00:00", "container_no": "", "location": "K", "locode": None}]
        v = {"name": "SAN FELIPE", "position_ts": "2026-12-04T05:00", "destination": "EGSCN", "dest_locode": "EGSCN",
             "eta_predicted": "2026-12-08T03:00", "eta_ais": None, "lat": 12.0, "lon": 45.0, "zone": "Arabian Sea"}
        rules = {f.rule: f for f in evaluate(b, ev, now, None, [], v, [])}
        self.assertIn("vessel_eta", rules)                                     # ship says 8 Dec, line says 3 Dec
        self.assertEqual(rules["vessel_eta"].severity, "crit")
        v2 = dict(v, position_ts="2026-11-25T05:00")
        rules2 = {f.rule: f for f in evaluate(b, ev, now, None, [], v2, [])}
        self.assertEqual(rules2["vessel_dark"].severity, "crit")               # silent for 9 days at sea
        self.assertNotIn("vessel_eta", rules2)
        v3 = dict(v, destination="OTHER", dest_locode="XXXXX")                  # bound elsewhere: no ETA comparison
        self.assertNotIn("vessel_eta", {f.rule for f in evaluate(b, ev, now, None, [], v3, [])})



class CompareTests(unittest.TestCase):
    def test_agree_stale_elsewhere_and_scoring(self):
        conn = connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        conn.execute("INSERT INTO bookings(booking_no,pod,pod_locode,eta_pod,eta_pod_original,vessel,vessel_imo,status,closed) VALUES ('B1','Haiphong','VNHPH','2026-12-05T22:30','2026-12-05T22:30','KN','1','Mid Sea',0)")
        conn.execute("INSERT INTO vessels(imo,name,mmsi,destination,dest_locode,position_ts,last_port,last_port_locode,last_departed) VALUES ('1','KN','2','HAIPHONG VNHPH',NULL,'2026-12-04T10:00','Singapore','SGSIN','2026-12-01T02:00')")
        conn.execute("INSERT INTO vessel_positions(imo,ts,lat,lon,src,destination,eta_ais) VALUES ('1','2026-12-04T10:00',14.5,109.4,'TER','HAIPHONG VNHPH','2026-12-05T23:00')")
        conn.commit()
        r = compare.compute(conn, datetime(2026, 12, 4, 12))["bookings"][0]
        self.assertEqual(r["kind"], "agree")
        conn.execute("UPDATE vessels SET destination='SINGAPORE', dest_locode='SGSIN'")
        conn.execute("UPDATE vessel_positions SET destination='SINGAPORE', eta_ais='2026-12-02T00:00'")
        conn.commit()
        self.assertEqual(compare.compute(conn, datetime(2026, 12, 4, 12))["bookings"][0]["kind"], "stale")
        conn.execute("UPDATE vessels SET destination='HAIPHONG VNHPH', dest_locode=NULL")
        conn.execute("UPDATE vessel_positions SET destination='HAIPHONG VNHPH', eta_ais='2026-12-06T10:00'")
        conn.execute("INSERT INTO events(booking_id,container_no,source,type,location,ts,planned) VALUES (1,'C1','terminal49','ARRIVED_POD','Haiphong','2026-12-06T09:00',0)")
        conn.commit()
        res = compare.compute(conn, datetime(2026, 12, 7))
        self.assertEqual(res["bookings"][0]["kind"], "arrived")
        self.assertEqual(res["summary"]["winner"], "ship")          # ship ETA off by 1 h, line ETA off by 10.5 h
        self.assertIn("Measured against real arrivals", compare.text_report(res))



class ArrivalAlertTests(unittest.TestCase):
    PORT = {"name": "Haiphong", "lat": 20.86, "lon": 106.72}

    def booking(self, eta):
        return {"closed": 0, "status": "Mid Sea", "liner": "PIL", "pod": "Haiphong", "pod_locode": "VNHPH", "vessel": "KOTA NAZIM",
                "etd_pol": None, "etd_pol_original": None, "eta_pod": eta, "eta_pod_original": eta, "plant_gate_in": None,
                "plant_dispatch": None, "latest_delivery": None, "penalty_per_day": None, "free_days": None, "last_sync": "2026-12-04T09:00"}

    EV = [{"type": "DEPARTED_POL", "planned": 0, "ts": "2026-11-17T00:00", "container_no": "", "location": "Kolkata", "locode": "INCCU"}]

    def arrival(self, eta, now, events=None, vessel=None):
        found = evaluate(self.booking(eta), self.EV if events is None else events, now, None, [], vessel, [], self.PORT)
        return next((f for f in found if f.rule == "arrival"), None)

    def test_daily_notice_from_seven_days_and_counts_down(self):
        eta = "2026-12-10T12:00"
        self.assertIsNone(self.arrival(eta, datetime(2026, 12, 2, 9, 0)))                 # 8 days out: too early
        keys = [self.arrival(eta, datetime(2026, 12, 3 + i, 9, 0)).key for i in range(7)]
        self.assertEqual(keys, ["in:7", "in:6", "in:5", "in:4", "in:3", "in:2", "in:1"])  # one new key a day
        self.assertEqual(self.arrival(eta, datetime(2026, 12, 10, 9, 0)).key, "in:0")
        self.assertEqual(self.arrival(eta, datetime(2026, 12, 3, 9, 0)).severity, "info")
        self.assertEqual(self.arrival(eta, datetime(2026, 12, 8, 9, 0)).severity, "warn")  # 48 hours or less

    def test_day_turns_over_at_alert_hour_not_midnight(self):
        eta = "2026-12-10T12:00"
        self.assertEqual(self.arrival(eta, datetime(2026, 12, 8, 3, 0)).key, "in:3")      # still yesterday's notice at 03:00
        self.assertEqual(self.arrival(eta, datetime(2026, 12, 8, 8, 0)).key, "in:2")

    def test_wording_within_48_hours(self):
        f = self.arrival("2026-12-10T12:00", datetime(2026, 12, 9, 9, 0))
        self.assertIn("tomorrow", f.title)
        self.assertIn("about 27 hours", f.title)

    def test_arrived_by_line_event_and_by_ais(self):
        ev = self.EV + [{"type": "ARRIVED_POD", "planned": 0, "ts": "2026-12-09T22:00", "container_no": "C", "location": "Haiphong", "locode": "VNHPH"}]
        f = self.arrival("2026-12-10T12:00", datetime(2026, 12, 10, 9, 0), ev)
        self.assertEqual((f.key, f.severity), ("arrived", "warn"))
        self.assertIn("ARRIVED", f.title)
        ship = {"name": "KOTA NAZIM", "lat": 20.85, "lon": 106.80, "position_ts": "2026-12-10T08:00", "navstat": 5, "speed_knots": 0.0}
        f2 = self.arrival("2026-12-10T12:00", datetime(2026, 12, 10, 9, 0), None, ship)
        self.assertEqual(f2.key, "arrived")
        self.assertIn("AIS", f2.detail)
        far = dict(ship, lat=19.0)
        self.assertEqual(self.arrival("2026-12-10T12:00", datetime(2026, 12, 10, 9, 0), None, far).key, "in:0")

    def test_overdue_repeats_daily_and_turns_critical(self):
        self.assertEqual(self.arrival("2026-12-05T12:00", datetime(2026, 12, 7, 9, 0)).key, "overdue:2")
        self.assertEqual(self.arrival("2026-12-05T12:00", datetime(2026, 12, 7, 9, 0)).severity, "warn")
        self.assertEqual(self.arrival("2026-12-05T12:00", datetime(2026, 12, 10, 9, 0)).severity, "crit")

    def test_no_notice_before_the_ship_has_sailed(self):
        self.assertIsNone(self.arrival("2026-12-10T12:00", datetime(2026, 12, 9, 9, 0), []))

    def test_one_alert_per_day_in_the_database(self):
        conn = connect(os.path.join(tempfile.mkdtemp(), "t.db"))
        conn.execute("INSERT INTO bookings(booking_no,liner,pod,pod_locode,vessel,status,eta_pod,closed) VALUES ('B1','PIL','Haiphong','VNHPH','KN','Mid Sea','2026-12-10T12:00',0)")
        conn.execute("INSERT INTO events(booking_id,container_no,source,type,location,ts,planned) VALUES (1,'C','t','DEPARTED_POL','Kolkata','2026-11-17T00:00',0)")
        conn.commit()
        for h in (9, 11, 15):                                                              # many runs on one day: still one alert
            alerts.refresh_alerts(conn, datetime(2026, 12, 6, h), {})
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alerts WHERE rule='arrival'").fetchone()[0], 1)
        alerts.refresh_alerts(conn, datetime(2026, 12, 7, 9), {})                          # next day: yesterday's resolves, a new one opens
        rows = conn.execute("SELECT key, status FROM alerts WHERE rule='arrival' ORDER BY id").fetchall()
        self.assertEqual([(r["key"], r["status"]) for r in rows], [("in:4", "resolved"), ("in:3", "new")])


class LegsTests(unittest.TestCase):
    def test_route_from_northern_andaman_is_sane(self):
        nm = geo.length_nm(geo.sea_route((15.36, 93.62), (16.12, 108.22)))
        self.assertLess(nm, 2500)

    def test_own_eta_is_fix_time_plus_distance_over_speed(self):
        from tracker import legs
        v = {"lat": 6.0, "lon": 80.0, "position_ts": "2026-12-04T00:00", "speed_knots": 12.0}
        e = legs.own_eta(v, [], (6.94, 79.85), datetime(2026, 12, 4, 1, 0))
        self.assertEqual(e["speed_knots"], 12.0)
        self.assertAlmostEqual((datetime.fromisoformat(e["eta"]) - datetime(2026, 12, 4)).total_seconds() / 3600, e["distance_nm"] / 12.0, delta=0.02)

    def test_no_eta_from_old_fix_or_stopped_ship(self):
        from tracker import legs
        v = {"lat": 6.0, "lon": 80.0, "position_ts": "2026-11-20T00:00", "speed_knots": 12.0}
        self.assertIsNone(legs.own_eta(v, [], (6.94, 79.85), datetime(2026, 12, 4)))
        v = {"lat": 6.0, "lon": 80.0, "position_ts": "2026-12-04T00:00", "speed_knots": 0.2}
        self.assertIsNone(legs.own_eta(v, [], (6.94, 79.85), datetime(2026, 12, 4, 1)))

    def test_leg_vessels_and_voyage_change(self):
        from tracker import legs
        ev = [{"type": "DEPARTED_POL", "planned": 0, "ts": "2026-11-01T00:00", "location": "A", "locode": "AAAAA", "lat": 22.0, "lon": 88.0, "vessel": "ONE", "voyage": "1S"},
              {"type": "ARRIVED_TS", "planned": 0, "ts": "2026-11-05T00:00", "location": "B", "locode": "BBBBB", "lat": 6.9, "lon": 79.8, "vessel": "ONE", "voyage": "1S"},
              {"type": "DEPARTED_TS", "planned": 0, "ts": "2026-11-07T00:00", "location": "B", "locode": "BBBBB", "lat": 6.9, "lon": 79.8, "vessel": "TWO", "voyage": "2W"},
              {"type": "ARRIVED_POD", "planned": 1, "ts": "2026-12-20T00:00", "location": "C", "locode": "CCCCC", "lat": 35.9, "lon": -5.5, "vessel": "", "voyage": "3W"}]
        for e in ev:
            e.setdefault("container_no", "")
        res = legs.compute({}, ev, {}, {}, {}, datetime(2026, 12, 4))
        self.assertEqual([(l["vessel"], l["status"]) for l in res], [("ONE", "done"), ("TWO", "active")])
        self.assertTrue(res[1]["voyage_changes"])


class BestEtaTests(unittest.TestCase):
    NOW = datetime(2026, 12, 4, 12, 0)
    B = {"status": "Mid Sea", "pod_locode": "VNHPH", "eta_pod": "2026-12-07T12:00"}
    V = {"position_ts": "2026-12-04T06:00", "destination": "HAIPHONG", "dest_locode": "VNHPH", "eta_predicted": "2026-12-06T08:00"}

    def best(self, **kw):
        from tracker import legs
        v = dict(self.V, **kw.pop("v", {}))
        return legs.best_eta(dict(self.B, **kw.pop("b", {})), v, self.NOW)

    def test_switches_to_ship_when_close_fresh_and_bound_for_pod(self):
        r = self.best()
        self.assertEqual((r["source"], r["eta"]), ("ship", "2026-12-06T08:00"))
        self.assertLess(r["shift_days"], 0)

    def test_stays_with_line_otherwise(self):
        for kw in ({"v": {"destination": "IN CCU", "dest_locode": ""}}, {"v": {"position_ts": "2026-12-02T06:00"}},
                   {"v": {"eta_predicted": None}}, {"v": {"eta_predicted": "2026-12-01T00:00"}},
                   {"b": {"eta_pod": "2026-12-25T00:00"}, "v": {"eta_predicted": "2026-12-24T00:00"}}, {"b": {"status": "At POD"}}):
            r = self.best(**kw)
            self.assertEqual(r["source"], "line", kw)
            self.assertTrue(r["reason"])

    def test_eta_panel_lists_every_source_with_reasons(self):
        from tracker import legs
        v = dict(self.V, destination="EGSCN", dest_locode="", lat=6.0, lon=80.0, speed_knots=12.0, eta_ais="2026-12-06T10:00")
        r = legs.eta_sources(self.B, v, [], (6.94, 79.85), 2, self.NOW)
        self.assertEqual([x["key"] for x in r["rows"]], ["line", "vendor", "crew", "own"])
        self.assertFalse(r["rows"][1]["applies"])
        self.assertIn("EGSCN", r["rows"][1]["reason"])
        self.assertTrue(r["rows"][3]["applies"])
        self.assertEqual(r["rows"][0]["note"], "changed 2 times")


class DwellTests(unittest.TestCase):
    NOW = datetime(2026, 12, 4, 12, 0)

    def ev(self, typ, ts, loc, box="B1", planned=0):
        return {"type": typ, "ts": ts, "location": loc, "locode": "", "container_no": box, "planned": planned}

    def test_stages_and_late_loaded_report_is_not_a_new_stay(self):
        from tracker import dwell
        evs = [self.ev("GATE_IN_POL", "2026-11-12T16:30", "Kolkata"), self.ev("DEPARTED_POL", "2026-11-17T00:00", "Kolkata"),
               self.ev("LOADED_POL", "2026-11-17T01:06", "Kolkata"), self.ev("ARRIVED_TS", "2026-11-23T00:00", "Singapore"),
               self.ev("LOADED_TS", "2026-11-25T00:00", "Singapore"), self.ev("ARRIVED_POD", "2026-12-01T12:00", "Haiphong")]
        st = dwell.booking_stages(evs, self.NOW)
        self.assertEqual([(s["stage"], s["ongoing"]) for s in st], [("pol", False), ("hub", False), ("pod", True)])
        self.assertAlmostEqual(st[1]["days"], 2.0, places=1)
        self.assertAlmostEqual(st[2]["days"], 3.0, places=1)

    def test_loaded_two_days_after_sailing_is_not_cargo_waiting(self):
        from tracker import dwell
        evs = [self.ev("GATE_IN_POL", "2026-11-10T10:00", "Haldia"), self.ev("DEPARTED_POL", "2026-11-16T01:30", "Haldia"),
               self.ev("LOADED_POL", "2026-11-18T02:36", "Haldia"), self.ev("ARRIVED_TS", "2026-11-23T01:30", "Colombo"),
               self.ev("LOADED_TS", "2026-11-28T01:00", "Colombo")]
        self.assertIsNone(dwell.waiting_now(evs, self.NOW, "pol"))

    def test_port_called_destination_but_box_shipped_on_is_not_waiting_there(self):
        from tracker import dwell
        evs = [self.ev("DISCHARGED_POD", "2026-11-23T12:07", "Singapore"), self.ev("LOADED_TS", "2026-11-30T17:07", "Singapore"),
               self.ev("DEPARTED_TS", "2026-12-01T02:48", "Singapore")]
        self.assertIsNone(dwell.waiting_now(evs, self.NOW, "pod"))

    def test_planned_events_are_ignored_and_boxes_counted_once(self):
        from tracker import dwell
        evs = [self.ev("GATE_IN_POL", "2026-11-30T00:00", "Kolkata", "A"), self.ev("GATE_IN_POL", "2026-11-30T00:00", "Kolkata", "B"),
               self.ev("DEPARTED_POL", "2026-12-20T00:00", "Kolkata", "A", planned=1)]
        st = dwell.booking_stages(evs, self.NOW)
        self.assertEqual((len(st), st[0]["boxes"], st[0]["ongoing"]), (1, 2, True))

    def test_stuck_alerts_use_thresholds_and_clear_when_cargo_moves(self):
        b = {"closed": 0, "status": "At POL", "liner": "ONE", "pod": "Da-Nang", "pod_locode": "VNDAD", "vessel": None, "etd_pol": None,
             "etd_pol_original": None, "eta_pod": None, "eta_pod_original": None, "plant_gate_in": None, "plant_dispatch": None,
             "latest_delivery": None, "penalty_per_day": None, "free_days": None, "last_sync": "2026-12-04T09:00"}
        evs = [self.ev("GATE_IN_POL", "2026-11-26T12:00", "Kolkata")]          # 8 days
        f = [x for x in evaluate(b, evs, self.NOW, None, [], None, [], None) if x.rule == "pol_wait"]
        self.assertEqual((len(f), f[0].severity), (1, "warn"))
        evs2 = evs + [self.ev("DEPARTED_POL", "2026-12-01T00:00", "Kolkata"), self.ev("ARRIVED_POD", "2026-11-30T12:00", "Da-Nang")]
        rules = {x.rule: x for x in evaluate(b, evs2, self.NOW, None, [], None, [], None)}
        self.assertNotIn("pol_wait", rules)
        self.assertEqual(rules["pod_wait"].severity, "warn")                     # 4 days, warn at 3


class WatchTests(unittest.TestCase):
    NOW = datetime(2026, 12, 4, 12, 0)

    def test_cross_track_distance(self):
        from tracker import watch
        line = [(0.0, 0.0), (0.0, 10.0)]
        self.assertAlmostEqual(watch.cross_track_nm((1.0, 5.0), line), 60.0, delta=1.0)
        self.assertAlmostEqual(watch.cross_track_nm((0.0, 12.0), line), 120.0, delta=1.0)

    def test_zone_entry_only_with_fresh_position(self):
        from tracker import watch
        v = {"lat": 12.0, "lon": 45.5, "position_ts": "2026-12-04T06:00"}
        self.assertEqual([z["zone"] for z in watch.zones_inside(v, None, self.NOW)], ["Red Sea and Gulf of Aden", "Somali coast and Indian Ocean piracy area"])
        self.assertEqual(watch.zones_inside(dict(v, position_ts="2026-11-20T06:00"), None, self.NOW), [])
        self.assertEqual(watch.zones_inside(dict(v, lat=-30.0), None, self.NOW), [])

    def pos(self, hours_ago, kn, navstat=0, lat=0.0, lon=-30.0):
        return {"ts": (self.NOW - timedelta(hours=hours_ago)).isoformat(timespec="minutes"), "speed_knots": kn, "navstat": navstat, "lat": lat, "lon": lon}

    def test_slow_and_stopped_at_sea(self):
        from tracker import watch
        v = {"lat": 0.0, "lon": -30.0}
        slow = watch.slow_at_sea(v, [self.pos(18, 4.0), self.pos(12, 3.5), self.pos(2, 4.5)], [], self.NOW, 6, 12)
        self.assertEqual(slow["kind"], "slow")
        stop = watch.slow_at_sea(v, [self.pos(18, 0.2), self.pos(12, 0.1), self.pos(2, 0.3)], [], self.NOW, 6, 12)
        self.assertEqual(stop["kind"], "stopped")
        self.assertIsNone(watch.slow_at_sea(v, [self.pos(18, 4.0), self.pos(12, 9.0), self.pos(2, 4.5)], [], self.NOW, 6, 12))     # sped up in between
        self.assertIsNone(watch.slow_at_sea(v, [self.pos(18, 0.2, 1), self.pos(12, 0.1, 1), self.pos(2, 0.3, 1)], [], self.NOW, 6, 12))  # at anchor
        self.assertIsNone(watch.slow_at_sea(v, [self.pos(18, 4.0), self.pos(2, 4.5)], [(0.1, -30.1)], self.NOW, 6, 12))             # next to a port

    def test_deviation_rule_fires_when_far_from_route(self):
        from tracker import watch
        ev = [{"type": "DEPARTED_POL", "planned": 0, "ts": "2026-11-20T00:00", "location": "A", "locode": "AAAAA", "lat": 6.9, "lon": 79.8, "container_no": ""},
              {"type": "ARRIVED_POD", "planned": 1, "ts": "2026-12-30T00:00", "location": "C", "locode": "CCCCC", "lat": 35.9, "lon": -5.5, "container_no": ""}]
        on = {"lat": 12.0, "lon": 45.0, "position_ts": "2026-12-04T06:00"}
        off = {"lat": -20.0, "lon": 60.0, "position_ts": "2026-12-04T06:00"}
        self.assertLess(watch.deviation(on, ev, self.NOW)["off_nm"], 200)
        self.assertGreater(watch.deviation(off, ev, self.NOW)["off_nm"], 500)


class ShareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        c = self.conn
        for i, (no, buyer, grp, pod) in enumerate([("B1", "Acme", "Order 7", "Haiphong"), ("B2", "Acme", "Order 7", "Da Nang"), ("B3", "Other Co", "", "Haiphong")], 1):
            c.execute("INSERT INTO bookings(id, booking_no, liner, buyer, group_name, pod, status, eta_pod, n_containers, closed, penalty_per_day, remark1, free_days, last_sync) "
                      "VALUES (?,?,?,?,?,?,?,?,?,0,?,?,?,?)",
                      (i, no, "ONE", buyer, grp, pod, "Mid Sea", "2026-12-20T00:00", 2, 5000, "SECRET REMARK", 7, "2026-12-04T09:00"))
            c.execute("INSERT INTO containers(booking_id, container_no) VALUES (?,?)", (i, "ABCU000000%d" % i))
            c.execute("INSERT INTO notes(booking_id, created_at, text) VALUES (?,?,?)", (i, "2026-12-01T00:00", "INTERNAL NOTE"))
        c.commit()

    def test_groups_count_containers_and_skip_nothing(self):
        with self.assertRaises(actions.ActionError):
            sharing.groups(self.conn, "buyer")
        by_group = {x["value"]: x for x in sharing.groups(self.conn, "group_name")}
        self.assertEqual(len(by_group["Order 7"]["shipments"]), 2)
        self.assertEqual((by_group[""]["name"], len(by_group[""]["shipments"])), ("(not set)", 1))   # no group: listed, not hidden

    def test_link_shows_only_what_the_buyer_may_see(self):
        r = sharing.create(self.conn, "booking", booking_id=1, days=7)
        d = sharing.public_view(self.conn, r["token"])
        text = str(d)
        for secret in ("SECRET REMARK", "INTERNAL NOTE", "5000", "penalty", "free_days", "Other Co", "B2", "B3"):
            self.assertNotIn(secret, text)
        self.assertEqual((d["shipments"][0]["booking_no"], d["shipments"][0]["containers"]), ("B1", ["ABCU0000001"]))

    def test_group_link_follows_the_group_and_hides_other_groups(self):
        r = sharing.create(self.conn, "group", group_by="group_name", group_value="Order 7")
        self.assertEqual(sorted(s["booking_no"] for s in sharing.public_view(self.conn, r["token"])["shipments"]), ["B1", "B2"])
        self.conn.execute("UPDATE bookings SET group_name='Order 7' WHERE id=3")
        self.conn.commit()
        self.assertEqual(len(sharing.public_view(self.conn, r["token"])["shipments"]), 3)           # added later, same link

    def test_expiry_revoke_and_bad_tokens(self):
        now = datetime(2026, 12, 4, 12, 0)
        r = sharing.create(self.conn, "booking", booking_id=1, days=1, now=now)
        self.assertIsNotNone(sharing.public_view(self.conn, r["token"], now + timedelta(hours=23)))
        self.assertIsNone(sharing.public_view(self.conn, r["token"], now + timedelta(hours=25)))    # expired
        r2 = sharing.create(self.conn, "booking", booking_id=2, days=None, now=now)
        self.assertIsNotNone(sharing.public_view(self.conn, r2["token"], now + timedelta(days=900)))  # never expires
        sharing.revoke(self.conn, r2["id"])
        self.assertIsNone(sharing.public_view(self.conn, r2["token"]))
        for bad in ("", "nope", "x" * 500, None):
            self.assertIsNone(sharing.public_view(self.conn, bad))
        self.assertGreaterEqual(len(r["token"]), 30)

    def test_create_validation_and_view_count(self):
        with self.assertRaises(actions.ActionError):
            sharing.create(self.conn, "booking", booking_id=99)
        with self.assertRaises(actions.ActionError):
            sharing.create(self.conn, "group", group_by="group_name", group_value="")
        with self.assertRaises(actions.ActionError):
            sharing.create(self.conn, "group", group_by="group_name", group_value="Nobody")
        with self.assertRaises(actions.ActionError):
            sharing.create(self.conn, "booking", booking_id=1, days=9999)
        r = sharing.create(self.conn, "booking", booking_id=1)
        sharing.public_view(self.conn, r["token"])
        sharing.public_view(self.conn, r["token"])
        self.assertEqual(sharing.get(self.conn, r["id"])["views"], 2)


class VesselIdTests(unittest.TestCase):
    class FakeClient:
        def __init__(self, name): self.name = name
        def position(self, imo, mmsi, **kw):
            return ({"name": self.name}, {}) if self.name else (None, {})

    def setUp(self):
        import json
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        self.cfg = {"_path": os.path.join(self.tmp, "config.json")}
        with open(self.cfg["_path"], "w") as f:
            json.dump({"providers": {"timetocargo": {}}}, f)
        for i, (no, ship, st) in enumerate([("B1", "NEW STAR", "Mid Sea"), ("B2", "NEW STAR", "Mid Sea"), ("B3", "DONE SHIP", "At POD"), ("B4", "", "Mid Sea")], 1):
            self.conn.execute("INSERT INTO bookings(id, booking_no, liner, vessel, status, closed) VALUES (?,?,?,?,?,0)", (i, no, "ONE", ship, st))
        self.conn.commit()

    def test_lists_only_untracked_ships_on_sailing_shipments(self):
        from tracker import vesselids
        m = vesselids.missing(self.conn)
        self.assertEqual([(x["name"], x["bookings"]) for x in m], [("NEW STAR", ["B1", "B2"])])      # arrived and nameless ones are not listed

    def test_check_digit_and_lengths(self):
        from tracker import vesselids
        self.assertTrue(vesselids.imo_ok("9245770"))
        self.assertFalse(vesselids.imo_ok("9245771"))
        for bad_imo, bad_mmsi in (("9245771", "220164000"), ("9245770", "22016400")):
            with self.assertRaises(actions.ActionError):
                vesselids.save(self.conn, self.cfg, "NEW STAR", bad_imo, bad_mmsi, verify=False)

    def test_wrong_ship_is_not_saved_and_right_ship_is(self):
        import json
        from tracker import vesselids
        with self.assertRaises(actions.ActionError):
            vesselids.save(self.conn, self.cfg, "NEW STAR", "9245770", "220164000", client=self.FakeClient("OTHER SHIP"))
        with self.assertRaises(actions.ActionError):
            vesselids.save(self.conn, self.cfg, "NEW STAR", "9245770", "220164000", client=self.FakeClient(None))
        self.assertEqual(vesselids.missing(self.conn)[0]["name"], "NEW STAR")
        r = vesselids.save(self.conn, self.cfg, "New Star", "IMO 9245770", "220164000", client=self.FakeClient("NEW STAR"))
        self.assertEqual((r["imo"], r["shipments"]), ("9245770", 2))
        self.assertEqual(vesselids.missing(self.conn), [])
        with open(self.cfg["_path"]) as f:
            self.assertEqual(json.load(f)["providers"]["timetocargo"]["vessel_ids"]["NEW STAR"], {"imo": "9245770", "mmsi": "220164000"})


class VesselApiCompareTests(unittest.TestCase):
    class Fake:
        def __init__(self, table): self.table, self.calls = table, 0
        def position(self, imo):
            self.calls += 1
            return self.table.get(imo)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "t.db")
        self.conn = connect(self.db)
        for i, (imo, name) in enumerate([("9000001", "SHIP A"), ("9000002", "SHIP B"), ("9000003", "SHIP C")], 1):
            self.conn.execute("INSERT INTO vessels(imo,name,mmsi) VALUES (?,?,?)", (imo, name, "20000000%d" % i))
            self.conn.execute("INSERT INTO bookings(booking_no, vessel, vessel_imo, closed) VALUES (?,?,?,0)", ("BK%d" % i, name, imo))
        now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M")
        for imo, src in (("9000001", "SAT"), ("9000002", "TER")):                        # SHIP C has no Zylalabs position
            self.conn.execute("INSERT INTO vessel_positions(imo, ts, ts_utc, lat, lon, src) VALUES (?,?,?,?,?,?)", (imo, now, now, 10.0, 80.0, src))
        self.conn.commit()

    def test_compare_counts_who_has_a_position_and_stays_in_budget(self):
        from tracker import vesselapi
        now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M")
        fake = self.Fake({"9000002": {"name": "SHIP B", "lat": 10.5, "lon": 80.0, "ts_utc": now}, "9000003": {"name": "SHIP C", "lat": 1.0, "lon": 1.0, "ts_utc": now}})
        rows = vesselapi.compare(self.conn, self.db, fake)
        sm = vesselapi.summarize(rows)
        self.assertEqual((sm["zylalabs_has_position"], sm["vesselapi_has_position"], sm["both"]), (2, 2, 1))
        self.assertEqual((sm["only_zylalabs"], sm["only_vesselapi"]), (["SHIP A"], ["SHIP C"]))
        both = [r for r in rows if r["name"] == "SHIP B"][0]
        self.assertTrue(28 <= both["apart_nm"] <= 32)                                    # half a degree of latitude is about 30 nm
        self.assertEqual(fake.calls, 3)
        with self.assertRaises(vesselapi.VesselApiError):                               # a tight budget stops it before any call
            vesselapi.compare(self.conn, self.db, fake, budget=4)
        self.assertEqual(fake.calls, 3)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM vessel_positions").fetchone()[0], 2)   # the comparison never writes positions


class AutoLookupTests(unittest.TestCase):
    class VA:
        def __init__(self, table): self.table, self.queries = table, []
        def search(self, name, vessel_type=None, limit=10):
            self.queries.append((name, vessel_type))
            return list(self.table.get((name, vessel_type), []))

    class Z:
        def __init__(self, names): self.names = names
        def position(self, imo, mmsi, **kw):
            n = self.names.get(imo)
            return ({"name": n}, {}) if n else (None, {})

    def setUp(self):
        import json
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "t.db")
        self.conn = connect(self.db)
        self.cfg = {"_path": os.path.join(self.tmp, "config.json")}
        with open(self.cfg["_path"], "w") as f:
            json.dump({"providers": {"timetocargo": {}}}, f)
        for i, n in enumerate(["GOOD STAR", "TWIN ONE", "NOBODY", "WRONG SHIP", "SPACE ONE"], 1):
            self.conn.execute("INSERT INTO bookings(booking_no, vessel, status, closed) VALUES (?,?,?,0)", ("BK%d" % i, n, "Mid Sea"))
        self.conn.commit()
        row = lambda n, imo, mmsi, t="Container Ship": {"name": n, "imo": imo, "mmsi": mmsi, "type": t, "flag": "SG", "built": 2010}
        self.va = self.VA({
            ("GOOD STAR", "Container Ship"): [row("GOOD STAR", "9245770", "220164000")],
            ("TWIN ONE", "Container Ship"): [row("TWIN ONE", "9245770", "220164000"), row("TWIN ONE", "9418652", "636019523")],
            ("WRONG SHIP", "Container Ship"): [row("WRONG SHIP", "9323508", "441399000")],
            ("SPACE ONE", None): [],
            ("SPACE%ONE", None): [row("SPACEONE", "9633953", "372723000", "General Cargo"), row("SPACEONE", "9356309", "311000921", "Yacht")]})
        self.z = self.Z({"9245770": "GOOD STAR", "9323508": "SOMETHING ELSE", "9633953": "SPACE ONE"})

    def test_saves_only_a_single_confirmed_match_and_explains_the_rest(self):
        import json
        from tracker import vesselids, vesselapi
        r = vesselids.auto_resolve(self.conn, self.cfg, self.db, self.va, zyla=self.z)
        self.assertEqual(sorted(r["saved"]), ["GOOD STAR", "SPACE ONE"])     # the second needed the wildcard retry and ignored the yacht
        self.assertEqual(r["ambiguous"], ["TWIN ONE"])
        self.assertEqual(r["not_found"], ["NOBODY"])
        self.assertEqual(r["check_failed"], ["WRONG SHIP"])                  # found, but Zylalabs says it is another ship
        with open(self.cfg["_path"]) as f:
            ids = json.load(f)["providers"]["timetocargo"]["vessel_ids"]
        self.assertEqual(sorted(ids), ["GOOD STAR", "SPACE ONE"])
        self.assertEqual(sorted(x["name"] for x in vesselids.missing(self.conn)), ["NOBODY", "TWIN ONE", "WRONG SHIP"])
        notes = vesselids.load_lookup(self.db)
        self.assertEqual(notes["TWIN ONE"]["status"], "ambiguous")
        self.assertIn("did not pass the check", notes["WRONG SHIP"]["note"])
        self.assertEqual(vesselapi.calls_this_month(vesselapi.load_state(self.db), datetime.now()), r["calls"])

    def test_does_not_retry_too_soon_and_stops_at_the_budget(self):
        from tracker import vesselids
        vesselids.auto_resolve(self.conn, self.cfg, self.db, self.va, zyla=self.z)
        n = len(self.va.queries)
        again = vesselids.auto_resolve(self.conn, self.cfg, self.db, self.va, zyla=self.z)
        self.assertEqual(len(self.va.queries), n)                             # tried within the last 7 days: no new calls
        self.assertEqual(sorted(again["skipped"]), ["NOBODY", "TWIN ONE", "WRONG SHIP"])
        forced = vesselids.auto_resolve(self.conn, self.cfg, self.db, self.va, zyla=self.z, force=True, budget=0)
        self.assertIn("budget", forced["error"])                              # a zero budget makes no call at all
        self.assertEqual(len(self.va.queries), n)


class InsightsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        self.now = datetime(2026, 12, 5, 9, 0)
        ins = "INSERT INTO bookings(booking_no, liner, pod, status, n_containers, eta_pod, eta_pod_original, closed) VALUES (?,?,?,?,?,?,?,0)"
        self.conn.execute(ins, ("B1", "MAERSK", "Rotterdam", "Mid Sea", 2, "2026-12-14 00:00:00", "2026-12-08 00:00:00"))
        self.conn.execute(ins, ("B2", "MAERSK", "Antwerp", "Mid Sea", 1, "2026-12-09 00:00:00", "2026-12-09 00:00:00"))
        self.conn.execute(ins, ("B3", "CMA CGM", "Antwerp", "Mid Sea", 3, "2026-12-20 00:00:00", "2026-12-19 00:00:00"))
        for bid, seen, eta in ((1, "2026-12-01 10:00:00", "2026-12-08 00:00:00"), (1, "2026-12-03 10:00:00", "2026-12-11 00:00:00"), (1, "2026-12-04 10:00:00", "2026-12-14 00:00:00")):
            self.conn.execute("INSERT INTO eta_history(booking_id, seen_at, eta_pod) VALUES (?,?,?)", (bid, seen, eta))
        self.conn.commit()

    def test_delay_tracker_lists_each_eta_change(self):
        from tracker import insights
        d = insights.delays(self.conn, self.now)
        self.assertEqual([x["booking_no"] for x in d], ["B1", "B3"])
        self.assertEqual(d[0]["moved_days"], 6.0)
        self.assertEqual([h["change_days"] for h in d[0]["history"]], [3.0, 3.0])

    def test_reliability_counts_on_time_by_line(self):
        from tracker import insights
        r = {x["liner"]: x for x in insights.reliability(self.conn, self.now)}
        self.assertEqual(r["MAERSK"]["on_time_pct"], 50)
        self.assertEqual(r["CMA CGM"]["on_time_pct"], 100)
        self.assertEqual(r["MAERSK"]["worst_slip_days"], 6.0)

    def test_calendar_and_summary(self):
        from tracker import insights
        c = insights.calendar(self.conn, "2026-12", self.now)
        self.assertEqual(c["total_shipments"], 3)
        self.assertEqual(sorted(c["days"]), ["2026-12-09", "2026-12-14", "2026-12-20"])
        s = insights.summary(self.conn, self.now)
        self.assertEqual((s["shipments"], s["containers"]), (3, 6))
        self.assertEqual([a["booking_no"] for a in s["arrivals"]], ["B2", "B1"])      # B3 is more than 14 days away
        subject, text, html = insights.summary_email(self.conn, self.now)
        self.assertIn("6 containers", subject)


class EmptyReturnAndEscalationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        self.now = datetime(2026, 12, 10, 9, 0)
        self.conn.execute("INSERT INTO bookings(booking_no, liner, pod, status, n_containers, closed) VALUES ('B1','MAERSK','Rotterdam','At POD',2,0)")
        for no, typ, ts in (("C1", "GATE_OUT_POD", "2026-12-03 10:00:00"), ("C2", "GATE_OUT_POD", "2026-12-03 11:00:00"), ("C2", "EMPTY_IN", "2026-12-06 11:00:00")):
            self.conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, ts, planned) VALUES (1,?,'x',?,'Rotterdam',?,0)", (no, typ, ts))
        self.conn.commit()

    def test_only_the_box_whose_empty_is_still_out_is_flagged(self):
        b = dict(self.conn.execute("SELECT * FROM bookings").fetchone())
        events = [dict(r) for r in self.conn.execute("SELECT * FROM events")]
        found = [f for f in evaluate(b, events, self.now) if f.rule == "empty_return"]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, "warn")                    # 7 days: past 5, short of 8
        self.assertIn("C1", found[0].detail)
        self.assertNotIn("C2", found[0].detail)
        later = [f for f in evaluate(b, events, self.now + timedelta(days=2)) if f.rule == "empty_return"]
        self.assertEqual(later[0].severity, "crit")

    def test_unacknowledged_critical_alert_escalates_once(self):
        from tracker import alerts
        ins = "INSERT INTO alerts(booking_id, rule, key, severity, title, status, created_at, ack_at) VALUES (1,?,?,?,?,'sent',?,?)"
        self.conn.execute(ins, ("hold", "a", "crit", "old and ignored", "2026-12-08 08:00:00", None))
        self.conn.execute(ins, ("hold", "b", "crit", "old but acknowledged", "2026-12-08 08:00:00", "2026-12-08 09:00:00"))
        self.conn.execute(ins, ("hold", "c", "crit", "too recent", "2026-12-10 07:00:00", None))
        self.conn.commit()
        cfg = {"email": {"mode": "dry-run", "to": ["a@x.com"], "escalate_to": ["boss@x.com"]}}
        self.assertIn("1 critical alert", alerts.escalate(self.conn, cfg, self.now, self.tmp))
        self.assertEqual(alerts.escalate(self.conn, cfg, self.now, self.tmp), "nothing to escalate")
        self.assertEqual(alerts.escalate(self.conn, {"email": {"to": ["a@x.com"]}}, self.now, self.tmp), "no escalation address set")
        sent = os.listdir(os.path.join(self.tmp, "data", "outbox"))
        self.assertEqual(len(sent), 1)
        with open(os.path.join(self.tmp, "data", "outbox", sent[0])) as f:
            self.assertIn("To: boss@x.com", f.read())


class CongestionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        self.now = datetime(2026, 12, 10, 9, 0)
        self.conn.execute("INSERT INTO ports(locode, name, lat, lon) VALUES ('NLRTM','Rotterdam',51.95,4.1)")
        for i in (1, 2, 3):
            self.conn.execute("INSERT INTO bookings(booking_no, liner, pol, pod, pod_locode, status, closed, eta_pod, n_containers) VALUES (?,?,?,?,?,?,0,?,1)",
                              ("B%d" % i, "MAERSK", "Haldia", "Rotterdam", "NLRTM", "At POD" if i < 3 else "Mid Sea", "2026-12-%02d 00:00:00" % (8 + i)))
        # B1 and B2 arrived days ago and are still sitting; B3 is on its way
        for bid, no in ((1, "C1"), (2, "C2")):
            self.conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, locode, ts, planned) VALUES (?,?,'x','ARRIVED_POD','Rotterdam','NLRTM','2026-12-02 08:00:00',0)", (bid, no))
        self.conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, ts, planned) VALUES (3,'C3','x','DEPARTED_POL','Haldia','2026-11-20 08:00:00',0)")
        self.conn.commit()

    def test_port_is_congested_when_cargo_waits_and_shipment_due_there_is_warned(self):
        from tracker import congestion
        c = congestion.congested(self.conn, self.now)
        self.assertEqual([x["port"] for x in c], ["Rotterdam"])
        self.assertEqual(c[0]["waiting_boxes"], 2)
        found = alerts.refresh_alerts(self.conn, self.now, {})
        rows = self.conn.execute("SELECT b.booking_no FROM alerts a JOIN bookings b ON b.id=a.booking_id WHERE a.rule='port_congestion'").fetchall()
        self.assertEqual([r[0] for r in rows], ["B3"])                 # only the shipment still due there

    def test_ships_at_anchor_nearby_count(self):
        from tracker import congestion
        self.conn.execute("DELETE FROM events")
        for n, imo in (("S1", "1"), ("S2", "2")):
            self.conn.execute("INSERT INTO vessels(imo, name, lat, lon, navstat, speed_knots, position_ts) VALUES (?,?,51.9,3.9,1,0.1,'2026-12-10 06:00:00')", (imo, n))
        self.conn.commit()
        c = congestion.compute(self.conn, self.now)["NLRTM"]
        self.assertTrue(c["congested"])
        self.assertEqual(c["anchored_ships"], ["S1", "S2"])


class TextMessageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        self.conn.execute("INSERT INTO bookings(booking_no, liner, pod, status, closed) VALUES ('B1','MAERSK','Rotterdam','Mid Sea',0)")
        ins = "INSERT INTO alerts(booking_id, rule, key, severity, title, status, created_at) VALUES (1,?,?,?,?,'new','2026-12-10 08:00:00')"
        self.conn.execute(ins, ("hold", "a", "crit", "Hold on box"))
        self.conn.execute(ins, ("eta_slip", "b", "warn", "Slipping"))
        self.conn.execute(ins, ("arrival", "c", "crit", "Arrives"))
        self.conn.commit()

    def test_critical_alerts_are_texted_once_and_dry_run_sends_nothing(self):
        from tracker import notify
        cfg = {"sms": {"mode": "dry-run", "channel": "whatsapp", "to": ["+919876543210"]}}
        self.assertIn("saved to", notify.critical_text(self.conn, cfg, self.tmp))
        self.assertEqual(notify.critical_text(self.conn, cfg, self.tmp), "nothing to text")
        files = os.listdir(os.path.join(self.tmp, "data", "outbox"))
        with open(os.path.join(self.tmp, "data", "outbox", files[0])) as f:
            body = f.read()
        self.assertIn("Hold on box", body)
        self.assertNotIn("Slipping", body)                                  # warnings are not texted
        self.assertNotIn("Arrives", body)                                   # nor arrival notices
        self.assertEqual(notify.critical_text(self.conn, {}, self.tmp), "no phone numbers set")

    def test_phone_numbers_need_a_country_code(self):
        from tracker import notify
        self.assertEqual(notify.clean_numbers(["+91 98765-43210", ""]), ["+919876543210"])
        with self.assertRaises(ValueError):
            notify.clean_numbers(["9876543210"])


class PortalRemovalTests(unittest.TestCase):
    def make(self, listed):
        from tracker.providers.timetocargo import TimeToCargoProvider
        p = TimeToCargoProvider.__new__(TimeToCargoProvider)
        p.calls = []
        p.list_portal = lambda: listed
        p._call = lambda path, params, method="GET", body=None: p.calls.append((path, method, body)) or {}
        return p

    def test_removes_only_the_matching_shipment_by_its_portal_id(self):
        p = self.make([{"id": "a1", "number": "280532708"}, {"id": "b2", "number": "CCUG1"}])
        self.assertIn("removed 1", p.remove_from_portal("280532708"))
        self.assertEqual(p.calls, [("/shipments", "DELETE", {"shipmentIds": ["a1"]})])

    def test_refuses_when_the_number_is_not_in_the_portal(self):
        from tracker.providers.base import ProviderError
        p = self.make([{"id": "b2", "number": "CCUG1"}])
        with self.assertRaises(ProviderError):
            p.remove_from_portal("280532708")
        self.assertEqual(p.calls, [])


class BuyerUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        ins = "INSERT INTO bookings(booking_no, liner, pol, pod, status, group_name, closed) VALUES (?,?,?,?,?,?,0)"
        self.conn.execute(ins, ("B1", "MAERSK", "Haldia", "Rotterdam", "Mid Sea", "Acme"))
        self.conn.execute(ins, ("B2", "MAERSK", "Haldia", "Antwerp", "Mid Sea", "Other"))
        self.conn.commit()
        self.cfg = {"email": {"mode": "dry-run"}, "group_emails": {"acme": ["buyer@acme.com"]}}

    def test_first_status_is_only_recorded_then_changes_are_mailed_to_the_subscribed_group_only(self):
        from tracker import notify
        self.assertEqual(notify.buyer_updates(self.conn, self.cfg, self.tmp), [])           # baseline, nothing mailed
        self.conn.execute("UPDATE bookings SET status='At POD'")
        self.conn.commit()
        sent = notify.buyer_updates(self.conn, self.cfg, self.tmp)
        self.assertEqual(len(sent), 1)                                                       # B2's group is not subscribed
        self.assertEqual(notify.buyer_updates(self.conn, self.cfg, self.tmp), [])           # not mailed twice
        name = os.listdir(os.path.join(self.tmp, "data", "outbox"))[0]
        with open(os.path.join(self.tmp, "data", "outbox", name)) as f:
            body = f.read()
        self.assertIn("To: buyer@acme.com", body)
        self.assertIn("B1", body)
        self.assertNotIn("B2", body)


class TransshipmentReportTests(unittest.TestCase):
    def test_lists_cargo_waiting_at_a_hub_with_flags(self):
        from tracker import insights
        tmp = tempfile.mkdtemp()
        conn = connect(os.path.join(tmp, "t.db"))
        now = datetime(2026, 12, 10, 9, 0)
        for i, (no, since) in enumerate((("A", "2026-12-08 08:00:00"), ("B", "2026-12-02 08:00:00"), ("C", "2026-10-01 08:00:00"), ("D", None)), 1):
            conn.execute("INSERT INTO bookings(booking_no, liner, pol, pod, status, n_containers, closed) VALUES (?,?,?,?,?,?,0)", (no, "MAERSK", "Kolkata", "Gdansk", "Transshipment", 2))
            if since:
                conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, ts, planned) VALUES (?,?,'x','ARRIVED_TS','Colombo',?,0)", (i, "C%d" % i, since))
        conn.commit()
        rows = insights.at_transshipment(conn, now)
        self.assertEqual([(r["booking_no"], r["flag"]) for r in rows], [("C", "check"), ("B", "crit"), ("A", "ok"), ("D", "unknown")])
        self.assertEqual(rows[1]["hub"], "Colombo")
        conn.execute("INSERT INTO bookings(booking_no, liner, pol, pod, status, n_containers, closed) VALUES ('E','ESL','Kolkata','Jebel Ali','Transshipment',2,0)")
        conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, ts, planned) VALUES (5,'E1','x','LOADED_TS','Port Klang','2026-11-06 00:00:00',0)")
        conn.commit()
        e = [r for r in insights.at_transshipment(conn, now) if r["booking_no"] == "E"][0]
        self.assertEqual((e["flag"], e["days"], e["moved_on"]), ("onward", None, True))        # loaded on the onward ship, not waiting
        self.assertEqual(insights.summary(conn, now)["transshipment"][0]["booking_no"], "C")
        subject, text, html = insights.summary_email(conn, now)
        self.assertIn("transshipment port right now", html)
        self.assertIn("C at Colombo", text)
        self.assertIn("Check data", html)


class CeoReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = connect(os.path.join(self.tmp, "t.db"))
        self.now = datetime(2026, 12, 5, 9, 0)
        self.conn.execute("INSERT INTO bookings(booking_no, liner, pol, pod, hub, status, n_containers, vessel, voyage, etd_pol, eta_pod, eta_pod_original, closed)"
                          " VALUES ('B1','MAERSK','Kolkata','Gdansk','Colombo','Mid Sea',3,'SHIP','1W','2026-11-01 00:00:00','2026-12-12 00:00:00','2026-12-08 00:00:00',0)")
        self.conn.execute("INSERT INTO bookings(booking_no, closed) VALUES ('OLD',1)")
        for i, ct in enumerate(("45G1", "45G1", "22GP"), 1):
            self.conn.execute("INSERT INTO containers(booking_id, container_no, ctype) VALUES (1,?,?)", ("C%d" % i, ct))
        self.conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, ts, planned) VALUES (1,'C1','x','GATE_IN_POL','Kolkata','2026-10-28 08:00:00',0)")
        self.conn.commit()

    def test_row_has_the_requested_columns(self):
        from tracker import report
        rep = report.build(self.conn, self.now)
        self.assertEqual([c["label"] for c in rep["columns"]][:13], ["Sl No", "Booking Number", "Shipping Line", "POL", "POD", "No. of Containers", "Type of Containers",
                         "Routing", "Vessel / Voyage", "ETA @ POL", "ETD @ POL", "ETA @ POD", "Transit Time"])
        self.assertEqual(len(rep["rows"]), 1)                      # closed shipments are left out
        r = rep["rows"][0]
        self.assertEqual((r["containers"], r["types"], r["routing"], r["vessel"]), (3, "2 x 45G1, 1 x 22GP", "Kolkata > Colombo > Gdansk", "SHIP 1W"))
        self.assertEqual((r["eta_pol"], r["transit"], r["delay"]), ("28 Oct 26", "41 days", "+4 days"))

    def test_pdf_and_xlsx_are_produced_and_attached(self):
        from tracker import report
        rep = report.build(self.conn, self.now)
        self.assertTrue(report.to_pdf(rep).startswith(b"%PDF-1.4"))
        self.assertTrue(report.xlsx_bytes(rep).startswith(b"PK"))
        cfg = {"email": {"mode": "dry-run", "from": "a@b.c", "to": ["x@y.z"]}}
        alerts.send_email(cfg, "s", "t", "<p>h</p>", root=self.tmp, attachments=[report.attachment(self.conn, self.now)])
        self.assertTrue(any(f.endswith(".pdf") for f in os.listdir(os.path.join(self.tmp, "data", "outbox"))))


class TimeToCargoTests(unittest.TestCase):
    FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "ttc_demo.json")

    def provider(self, **cfg):
        from tracker.providers.timetocargo import TimeToCargoProvider
        os.environ["TIMETOCARGO_API_KEY"] = "test-key-123"
        return TimeToCargoProvider(cfg)

    def doc(self):
        import json
        with open(self.FIX) as f:
            return json.load(f)

    def test_parse_recorded_answer(self):
        r = self.provider().parse(self.doc(), datetime(2026, 12, 4))
        self.assertTrue(r.found)
        self.assertEqual((r.pol, r.pol_locode, r.pod, r.pod_locode), ("Qingdao", "CNQDG", "Long Beach", "USLGB"))
        self.assertEqual((r.vessel, r.voyage, r.container_nos), ("DEMO EXPRESS", "001E", ["CSQU3054383"]))
        self.assertEqual([e.type for e in sorted(r.events, key=lambda e: e.ts)], ["LOADED_POL", "DEPARTED_POL", "ARRIVED_POD"])
        self.assertFalse(any(e.planned for e in r.events))
        self.assertEqual(r.ports["USLGB"]["lat"], 33.7432)

    def test_planned_events_and_eta_shift(self):
        d = self.doc()
        d["data"]["containers"][0]["events"][0].update(actual=False)
        d["data"]["summary"]["pod"]["eta_shift_days"] = 3
        r = self.provider().parse(d, datetime(2026, 12, 4))
        self.assertTrue(any(e.planned for e in r.events))
        self.assertEqual((r.eta_pod - r.eta_pod_original).days, 3)

    def test_gate_in_at_loading_port_sets_status(self):
        from tracker.ingest import derive_state
        d = self.doc()
        ev = d["data"]["containers"][0]["events"]
        pol_loc = d["data"]["summary"]["pol"]["location"]
        ev[:] = [dict(ev[0], status_code="LTS", status="Gate In to Outbound Terminal", location=pol_loc, actual=True)]
        r = self.provider().parse(d, datetime(2026, 12, 4))
        self.assertEqual([e.type for e in r.events], ["GATE_IN_POL"])
        self.assertEqual(derive_state([{"type": e.type, "ts": e.ts.isoformat(), "planned": int(e.planned)} for e in r.events]), "At POL")
        ev[0]["location"] = d["data"]["summary"]["pod"]["location"]          # a gate-in somewhere else (inland depot) does not count
        r = self.provider().parse(d, datetime(2026, 12, 4))
        self.assertEqual(derive_state([{"type": e.type, "ts": e.ts.isoformat(), "planned": int(e.planned)} for e in r.events]), "")

    def test_text_fallback_and_destination(self):
        T = self.provider()._type
        self.assertEqual(T("TSD", "a", "p", "q", "Vessel Arrival at T/S Port"), "ARRIVED_TS")
        self.assertEqual(T("LTS", "p", "p", "q", "Gate In to Outbound Terminal"), "GATE_IN_POL")
        self.assertEqual(T("LTS", "x", "p", "q", "Gate In to Outbound Terminal"), "OTHER")
        self.assertEqual(T("LTS", "q", "p", "q", "Gate Out from Inbound Terminal"), "GATE_OUT_POD")
        d = self.doc()
        locs = d["data"]["locations"]
        other = dict(locs[0], id=9999, name="Inland Dest", locode="USXXX", lat=45.0, lng=-100.0)
        locs.append(other)
        d["data"]["summary"]["destination"] = {"location": 9999, "date": None}
        r = self.provider().parse(d, datetime(2026, 12, 4))
        self.assertEqual((r.pod, r.eta_pod), ("Inland Dest", None))

    def test_not_found_and_gate_in_elsewhere(self):
        r = self.provider().parse({"success": True, "status": "INFO_NOT_FOUND", "status_description": "No info", "data": {}}, datetime.now())
        self.assertFalse(r.found)
        self.assertEqual(r.message, "No info")
        from tracker.providers.timetocargo import TimeToCargoProvider as T
        self.assertEqual(T._type("CGI", 0, 0), "GATE_IN_POL")
        self.assertEqual(T._type("CGI", 5, 0), "OTHER")
        self.assertEqual(T._type("TSD", 0, 0), "OTHER")

    def test_tracks_by_bl_then_booking_then_container_and_maps_maersk(self):
        from tracker.providers.base import Reference
        p = self.provider()
        self.assertEqual(p._identifier(Reference(1, "BK1", "BL1", "MAEU", ["C1"])), ("bl", "BL1"))
        self.assertEqual(p._identifier(Reference(1, "BK1", None, "MAEU", ["C1"])), ("bk", "BK1"))
        self.assertEqual(p._identifier(Reference(1, "", None, "MAEU", ["C1"])), ("cn", "C1"))
        self.assertEqual(p._company(Reference(1, "BK1", None, "MAEU")), "MAEI")
        self.assertEqual(p._company(Reference(1, "BK1", None, "PCIU")), "PCIU")
        self.assertEqual(self.provider(scac_map={"XXXX": "YYYY"})._company(Reference(1, "BK1", None, "XXXX")), "YYYY")

    def test_vessel_ids_from_config_give_imo_and_mmsi(self):
        p = self.provider(vessel_ids={"demo express": {"imo": "9999999", "mmsi": "123456789"}})
        r = p.parse(self.doc(), datetime(2026, 12, 4))
        self.assertEqual(r.vessel_imo, "9999999")
        self.assertEqual(r.vessels, [{"imo": "9999999", "name": "DEMO EXPRESS", "mmsi": "123456789"}])

    def test_missing_key_and_key_never_in_errors(self):
        from tracker.providers.base import ProviderError
        from tracker.providers.timetocargo import TimeToCargoProvider
        os.environ.pop("TIMETOCARGO_API_KEY", None)
        with self.assertRaises(ProviderError):
            TimeToCargoProvider({})
        p = self.provider()
        import urllib.error
        import io as _io
        import unittest.mock as mock
        err = urllib.error.HTTPError("u", 401, "no", {}, _io.BytesIO(b'{"error":"bad key"}'))
        with mock.patch("urllib.request.urlopen", side_effect=err), mock.patch("tracker.providers.timetocargo.time.sleep"):
            with self.assertRaises(ProviderError) as cm:
                p._call("/tracking", {"company": "AUTO"})
        self.assertNotIn("test-key-123", str(cm.exception))

    def test_full_sync_through_the_pipeline(self):
        import json
        tmp = tempfile.mkdtemp()
        conn = connect(os.path.join(tmp, "t.db"))
        conn.execute("INSERT INTO bookings(booking_no, liner, scac, closed) VALUES ('BK-1','MAERSK','MAEU',0)")
        conn.commit()
        doc = self.doc()
        prov = self.provider()
        prov._call = lambda path, params: doc                                   # no network
        stats = ingest.sync(conn, prov)
        self.assertEqual((stats["synced"], stats["errors"]), (1, 0))
        b = dict(conn.execute("SELECT * FROM bookings").fetchone())
        self.assertEqual((b["status"], b["pol"], b["pod_locode"], b["vessel"]), ("At POD", "Qingdao", "USLGB", "DEMO EXPRESS"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0], 1)

    def test_switching_vendor_replaces_old_vendor_events_but_keeps_ais(self):
        tmp = tempfile.mkdtemp()
        conn = connect(os.path.join(tmp, "t.db"))
        conn.execute("INSERT INTO bookings(id, booking_no, liner, scac, closed) VALUES (1,'BK-1','MAERSK','MAEU',0)")
        for src, ts in (("terminal49", "2026-11-01T00:00"), ("ais", "2026-11-01T05:00")):
            conn.execute("INSERT INTO events(booking_id, container_no, source, type, location, ts, planned) VALUES (1,'',?,?,?,?,0)",
                         (src, "DEPARTED_POL", "Kolkata", ts))
        conn.commit()
        prov = self.provider()
        doc = self.doc()
        prov._call = lambda path, params: doc
        ingest.sync(conn, prov)
        got = sorted((r["source"], r["type"]) for r in conn.execute("SELECT source, type FROM events"))
        self.assertEqual(got, [("ais", "DEPARTED_POL"), ("timetocargo", "ARRIVED_POD"), ("timetocargo", "DEPARTED_POL"), ("timetocargo", "LOADED_POL")])


if __name__ == "__main__":
    unittest.main()


class DestinationReaderTest(unittest.TestCase):
    def test_crew_styles(self):
        from tracker import db as _db, destinations as d
        import tempfile, os as _os
        c = _db.connect(_os.path.join(tempfile.mkdtemp(), "t.db"))
        cases = {"LKCMBOD=>GHTMAMP2": "GHTEM", "Hamburg Germany": "DEHAM", "JP MUR OFF": "JPMUR", "Khor fakkan anch United Arab Emirates": "AEKLF",
                 "SGSIN>INNSA": "INNSA", "IN CCU": "INCCU", "Thames United Kingdom": "GBLGP", "FOR ORDERS": None}
        for text, code in cases.items():
            self.assertEqual(d.read(c, text)["code"], code, text)
        self.assertEqual(d.read(c, "LKCMBOD=>GHTMAMP2")["name"], "Tema, Ghana")
        c.execute("INSERT INTO dest_aliases(raw, locode) VALUES (?,?)", (d.norm("for orders"), "SGSIN"))
        self.assertEqual(d.read(c, "For  orders")["code"], "SGSIN")      # taught once, read the same way after


class ScheduleTimingTest(unittest.TestCase):
    def test_summary_6h_mail_only_8am(self):
        from datetime import datetime as D
        from tracker.schedule import due, DEFAULTS
        st = {"last_sync": "2026-12-10T07:30:00", "last_summary": "2026-12-10T03:00:00", "last_digest": "2026-12-09T08:05:00"}
        self.assertTrue(due(st, D(2026, 12, 10, 8, 5), DEFAULTS)["digest"])
        self.assertFalse(due(st, D(2026, 12, 10, 14, 0), DEFAULTS)["digest"])       # missed 8:00 -> no afternoon mail
        self.assertFalse(due(st, D(2026, 12, 10, 7, 59), DEFAULTS)["digest"])
        self.assertTrue(due(st, D(2026, 12, 10, 9, 1), dict(DEFAULTS, digest_hour=9))["digest"])
        self.assertTrue(due(st, D(2026, 12, 10, 9, 0), DEFAULTS)["summary"])         # 6 h after 03:00
        self.assertFalse(due(dict(st, last_summary="2026-12-10T10:00:00"), D(2026, 12, 10, 15, 0), DEFAULTS)["summary"])


class ShipLookupByNameTest(unittest.TestCase):
    def test_data_docked_name_match(self):
        from tracker import vesselids

        class FakeDD:
            def by_name(self, name):
                return [{"name": "MAERSK IYO", "imo": "9945813", "mmsi": "563195300", "type": "Cargo", "typespecific": "Container Ship"},
                        {"name": "MAERSK IYO II", "imo": "9945813", "mmsi": "563195301", "type": "Cargo", "typespecific": "Container Ship"},
                        {"name": "MAERSK IYO", "imo": "1234567", "mmsi": "123", "type": "Tug", "typespecific": "Tug"}]
        c = vesselids._dd_candidates(FakeDD(), "Maersk Iyo")
        self.assertEqual([(x["imo"], x["mmsi"]) for x in c], [("9945813", "563195300")])


class AddByNumberTest(unittest.TestCase):
    def _db(self):
        from tracker import db as _db
        import tempfile, os as _os
        return _db.connect(_os.path.join(tempfile.mkdtemp(), "t.db"))

    def test_booking_number_only(self):
        from tracker import actions
        c = self._db()
        bid = actions.add_booking(c, {"_scac": {}}, {"booking_no": "CCUG99999999"})
        row = c.execute("SELECT liner, scac FROM bookings WHERE id=?", (bid,)).fetchone()
        self.assertEqual((row[0], row[1]), (None, None))
        with self.assertRaises(actions.ActionError):
            actions.add_booking(c, {"_scac": {}}, {"booking_no": "X1", "liner": "NOSUCHLINE"})

    def test_bulk_vessels(self):
        from tracker import actions
        from unittest import mock
        c = self._db()
        reg = {"9353747": [{"name": "WIEBKE_SCHEPERS", "imo": "9353747", "mmsi": "305510000"}],
               "563195300": [{"name": "MAERSK IYO", "imo": "9945813", "mmsi": "563195300"}]}
        with mock.patch("tracker.vesselids.save", lambda conn, cfg, name, imo, mmsi, verify=True, **k: {"imo": imo, "mmsi": mmsi}):
            r = actions.add_vessel_bulk(c, {}, "9353747\n563195300\nIMO 9353747 MMSI 111111111\n12345\n9353748", lambda q: reg.get(q, []), pause=0)
        st = [(x["status"], x.get("name")) for x in r["results"]]
        self.assertEqual(st[0], ("added", "WIEBKE SCHEPERS"))
        self.assertEqual(st[1], ("added", "MAERSK IYO"))
        self.assertEqual(r["results"][1]["imo"], "9945813")
        self.assertEqual(st[2][0], "error")             # numbers that do not belong together
        self.assertEqual(st[3][0], "error")             # no 7- or 9-digit number
        self.assertEqual(st[4][0], "error")             # bad IMO check digit
        self.assertEqual(r["added"], 2)
