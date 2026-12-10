"""Read the destination a ship's crew typed into AIS, whatever the style, as one port code and a readable name.

Crews write it by hand: 'Hamburg Germany', 'JPTHS', 'JP MUR OFF', 'Colombo anch Sri Lanka', 'LKCMBOD=>GHTMAMP2'
(from Colombo to Tema, terminal MPS 2). Steps, applied to every position that arrives:
  1. a voyage written as 'A => B' / 'A > B' / 'A TO B': only B, the final port, counts
  2. a code the user taught us for exactly this text (table dest_aliases), if any
  3. a 5-letter UN port code at the start ('GHTMAMP2' -> GHTMA, terminal letters after it ignored) or as a word,
     or written apart ('JP MUR')
  4. otherwise a port name in the text ('Khor fakkan anch United Arab Emirates' -> AEKLF)
  5. unofficial codes some lines use are mapped to the official one (GHTMA -> GHTEM)
Nothing recognised: the crew's text is shown as it is, and the ship is listed under 'Destinations not recognised'.
"""
import re
from typing import Dict, Optional

# Port names as crews write them -> UN/LOCODE. Longest match wins, so 'port klang' beats 'klang'.
NAMES = {
    "kolkata": "INCCU", "calcutta": "INCCU", "haldia": "INHAL", "mundra": "INMUN", "nhava sheva": "INNSA", "jnpt": "INNSA",
    "chennai": "INMAA", "visakhapatnam": "INVTZ", "vizag": "INVTZ", "cochin": "INCOK", "kochi": "INCOK", "tuticorin": "INTUT",
    "krishnapatnam": "INKRI", "pipavav": "INPAV", "hazira": "INHZA", "kandla": "INIXY", "paradip": "INPRT",
    "colombo": "LKCMB", "singapore": "SGSIN", "port klang": "MYPKG", "klang": "MYPKG", "tanjung pelepas": "MYTPP",
    "penang": "MYPEN", "laem chabang": "THLCH", "bangkok": "THBKK", "ho chi minh": "VNSGN", "cat lai": "VNCLI", "cai mep": "VNCMP",
    "vung tau": "VNVUT", "haiphong": "VNHPH", "hai phong": "VNHPH", "da nang": "VNDAD", "danang": "VNDAD", "phnom penh": "KHPNH",
    "jakarta": "IDJKT", "tanjung priok": "IDTPP", "surabaya": "IDSUB", "dumai": "IDDUM", "manila": "PHMNL", "busan": "KRPUS",
    "yeosu": "KRYOS", "gwangyang": "KRKAN", "shanghai": "CNSHA", "ningbo": "CNNGB", "qingdao": "CNTAO", "shekou": "CNSHK",
    "yantian": "CNYTN", "xiamen": "CNXMN", "hong kong": "HKHKG", "kaohsiung": "TWKHH", "tokyo": "JPTYO", "yokohama": "JPYOK",
    "kobe": "JPUKB", "osaka": "JPOSA", "nagoya": "JPNGO", "toyohashi": "JPTHS", "muroran": "JPMUR",
    "qinzhou": "CNQZH", "jebel ali": "AEJEA", "khor fakkan": "AEKLF", "khorfakkan": "AEKLF", "abu dhabi": "AEAUH", "khalifa": "AEKHL", "sohar": "OMSOH",
    "salalah": "OMSLL", "jeddah": "SAJED", "dammam": "SADMM", "umm qasr": "IQUQR", "hamad": "QAHMD", "karachi": "PKKHI",
    "suez canal": "EGSCN", "suez": "EGSUZ", "port said": "EGPSD", "sokhna": "EGSOK", "ain sokhna": "EGSOK", "alexandria": "EGALY",
    "algeciras": "ESALG", "valencia": "ESVLC", "barcelona": "ESBCN", "tanger med": "MAPTM", "tangier": "MAPTM", "casablanca": "MACAS",
    "piraeus": "GRPIR", "genoa": "ITGOA", "la spezia": "ITSPE", "gioia tauro": "ITGIT", "marsaxlokk": "MTMAR", "malta": "MTMAR",
    "rotterdam": "NLRTM", "antwerp": "BEANR", "hamburg": "DEHAM", "bremerhaven": "DEBRV", "le havre": "FRLEH", "gdansk": "PLGDN",
    "gdynia": "PLGDY", "felixstowe": "GBFXT", "southampton": "GBSOU", "london gateway": "GBLGP", "thames": "GBLGP",
    "tema": "GHTEM", "lome": "TGLFW", "abidjan": "CIABJ", "cotonou": "BJCOO", "lagos": "NGLOS", "apapa": "NGAPP", "dakar": "SNDKR",
    "mombasa": "KEMBA", "dar es salaam": "TZDAR", "durban": "ZADUR", "montreal": "CAMTR", "halifax": "CAHAL", "new york": "USNYC",
    "savannah": "USSAV", "houston": "USHOU", "norfolk": "USORF", "los angeles": "USLAX", "long beach": "USLGB",
}
COUNTRIES = {"IN": "India", "LK": "Sri Lanka", "SG": "Singapore", "MY": "Malaysia", "TH": "Thailand", "VN": "Vietnam", "KH": "Cambodia",
             "ID": "Indonesia", "PH": "Philippines", "KR": "South Korea", "CN": "China", "HK": "Hong Kong", "TW": "Taiwan", "JP": "Japan",
             "AE": "UAE", "OM": "Oman", "SA": "Saudi Arabia", "IQ": "Iraq", "QA": "Qatar", "PK": "Pakistan", "EG": "Egypt", "ES": "Spain",
             "MA": "Morocco", "GR": "Greece", "IT": "Italy", "MT": "Malta", "NL": "Netherlands", "BE": "Belgium", "DE": "Germany",
             "FR": "France", "PL": "Poland", "GB": "United Kingdom", "GH": "Ghana", "TG": "Togo", "CI": "Ivory Coast", "BJ": "Benin",
             "NG": "Nigeria", "SN": "Senegal", "KE": "Kenya", "TZ": "Tanzania", "ZA": "South Africa", "CA": "Canada", "US": "USA"}
