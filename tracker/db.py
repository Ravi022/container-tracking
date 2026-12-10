"""SQLite storage. One file, no server to run."""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_no TEXT NOT NULL UNIQUE,
  bl_no TEXT,
  liner TEXT,
  scac TEXT,
  pol TEXT,
  pod TEXT,
  country TEXT,
  flow TEXT DEFAULT 'Export',
  n_containers INTEGER DEFAULT 1,
  buyer TEXT,
  plant_gate_in TEXT,
  plant_dispatch TEXT,
  etd_pol TEXT,
  etd_pol_original TEXT,
  eta_pod TEXT,
  eta_pod_original TEXT,
  transit_days INTEGER,
  status TEXT,
  status_source TEXT,
  hub TEXT,
  vessel TEXT,
  remark1 TEXT,
  remark2 TEXT,
  latest_delivery TEXT,
  penalty_per_day REAL,
  free_days INTEGER,
  provider_ref TEXT,
  last_sync TEXT,
  last_event_ts TEXT,
  closed INTEGER DEFAULT 0,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS containers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  container_no TEXT NOT NULL,
  size TEXT,
  UNIQUE(booking_id, container_no)
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  container_no TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL,
  type TEXT NOT NULL,
  location TEXT NOT NULL DEFAULT '',
  ts TEXT NOT NULL,
  planned INTEGER NOT NULL DEFAULT 0,
  detail TEXT,
  UNIQUE(booking_id, container_no, type, location, ts, planned)
);
CREATE TABLE IF NOT EXISTS eta_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  seen_at TEXT NOT NULL,
  eta_pod TEXT,
  etd_pol TEXT
);
CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  rule TEXT NOT NULL,
  key TEXT NOT NULL,
  severity TEXT NOT NULL,
  title TEXT NOT NULL,
  detail TEXT,
  action TEXT,
  exposure REAL,
  status TEXT NOT NULL DEFAULT 'new',
  created_at TEXT NOT NULL,
  sent_at TEXT,
  resolved_at TEXT,
  UNIQUE(booking_id, rule, key)
);
CREATE TABLE IF NOT EXISTS shares(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token TEXT UNIQUE NOT NULL,
  kind TEXT NOT NULL,            -- 'booking' or 'group'
  booking_id INTEGER,
  group_by TEXT,                 -- 'buyer', 'group_name' or 'pod'
  group_value TEXT,
  label TEXT,
  show_map INTEGER DEFAULT 1,
  created_at TEXT,
  expires_at TEXT,
  revoked_at TEXT,
  views INTEGER DEFAULT 0,
  last_viewed_at TEXT
);
CREATE TABLE IF NOT EXISTS ports(
  locode TEXT PRIMARY KEY,
  name TEXT,
  country TEXT,
  lat REAL,
  lon REAL,
  tz TEXT
);
CREATE TABLE IF NOT EXISTS vessels(
  imo TEXT PRIMARY KEY,
  name TEXT,
  mmsi TEXT,
  lat REAL,
  lon REAL,
  speed_knots REAL,
  heading REAL,
  position_ts TEXT,
  seen_at TEXT
);
CREATE TABLE IF NOT EXISTS vessel_positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  imo TEXT NOT NULL,
  ts TEXT NOT NULL,            -- local time of the position, like every other time we store
  ts_utc TEXT,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  speed_knots REAL,
  course REAL,
  heading REAL,
  navstat INTEGER,
  src TEXT,                    -- TER = terrestrial AIS, SAT = satellite AIS
  zone TEXT,
  eca INTEGER,
  draught REAL,
  destination TEXT,
  dest_locode TEXT,
  eta_ais TEXT,
  eta_predicted TEXT,
  distance_remaining REAL,
  fetched_at TEXT,
  UNIQUE(imo, ts, src)
);
CREATE INDEX IF NOT EXISTS ix_vpos ON vessel_positions(imo, ts);
CREATE TABLE IF NOT EXISTS routes(
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  container_no TEXT NOT NULL,
  geojson TEXT,
  fetched_at TEXT,
  PRIMARY KEY(booking_id, container_no)
);
CREATE TABLE IF NOT EXISTS shipping_lines(
  scac TEXT PRIMARY KEY,
  name TEXT,
  tracking_url TEXT,
  provided_data TEXT,
  fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS tracking_requests(
  booking_id INTEGER PRIMARY KEY REFERENCES bookings(id),
  vendor_id TEXT,
  status TEXT,
  failed_reason TEXT,
  is_retrying INTEGER,
  retry_count INTEGER,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  created_at TEXT NOT NULL,
  author TEXT,
  text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS webhook_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  received_at TEXT NOT NULL,
  event TEXT,
  valid INTEGER NOT NULL,
  note TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_booking ON events(booking_id, ts);
CREATE TABLE IF NOT EXISTS dest_aliases(
  raw TEXT PRIMARY KEY,           -- a destination text exactly as crews typed it (upper case, single spaces)
  locode TEXT NOT NULL,           -- the port it means, taught once on the Vessels page
  added_at TEXT
);
"""

# Columns added after the first release. connect() adds any that an older database file lacks.
MIGRATIONS = {
    "alerts": [("ack_at", "TEXT"), ("ack_by", "TEXT"), ("ack_note", "TEXT"), ("escalated_at", "TEXT"), ("texted_at", "TEXT")],
    "bookings": [("notified_status", "TEXT"), ("pol_locode", "TEXT"), ("pod_locode", "TEXT"), ("vessel_imo", "TEXT"), ("voyage", "TEXT"),
                 ("shipment_info", "TEXT"), ("line_checked_at", "TEXT"), ("tracking_stopped", "TEXT"),
                 ("routing_enabled", "INTEGER"), ("group_name", "TEXT")],
    "containers": [("ctype", "TEXT"), ("status", "TEXT"), ("available", "INTEGER"), ("pickup_lfd", "TEXT"),
                   ("holds", "TEXT"), ("fees", "TEXT"), ("seal", "TEXT"), ("weight_kg", "REAL"),
                   ("pod_arrived_at", "TEXT"), ("pod_discharged_at", "TEXT"), ("full_out_at", "TEXT"),
                   ("terminal_location", "TEXT"), ("info", "TEXT")],
    "ports": [("terminals", "TEXT")],
    "vessel_positions": [("provider", "TEXT")],
    "vessels": [("callsign", "TEXT"), ("ship_type", "INTEGER"), ("length_m", "REAL"), ("beam_m", "REAL"),
                ("draught", "REAL"), ("navstat", "INTEGER"), ("course", "REAL"), ("pos_src", "TEXT"), ("zone", "TEXT"),
                ("eca", "INTEGER"), ("destination", "TEXT"), ("dest_locode", "TEXT"), ("eta_ais", "TEXT"),
                ("eta_predicted", "TEXT"), ("distance_remaining", "REAL"),
                ("flag", "TEXT"), ("vessel_type", "TEXT"), ("built", "INTEGER"), ("builder", "TEXT"), ("owner", "TEXT"),
                ("manager", "TEXT"), ("class_society", "TEXT"), ("max_draught", "REAL"), ("gt", "INTEGER"),
                ("nt", "INTEGER"), ("dwt", "INTEGER"), ("teu", "INTEGER"),
                ("last_port", "TEXT"), ("last_port_locode", "TEXT"), ("last_port_country", "TEXT"),
                ("last_departed", "TEXT"), ("master_at", "TEXT"), ("checked_at", "TEXT"), ("pos_provider", "TEXT"), ("dest_name", "TEXT")],
    "events": [("raw_name", "TEXT"), ("data_source", "TEXT"), ("tz", "TEXT"), ("ts_utc", "TEXT"), ("vessel", "TEXT"), ("voyage", "TEXT"), ("locode", "TEXT"), ("lat", "REAL"), ("lon", "REAL")],
}


def connect(path: str) -> sqlite3.Connection:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        for name, kind in cols:
            if name not in have:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, kind))
    conn.commit()
    return conn


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat(timespec="minutes") if dt else None


def parse(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


PORT_ALIASES = {"HALDIA PORT": "Haldia", "CAT LAI PORT HOCHIMINH": "Ho Chi Minh (Cat Lai)", "UMM QASR PORT": "Umm Qasr"}


# Places the lines name in their own way, mapped to one UN/LOCODE, so events without coordinates can still be put on the map.
EVENT_PORT_CODES = {"HALDIA PORT": "INHAL", "HALDIA": "INHAL", "COLOMBO": "LKCMB", "KOLKATA PORT TRUST; MHC": "INCCU",
                    "CAT LAI PORT HOCHIMINH": "VNCLI", "CAT LAI TML": "VNCLI", "PORT KLANG NORTH PORT": "MYPKG",
                    "PORT KLANG NORTH PORT - CT1": "MYPKG", "PHUOC AN PORT": "VNPAP", "CAI MEP": "VNCMP", "SOUTHAMPTON": "GBSOU",
                    "TEMA": "GHTEM"}
LOCODE_SAME = {"INHDA": "INHAL", "GHTMA": "GHTEM"}       # two codes in use for one port
# Port coordinates for ports the vendor sends without them (public port positions, to about 1 km)
PORT_XY = {"VNCLI": (10.7590, 106.7880), "VNCMP": (10.5340, 107.0270), "VNPAP": (10.6290, 107.0200), "GHTEM": (5.6330, 0.0170),
           "IDDUM": (1.6850, 101.4500), "KRYOS": (34.7400, 127.7400), "JPMUR": (42.3450, 140.9650)}


def fill_event_coords(conn) -> int:
    """Give map coordinates to events that came without them, from the port's code or a known name. Returns rows fixed."""
    xy = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT locode, lat, lon FROM ports WHERE lat IS NOT NULL AND lon IS NOT NULL")}
    xy.update({k: v for k, v in PORT_XY.items() if k not in xy})
    n = 0
    for r in conn.execute("SELECT DISTINCT location, locode FROM events WHERE lat IS NULL OR lon IS NULL").fetchall():
        loc, code = r[0], r[1]
        key = " ".join(str(loc or "").split()).upper()
        c = LOCODE_SAME.get((code or "").upper(), (code or "").upper()) or EVENT_PORT_CODES.get(key)
        if not c or c not in xy:
            continue
        cur = conn.execute("UPDATE events SET lat=?, lon=?, locode=COALESCE(NULLIF(locode,''),?) WHERE (lat IS NULL OR lon IS NULL)"
                           " AND location IS ? AND locode IS ?", (xy[c][0], xy[c][1], c, loc, code))
        n += cur.rowcount
    return n


def tidy_port(name):
    """One spelling per port: lines send 'HALDIA PORT' or 'SOUTHAMPTON' where others send 'Haldia' or 'Southampton'."""
    if not name:
        return name
    n = " ".join(str(name).split())
    if n.upper() in PORT_ALIASES:
        return PORT_ALIASES[n.upper()]
    return n.title() if n.isupper() else n