SAME = {"GHTMA": "GHTEM", "INHDA": "INHAL", "ESALR": "ESALG", "EGSUZ": "EGSCN"}     # unofficial / duplicate codes in use
NOISE = r"\b(ANCH(ORAGE)?|OFF|OPL|PILOT|ROADS?|OUTER|INNER|FOR ORDERS?|PORT|TERMINAL|BERTH|EAST|WEST|NORTH|SOUTH)\b"
_by_code = {}
for _n, _c in NAMES.items():
    _by_code.setdefault(_c, _n)


def _alias(conn, text: str) -> Optional[str]:
    if conn is None:
        return None
    try:
        r = conn.execute("SELECT locode FROM dest_aliases WHERE raw=?", (norm(text),)).fetchone()
    except Exception:
        return None
    return r[0] if r else None


def norm(text: str) -> str:
    return " ".join(str(text or "").upper().split())


def _known_code(conn, code: str) -> bool:
    if code in _by_code or code in SAME:
        return True
    if conn is not None:
        try:
            return conn.execute("SELECT 1 FROM ports WHERE locode=?", (code,)).fetchone() is not None
        except Exception:
            return False
    return False


def name_of(conn, code: Optional[str]) -> Optional[str]:
    """'GHTEM' -> 'Tema, Ghana'."""
    if not code:
        return None
    n = _by_code.get(code)
    if not n and conn is not None:
        try:
            r = conn.execute("SELECT name FROM ports WHERE locode=? AND name IS NOT NULL", (code,)).fetchone()
            n = r[0] if r else None
        except Exception:
            n = None
    if not n:
        return None
    n = " ".join(w.capitalize() if not w.isupper() or len(w) > 3 else w for w in n.split()) if n.islower() or n.isupper() else n
    c = COUNTRIES.get(code[:2])
    return "%s, %s" % (n, c) if c and c.lower() not in n.lower() else n


def read(conn, text: Optional[str], hint: Optional[str] = None) -> Dict:
    """{'code': 'GHTEM' or None, 'name': 'Tema, Ghana' or None, 'known': bool}."""
    raw = norm(text)
    code = None
    if raw:
        code = _alias(conn, raw)
    h = norm(hint).replace(" ", "")
    if not code and len(h) == 5 and h.isalpha():
        code = h
    if not code and raw:
        part = re.split(r"=>|->|>|\bTO\b", raw)[-1].strip() or raw        # only the final port of 'A => B'
        compact = re.sub(r"[^A-Z]", "", part)
        cands = []
        if len(compact) >= 5:
            cands.append(compact[:5])                                    # GHTMAMP2 -> GHTMA
        cands += [w for w in re.findall(r"\b[A-Z]{5}\b", part)]
        m = re.match(r"^\s*([A-Z]{2})[\s\-]+([A-Z]{3})\b", part)          # 'JP MUR'
        if m:
            cands.insert(0, m.group(1) + m.group(2))
        for c in cands:
            c = SAME.get(c, c)
            if _known_code(conn, c):
                code = c
                break
        if not code and re.fullmatch(r"[A-Z]{5}", part.replace(" ", "")) and part.replace(" ", "")[:2] in COUNTRIES:
            code = part.replace(" ", "")                                 # a bare code we have no name for yet
        if not code:                                                     # a port name in the text
            low = " " + re.sub(NOISE, " ", part).lower() + " "
            low = re.sub(r"[^a-z ]", " ", low)
            low = " " + " ".join(low.split()) + " "
            best = None
            for n, c in NAMES.items():
                if " " + n + " " in low and (best is None or len(n) > len(best[0])):
                    best = (n, c)
            code = best[1] if best else None
    code = SAME.get(code, code) if code else None
    name = name_of(conn, code)
    return {"code": code, "name": name, "known": bool(code and name)}


def apply_all(conn) -> int:
    """Re-read every ship's destination (after the rules or the aliases change)."""
    n = 0
    for v in conn.execute("SELECT imo, destination, dest_locode FROM vessels WHERE destination IS NOT NULL").fetchall():
        r = read(conn, v["destination"])
        conn.execute("UPDATE vessels SET dest_locode=COALESCE(?,dest_locode), dest_name=? WHERE imo=?", (r["code"], r["name"], v["imo"]))
        n += 1
    conn.commit()
    return n
