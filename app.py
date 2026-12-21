import io
import json
import math
import os
import re
import sqlite3
import ssl
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import shapely
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel
from shapely.geometry import Point, box, mapping, shape
from shapely.ops import transform, unary_union
from shapely.strtree import STRtree

from report_engine import (
    EARTH_R,
    GURGAON_METRO_CORRIDORS,
    GURGAON_METRO_STATIONS,
    _build_feasibility_docx,
    _ll_to_merc,
    _merc_to_ll,
    _render_report_map_plates,
    evaluate_metro_and_tod,
    haversine_km,
    ist_timestamp,
)

from up_bhunaksha import (
    get_up_calibration,
    set_up_calibration,
    fetch_up_wms_tile,
    get_up_districts,
    get_up_plot_at_latlon,
    get_up_plot_by_number,
    get_up_tehsils,
    get_up_village_extent,
    get_up_villages,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
OVERLAYS_DIR = os.path.join(DATA_DIR, "overlays")
OWNERSHIP_DOCS_DIR = os.path.join(DATA_DIR, "ownership_docs")
STATIC_DIR = os.path.join(BASE_DIR, "static")
COLLECTOR_DIR = os.path.join(DATA_DIR, "collector_rates")
DB_PATH = os.path.join(DATA_DIR, "gurgaon_feasibility.db")
OVERLAY_CFG_PATH = os.path.join(OVERLAYS_DIR, "overlay_config.json")

os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(OVERLAYS_DIR, exist_ok=True)
os.makedirs(OWNERSHIP_DOCS_DIR, exist_ok=True)


def _load_dotenv_safe():
    """Loads .env from gurgaon_feasibility/ if present (uses python-dotenv when available)."""
    env_path = os.path.join(BASE_DIR, ".env")
    if not os.path.isfile(env_path):
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass
    try:
        with open(env_path, "r", encoding="utf-8") as ef:
            for line in ef:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass


_load_dotenv_safe()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"

app = FastAPI(title="Gurgaon Land & Project Feasibility Platform", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
import base64, os, secrets
from fastapi import Request
from fastapi.responses import Response

@app.middleware("http")
async def basic_auth_middleware(request: Request, call_next):
    # Allow Render's internal health checks (HEAD /)
    if request.method == "HEAD":
        return await call_next(request)

    users_env = os.getenv("PORTAL_USERS", "").strip()
    if not users_env:
        return await call_next(request)  # No auth if env var is unset (e.g., local PC)

    valid_users = {}
    for pair in users_env.split(","):
        if ":" in pair:
            u, p = pair.strip().split(":", 1)
            valid_users[u.strip()] = p.strip()

    auth = request.headers.get("Authorization", "")
    if auth.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth.split(" ", 1)[1]).decode("utf-8")
            username, password = decoded.split(":", 1)
            expected = valid_users.get(username)
            if expected is not None and secrets.compare_digest(password, expected):
                return await call_next(request)
        except Exception:
            pass

    return Response(
        content="Unauthorized — Company Login Required",
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="Land Intelligence Portal"'},
    )
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

SQFT_PER_ACRE = 43560.0
SQYD_PER_ACRE = 4840.0
SQM_PER_ACRE = 4046.8564224
SQFT_PER_SQM = 10.7639104
# Haryana standard land units: 1 Acre = 8 Kanal = 160 Marla = 1,440 Sarsai = 4,840 Sq.yd = 43,560 Sq.ft
SQYD_PER_MARLA = 30.25
SQFT_PER_MARLA = 272.25
SQM_PER_MARLA = 25.29285264

# Legacy SSL context for Haryana/India government ArcGIS/WMS servers (GMDA/HARSAC/Jamabandi)
GOVT_SSL_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
GOVT_SSL_CTX.check_hostname = False
GOVT_SSL_CTX.verify_mode = ssl.CERT_NONE
GOVT_SSL_CTX.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)

# In-memory spatial index caches for vector overlays (reloaded on upload)
_MP_VECTOR_CACHE: Dict[str, Any] = {"loaded": False, "path": None, "tree": None, "geoms": [], "props": []}
_KH_GEOJSON_CACHE: Dict[str, Any] = {"loaded": False, "path": None, "tree": None, "geoms": [], "props": []}


def convert_kanal_marla_to_units(kanal: float = 0.0, marla: float = 0.0, sarsai: float = 0.0) -> dict:
    k = max(0.0, float(kanal or 0.0))
    m = max(0.0, float(marla or 0.0))
    s = max(0.0, float(sarsai or 0.0))
    total_marla = (k * 20.0) + m + (s / 9.0)
    return {
        "total_marla": round(total_marla, 4),
        "acres": round(total_marla / 160.0, 4),
        "sqyd": round(total_marla * SQYD_PER_MARLA, 2),
        "sqft": round(total_marla * SQFT_PER_MARLA, 1),
        "sqm": round(total_marla * SQM_PER_MARLA, 2),
    }


def make_ownership_key(uq: str = "", village: str = "", murabba: str = "", khasra_no: str = "") -> str:
    uq_c = (uq or "").strip()
    if uq_c:
        return uq_c
    parts = [
        (village or "UNKNOWN").strip().upper().replace(" ", "_"),
        (murabba or "0").strip().upper(),
        (khasra_no or "0").strip().upper(),
    ]
    return "__".join(parts)


def init_ownership_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS khasra_ownership (
        uq TEXT PRIMARY KEY,
        district TEXT,
        tehsil TEXT,
        village TEXT,
        murabba TEXT,
        khasra_no TEXT,
        khasra_label TEXT,
        jamabandi_year TEXT,
        khewat_no TEXT,
        khatauni_no TEXT,
        owners_json TEXT,
        cultivator_kashtkar TEXT,
        area_kanal REAL DEFAULT 0,
        area_marla REAL DEFAULT 0,
        area_sarsai REAL DEFAULT 0,
        area_raw_text TEXT,
        area_acres_doc REAL DEFAULT 0,
        area_sqyd_doc REAL DEFAULT 0,
        area_sqm_doc REAL DEFAULT 0,
        area_sqft_doc REAL DEFAULT 0,
        polygon_area_acres REAL DEFAULT 0,
        area_mismatch_pct REAL,
        land_type TEXT,
        mutation_status TEXT,
        encumbrance_flag INTEGER DEFAULT 0,
        encumbrance_flags_json TEXT,
        remarks_kaifiyat TEXT,
        source_type TEXT,
        source_file TEXT,
        source_original_name TEXT,
        ai_confidence TEXT,
        verification_notes TEXT,
        lat REAL,
        lon REAL,
        updated_at TEXT
    )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_own_village ON khasra_ownership(village)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_own_label ON khasra_ownership(khasra_label)")
    conn.commit()
    conn.close()


init_ownership_db()


def _row_to_ownership_dict(row: tuple, col_names: list) -> dict:
    d = dict(zip(col_names, row))
    try:
        d["owners"] = json.loads(d.pop("owners_json") or "[]")
    except Exception:
        d["owners"] = []
    try:
        d["encumbrance_flags"] = json.loads(d.pop("encumbrance_flags_json") or "[]")
    except Exception:
        d["encumbrance_flags"] = []
    d["encumbrance_flag"] = bool(d.get("encumbrance_flag"))
    d["source_doc_url"] = (
        f"/ownership-docs/{urllib.parse.quote(d['source_file'])}" if d.get("source_file") else None
    )
    return d


def _get_ownership_by_uqs(uqs: List[str]) -> Dict[str, dict]:
    cleaned = [u.strip() for u in (uqs or []) if u and u.strip()]
    if not cleaned or not os.path.isfile(DB_PATH):
        return {}
    init_ownership_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    placeholders = ",".join(["?"] * len(cleaned))
    cur.execute(f"SELECT * FROM khasra_ownership WHERE uq IN ({placeholders})", cleaned)
    cols = [desc[0] for desc in cur.description]
    rows = cur.fetchall()
    conn.close()
    out = {}
    for r in rows:
        item = _row_to_ownership_dict(r, cols)
        out[item["uq"]] = item
    return out


def _safe_float(val, default: float = 0.0) -> float:
    if val in (None, ""):
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        m = re.search(r"[-+]?\d+(?:\.\d+)?", str(val).replace(",", ""))
        return float(m.group()) if m else default


def _upsert_ownership_record(rec: dict) -> dict:
    init_ownership_db()
    k_val = _safe_float(rec.get("area_kanal"))
    m_val = _safe_float(rec.get("area_marla"))
    s_val = _safe_float(rec.get("area_sarsai"))
    units = convert_kanal_marla_to_units(k_val, m_val, s_val)
    poly_ac = _safe_float(rec.get("polygon_area_acres"))
    doc_ac = units["acres"]

    mismatch_pct = None
    if doc_ac > 0 and poly_ac > 0:
        mismatch_pct = round(((poly_ac - doc_ac) / doc_ac) * 100.0, 1)

    owners_clean = []
    for o in (rec.get("owners") or []):
        if isinstance(o, dict):
            nm = str(o.get("name") or "").strip()
            if nm:
                owners_clean.append({
                    "name": nm,
                    "name_hindi": str(o.get("name_hindi") or "").strip(),
                    "father_or_husband": str(o.get("father_or_husband") or "").strip(),
                    "share_hissa": str(o.get("share_hissa") or "").strip(),
                })

    enc_flags = [str(x).strip() for x in (rec.get("encumbrance_flags") or []) if str(x).strip()]
    enc_flag_int = 1 if (rec.get("encumbrance_flag") or enc_flags) else 0
    now_ist = ist_timestamp()

    uq_key = make_ownership_key(
        rec.get("uq", ""), rec.get("village", ""), rec.get("murabba", ""), rec.get("khasra_no", "")
    )
    murr = (rec.get("murabba") or "").strip()
    khas = (rec.get("khasra_no") or "").strip()
    lbl = (rec.get("khasra_label") or "").strip()
    if not lbl:
        if murr and murr != "0" and khas:
            lbl = f"{murr}//{khas}"
        else:
            lbl = khas or murr

    fallback_area_txt = ""
    if k_val or m_val or s_val:
        fallback_area_txt = f"{int(k_val) if k_val.is_integer() else k_val}K-{m_val:g}M"
        if s_val:
            fallback_area_txt += f"-{s_val:g}S"

    values = (
        uq_key,
        (rec.get("district") or "Gurugram").strip(),
        (rec.get("tehsil") or "").strip(),
        (rec.get("village") or "").strip(),
        murr,
        khas,
        lbl,
        (rec.get("jamabandi_year") or "").strip(),
        (rec.get("khewat_no") or "").strip(),
        (rec.get("khatauni_no") or "").strip(),
        json.dumps(owners_clean, ensure_ascii=False),
        (rec.get("cultivator_kashtkar") or "").strip(),
        k_val,
        m_val,
        s_val,
        (rec.get("area_raw_text") or fallback_area_txt).strip(),
        doc_ac,
        units["sqyd"],
        units["sqm"],
        units["sqft"],
        poly_ac,
        mismatch_pct,
        (rec.get("land_type") or "").strip(),
        (rec.get("mutation_status") or "").strip(),
        enc_flag_int,
        json.dumps(enc_flags, ensure_ascii=False),
        (rec.get("remarks_kaifiyat") or "").strip(),
        (rec.get("source_type") or "Jamabandi Nakal (Reference Only)").strip(),
        (rec.get("source_file") or "").strip(),
        (rec.get("source_original_name") or "").strip(),
        (rec.get("ai_confidence") or "Manual").strip(),
        (rec.get("verification_notes") or "").strip(),
        _safe_float(rec.get("lat"), None) if rec.get("lat") not in (None, "") else None,
        _safe_float(rec.get("lon"), None) if rec.get("lon") not in (None, "") else None,
        now_ist,
    )

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        INSERT OR REPLACE INTO khasra_ownership (
            uq, district, tehsil, village, murabba, khasra_no, khasra_label,
            jamabandi_year, khewat_no, khatauni_no, owners_json, cultivator_kashtkar,
            area_kanal, area_marla, area_sarsai, area_raw_text,
            area_acres_doc, area_sqyd_doc, area_sqm_doc, area_sqft_doc,
            polygon_area_acres, area_mismatch_pct, land_type, mutation_status,
            encumbrance_flag, encumbrance_flags_json, remarks_kaifiyat,
            source_type, source_file, source_original_name, ai_confidence,
            verification_notes, lat, lon, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, values)
    conn.commit()
    cur.execute("SELECT * FROM khasra_ownership WHERE uq = ?", (uq_key,))
    cols = [desc[0] for desc in cur.description]
    saved_row = cur.fetchone()
    conn.close()
    return _row_to_ownership_dict(saved_row, cols)


def _check_gemini_status() -> dict:
    has_key = bool((os.getenv("GEMINI_API_KEY") or "").strip())
    has_sdk = False
    try:
        from google import genai  # noqa: F401
        has_sdk = True
    except ImportError:
        has_sdk = False
    return {
        "ready": has_key and has_sdk,
        "has_api_key": has_key,
        "has_sdk": has_sdk,
        "model": GEMINI_MODEL,
    }


def _detect_doc_mime(filename: str, content_type: Optional[str]) -> str:
    ct = (content_type or "").lower().strip()
    if ct and ct != "application/octet-stream":
        return ct
    fn = (filename or "").lower()
    if fn.endswith(".pdf"):
        return "application/pdf"
    if fn.endswith(".png"):
        return "image/png"
    if fn.endswith(".webp"):
        return "image/webp"
    if fn.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    return "application/octet-stream"


def _parse_jamabandi_with_gemini(raw_bytes: bytes, filename: str, mime: str, expected_khasra: str, expected_village: str) -> dict:
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise HTTPException(
            status_code=503,
            detail="google-genai package is not installed. Run `python -m pip install google-genai` and restart Uvicorn.",
        )

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY is missing in .env. Add GEMINI_API_KEY and restart Uvicorn.",
        )

    client = genai.Client(api_key=api_key)
    ai_bytes = raw_bytes
    ai_mime = mime

    if mime.startswith("image/"):
        from PIL import ImageOps
        im = Image.open(io.BytesIO(raw_bytes))
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((2200, 2200))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        ai_bytes = buf.getvalue()
        ai_mime = "image/jpeg"

    temp_path = None
    gfile = None
    try:
        if len(ai_bytes) > 4 * 1024 * 1024:
            suffix = os.path.splitext(filename or ".pdf")[1] or ".pdf"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(ai_bytes)
                temp_path = tmp.name
            gfile = client.files.upload(file=temp_path, config={"mime_type": ai_mime})
            doc_part = gfile
        else:
            doc_part = types.Part.from_bytes(data=ai_bytes, mime_type=ai_mime)

        prompt = f"""
You are a Senior Revenue & Land Record Specialist in Haryana (India).
Read this uploaded Haryana Jamabandi Nakal (Record of Rights) or Certified Land Record copy (PDF or scanned image, in Hindi/Devanagari and/or English).
Expected selected parcel context (for cross-verification ONLY - do NOT force-match if document says something else):
- Expected Village: {expected_village or 'Not specified'}
- Expected Khasra/Murabba: {expected_khasra or 'Not specified'}

Extract STRICTLY what is written in the document. Do NOT invent names, shares, numbers, or remarks.
Return STRICT JSON matching this schema:
{{
  "district": "",
  "tehsil": "",
  "village": "",
  "jamabandi_year": "",
  "khewat_no": "",
  "khatauni_no": "",
  "murabba": "",
  "khasra_no": "",
  "owners": [{{"name": "", "name_hindi": "", "father_or_husband": "", "share_hissa": ""}}],
  "cultivator_kashtkar": "",
  "area_kanal": 0,
  "area_marla": 0,
  "area_sarsai": 0,
  "area_raw_text": "",
  "land_type": "",
  "mutation_status": "",
  "encumbrance_flag": false,
  "encumbrance_flags": [],
  "remarks_kaifiyat": "",
  "ai_confidence": "High / Medium / Low",
  "verification_notes": ""
}}
"""
        resp = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[doc_part, prompt],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        raw_text = (resp.text or "").strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`")
            if raw_text.lower().startswith("json"):
                raw_text = raw_text[4:].strip()
        return json.loads(raw_text)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass
        if gfile:
            try:
                client.files.delete(name=gfile.name)
            except Exception:
                pass


def _default_overlay_config() -> dict:
    return {
        "master_plan": {
            "mode": "none",
            "vector_file": None,
            "raster_file": None,
            "raster_bounds": [[28.28784, 76.82657], [28.55523, 77.13585]],
            "service_url": "",
            "wms_layers": "",
            "referer": "https://onemapggm.gmda.gov.in/",
            "opacity": 0.55,
            "source_label": "DTCP Haryana Final Development Plan 2031",
        },
        "khasra": {
            "mode": "none",
            "vector_file": None,
            "raster_file": None,
            "raster_bounds": [[28.4550, 76.9550], [28.4950, 76.9950]],
            "service_url": "",
            "wms_layers": "",
            "referer": "https://jamabandi.nic.in/",
            "opacity": 0.85,
            "source_label": "HARSAC / Jamabandi Haryana Cadastral Map",
        },
    }


def load_overlay_config() -> dict:
    cfg = _default_overlay_config()
    if os.path.isfile(OVERLAY_CFG_PATH):
        try:
            with open(OVERLAY_CFG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            for key in ("master_plan", "khasra"):
                if isinstance(saved.get(key), dict):
                    cfg[key].update(saved[key])
        except Exception:
            pass

    if cfg["master_plan"]["mode"] == "none":
        for folder in (OVERLAYS_DIR, DATA_DIR):
            for fname in ("gurgaon_master_plan.geojson", "gurgaon_fdp_2031.geojson"):
                if os.path.isfile(os.path.join(folder, fname)):
                    cfg["master_plan"]["mode"] = "vector"
                    cfg["master_plan"]["vector_file"] = os.path.join(folder, fname)
                    break
            if cfg["master_plan"]["mode"] != "none":
                break
        if cfg["master_plan"]["mode"] == "none":
            for fname in ("master_plan_raster.png", "master_plan_raster.jpg", "gurgaon_fdp_2031.png"):
                if os.path.isfile(os.path.join(OVERLAYS_DIR, fname)):
                    cfg["master_plan"]["mode"] = "raster"
                    cfg["master_plan"]["raster_file"] = fname
                    break

    if cfg["khasra"]["mode"] == "none":
        for folder in (OVERLAYS_DIR, DATA_DIR):
            for fname in ("gurgaon_khasras.parquet", "khasras.parquet"):
                if os.path.isfile(os.path.join(folder, fname)):
                    cfg["khasra"]["mode"] = "parquet"
                    cfg["khasra"]["vector_file"] = os.path.join(folder, fname)
                    break
            if cfg["khasra"]["mode"] != "none":
                break
        if cfg["khasra"]["mode"] == "none":
            for folder in (OVERLAYS_DIR, DATA_DIR):
                for fname in ("gurgaon_khasras.geojson", "khasras.geojson"):
                    if os.path.isfile(os.path.join(folder, fname)):
                        cfg["khasra"]["mode"] = "geojson"
                        cfg["khasra"]["vector_file"] = os.path.join(folder, fname)
                        break
                if cfg["khasra"]["mode"] != "none":
                    break

    return cfg


def save_overlay_config(cfg: dict):
    with open(OVERLAY_CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


def _clean_prop_val(v) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    s = str(v).strip()
    return s[:-2] if s.endswith(".0") else s


def _extract_khasra_meta(props: dict, uid: str = "") -> dict:
    """Normalizes Haryana/HARSAC/Jamabandi/GMDA/Bhuvan khasra attributes (incl. n_murr_no & n_khas_no)."""
    flat = {}
    for k, v in (props or {}).items():
        if isinstance(v, dict):
            for sk, sv in v.items():
                flat[str(sk).lower()] = _clean_prop_val(sv)
        else:
            flat[str(k).lower()] = _clean_prop_val(v)

    def _is_valid(val: str) -> bool:
        return bool(val) and val.lower() not in ("none", "null", "nan", "-")

    def _pick(exact_keys, substr_keys=(), exclude_substrs=()):
        for ek in exact_keys:
            val = flat.get(ek, "")
            if _is_valid(val):
                return val
        for k, val in flat.items():
            if not _is_valid(val):
                continue
            if any(ex in k for ex in exclude_substrs):
                continue
            if any(sk in k for sk in substr_keys):
                return val
        return ""

    murabba = _pick(
        (
            "n_murr_no", "murr_no", "murrno", "murr",
            "murabba", "murabba_no", "murabbano", "muraba", "muraba_no",
            "mustil", "mustil_no", "mustilno", "musteel", "musteel_no",
            "m_khasra_r", "rect_no", "rectno", "rectangle", "rect", "m_no",
        ),
        substr_keys=("murr", "murab", "mustil", "musteel", "rect"),
        exclude_substrs=("area", "len", "code"),
    )import base64, os, secrets
from fastapi import Request
from fastapi.responses import Response

@app.middleware("http")
async def basic_auth_middleware(request: Request, call_next):
    # Allow Render's internal health checks (HEAD /)
    if request.method == "HEAD":
        return await call_next(request)

    users_env = os.getenv("PORTAL_USERS", "").strip()
    if not users_env:
        return await call_next(request)  # No auth if env var is unset (e.g., local PC)

    valid_users = {}
    for pair in users_env.split(","):
        if ":" in pair:
            u, p = pair.strip().split(":", 1)
            valid_users[u.strip()] = p.strip()

    auth = request.headers.get("Authorization", "")
    if auth.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth.split(" ", 1)[1]).decode("utf-8")
            username, password = decoded.split(":", 1)
            expected = valid_users.get(username)
            if expected is not None and secrets.compare_digest(password, expected):
                return await call_next(request)
        except Exception:
            pass

    return Response(
        content="Unauthorized — Company Login Required",
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="Land Intelligence Portal"'},
    )
    khasra = _pick(
        (
            "n_khas_no", "khas_no", "khasno", "khas",
            "khasra_no", "khasrano", "khasra", "khasra_num", "khasra_n", "khasra_id",
            "killa_no", "killano", "killa", "killa_num", "killa_id", "kila_no", "kila",
            "m_khasra_n", "kh_no", "k_no", "kno", "plot_no", "plotno",
            "survey_no", "surveyno", "parcel_no", "parcel_id", "khasra_name",
            "label", "text", "name", "number", "no",
        ),
        substr_keys=("khas", "killa", "kila", "kh_no", "k_no", "plot", "survey", "parcel"),
        exclude_substrs=("area", "len", "type", "status", "vill", "teh", "dist"),
    )
    village = _pick(
        (
            "n_v_name", "v_name", "vname",
            "village", "vill_nm", "vill_name", "village_name",
            "vil_name", "vil_nm", "mauza", "moza", "revenue_village", "rev_vill",
            "hadbast_name", "hadbast",
        ),
        substr_keys=("vill", "vil_", "v_name", "mauza", "moza"),
        exclude_substrs=("code", "id", "area", "len"),
    )
    tehsil = _pick(
        (
            "n_t_name", "t_name", "tname",
            "tehsil", "teh_nm", "teh_name", "tehsil_name", "subdist", "taluka",
        ),
        substr_keys=("teh", "t_name", "subdist", "taluk"),
        exclude_substrs=("code", "id"),
    )
    district = _pick(
        ("n_d_name", "d_name", "dname", "district", "dist_name", "dtname"),
        substr_keys=("d_name", "dist"),
        exclude_substrs=("code", "id"),
    )
    uq_id = _pick(("uq", "unique_id", "parcel_uid"))

    if not khasra and uq_id and "//" in uq_id:
        parts = [p.strip() for p in uq_id.split("//")]
        if len(parts) >= 2:
            if not murabba:
                murabba = parts[-2]
            khasra = parts[-1]

    murabba_clean = "" if murabba in ("", "0", "00") else murabba
    khasra_clean = "" if khasra in ("", "0", "00") else khasra

    if murabba_clean and khasra_clean:
        if khasra_clean == murabba_clean or "//" in khasra_clean or khasra_clean.startswith(f"{murabba_clean}//"):
            label = khasra_clean
        else:
            label = f"{murabba_clean}//{khasra_clean}"
    else:
        label = khasra_clean or murabba_clean

    raw_clean = {
        k: v for k, v in flat.items()
        if _is_valid(v)
        and not any(
            s in k
            for s in ("shape_leng", "shape_area", "shape.st", "st_area", "st_length", "created_", "last_edited_", "objectid")
        )
    }

    return {
        "khasra_uid": uid or uq_id or f"{village}_{label}",
        "khasra_label": label,
        "has_number": bool(label),
        "murabba": murabba_clean,
        "khasra_no": khasra_clean,
        "village": village,
        "tehsil": tehsil,
        "district": district,
        "uq": uq_id,
        "raw_props": raw_clean,
    }


def _extract_mp_meta(props: dict) -> dict:
    low = {str(k).lower(): _clean_prop_val(v) for k, v in (props or {}).items()}
    landuse = (
        low.get("landuse") or low.get("land_use") or low.get("zone_name")
        or low.get("use_zone") or low.get("category") or low.get("zone")
        or low.get("name") or "Master Plan Zone"
    )
    sector = low.get("sector") or low.get("sec_no") or low.get("sector_no") or ""
    return {
        "landuse": landuse,
        "sector": sector,
        "raw": {k: v for k, v in low.items() if v} if low else {},
    }


def _ensure_mp_vector_loaded(cfg: dict):
    vpath = cfg["master_plan"].get("vector_file")
    if not vpath or not os.path.isfile(vpath):
        return
    if _MP_VECTOR_CACHE["loaded"] and _MP_VECTOR_CACHE["path"] == vpath:
        return
    try:
        with open(vpath, "r", encoding="utf-8") as f:
            gj = json.load(f)
        geoms, props_list = [], []
        for feat in gj.get("features", []):
            g_raw = feat.get("geometry")
            if not g_raw:
                continue
            g = shape(g_raw)
            if g.is_empty:
                continue
            geoms.append(g)
            props_list.append(_extract_mp_meta(feat.get("properties") or {}))
        _MP_VECTOR_CACHE.update({
            "loaded": True,
            "path": vpath,
            "geoms": geoms,
            "props": props_list,
            "tree": STRtree(geoms) if geoms else None,
        })
    except Exception as e:
        print("Master Plan GeoJSON load error:", e)


def _ensure_khasra_geojson_loaded(cfg: dict):
    vpath = cfg["khasra"].get("vector_file")
    if not vpath or not vpath.lower().endswith(".geojson") or not os.path.isfile(vpath):
        return
    if _KH_GEOJSON_CACHE["loaded"] and _KH_GEOJSON_CACHE["path"] == vpath:
        return
    try:
        with open(vpath, "r", encoding="utf-8") as f:
            gj = json.load(f)
        geoms, props_list = [], []
        for feat in gj.get("features", []):
            g_raw = feat.get("geometry")
            if not g_raw:
                continue
            g = shape(g_raw)
            if g.is_empty:
                continue
            geoms.append(g)
            props_list.append(_extract_khasra_meta(feat.get("properties") or {}))
        _KH_GEOJSON_CACHE.update({
            "loaded": True,
            "path": vpath,
            "geoms": geoms,
            "props": props_list,
            "tree": STRtree(geoms) if geoms else None,
        })
    except Exception as e:
        print("Khasra GeoJSON load error:", e)


def _query_khasras_bbox(cfg: dict, min_lon: float, min_lat: float, max_lon: float, max_lat: float, limit: int = 1200) -> list:
    mode = cfg["khasra"].get("mode")
    vpath = cfg["khasra"].get("vector_file")
    if not vpath or not os.path.isfile(vpath):
        return []

    features = []
    qbox = box(min_lon, min_lat, max_lon, max_lat)

    if mode == "parquet" and vpath.lower().endswith(".parquet"):
        try:
            df = pd.read_parquet(
                vpath,
                filters=[
                    ("xmax", ">=", min_lon),
                    ("xmin", "<=", max_lon),
                    ("ymax", ">=", min_lat),
                    ("ymin", "<=", max_lat),
                ],
            )
            if df.empty:
                return []
            if len(df) > limit:
                df = df.head(limit)
            parsed = shapely.from_wkb(df["geometry"].tolist(), on_invalid="ignore")
            non_geom_cols = [c for c in df.columns if c not in ("geometry", "xmin", "ymin", "xmax", "ymax")]
            records = df[non_geom_cols].to_dict(orient="records") if non_geom_cols else [{} for _ in range(len(df))]
            for idx_i, (g, rec) in enumerate(zip(parsed, records)):
                if g is None or g.is_empty or not g.intersects(qbox):
                    continue
                c = g.centroid
                uid = f"{round(c.y, 6)}_{round(c.x, 6)}_{idx_i}"
                meta = _extract_khasra_meta(rec, uid=uid)
                features.append({
                    "type": "Feature",
                    "geometry": mapping(g),
                    "properties": meta,
                })
        except Exception as e:
            print("Khasra Parquet query error:", e)
    elif mode == "geojson":
        _ensure_khasra_geojson_loaded(cfg)
        tree = _KH_GEOJSON_CACHE.get("tree")
        if tree is not None:
            idxs = tree.query(qbox, predicate="intersects")
            for idx in list(idxs)[:limit]:
                g = _KH_GEOJSON_CACHE["geoms"][idx]
                features.append({
                    "type": "Feature",
                    "geometry": mapping(g),
                    "properties": _KH_GEOJSON_CACHE["props"][idx],
                })

    return features


def _classify_fdp_rgb(r: int, g: int, b: int):
    mx = max(r, g, b)
    mn = min(r, g, b)
    sat = (mx - mn) / max(mx, 1)

    if b >= 145 and (b - r) >= 45 and b >= g - 15:
        return ("Commercial / Retail Belt (FDP 2031)", "Commercial / SCO Norms (per FDP 2031 & HBC)", "Blue commercial/retail zone on FDP 2031")
    if g >= 135 and (g - r) >= 25 and (g - b) >= 15:
        return ("Open Space / Green Belt / Park (FDP 2031)", "Green Belt / Open Space (Verify CLU/TDR rules)", "Green open space / green belt on FDP 2031")
    if b >= 120 and r >= 120 and (r - g) >= 20 and (b - g) >= 15:
        return ("Industrial / IMT / Institutional Zone (FDP 2031)", "Industrial / Institutional Norms (per FDP 2031)", "Violet/purple zone on FDP 2031")
    if r >= 170 and (r - g) >= 35 and (r - b) >= 20:
        return ("Public & Semi-Public / Institutional / Special (FDP 2031)", "PSP / Institutional Norms (Subject to DTCP)", "Pink/rose/red zone on FDP 2031")
    if r >= 185 and g >= 175 and (r - b) >= 35 and (g - b) >= 20:
        return ("Residential Zone (FDP 2031)", "1.75 Base FAR (up to 2.60+ with TOD/TDR per HBC)", "Yellow residential zone on FDP 2031")
    if sat < 0.14 and mx >= 170:
        return ("Transport / Sector Road / Mixed-Use Corridor (FDP 2031)", "Road Reservation / Adjacent Zone Norms", "Neutral/road corridor on FDP 2031")
    return None


def _sample_raster_fdp_zone(mp_cfg: dict, lat: float, lon: float):
    if mp_cfg.get("mode") != "raster":
        return None
    rfile = mp_cfg.get("raster_file")
    bounds = mp_cfg.get("raster_bounds")
    if not rfile or not bounds or len(bounds) != 2:
        return None
    rpath = os.path.join(OVERLAYS_DIR, os.path.basename(rfile))
    if not os.path.isfile(rpath):
        return None
    try:
        (s_lat, w_lon), (n_lat, e_lon) = bounds
        min_mx, min_my = _ll_to_merc(float(s_lat), float(w_lon))
        max_mx, max_my = _ll_to_merc(float(n_lat), float(e_lon))
        pmx, pmy = _ll_to_merc(lat, lon)
        if not (min_mx <= pmx <= max_mx and min_my <= pmy <= max_my):
            return None

        im = Image.open(rpath).convert("RGBA")
        w, h = im.size
        u = (pmx - min_mx) / max(max_mx - min_mx, 1e-9)
        v = (max_my - pmy) / max(max_my - min_my, 1e-9)
        cx, cy = int(u * w), int(v * h)
        if not (0 <= cx < w and 0 <= cy < h):
            return None

        rad = max(4, min(25, w // 220))
        patch = im.crop((max(0, cx - rad), max(0, cy - rad), min(w, cx + rad + 1), min(h, cy + rad + 1)))
        votes = {}
        for r, g, b, a in patch.getdata():
            if a < 60 or (r < 90 and g < 90 and b < 90):
                continue
            cls = _classify_fdp_rgb(r, g, b)
            if cls:
                votes[cls[0]] = (votes.get(cls[0], (0, cls))[0] + 1, cls)

        if not votes:
            return None
        best_zone, (_, (_, far_hint, color_note)) = max(votes.items(), key=lambda kv: kv[1][0])
        return {
            "zone_name": best_zone,
            "far_indicative": far_hint,
            "detail": f"{color_note} (sampled around {lat:.4f}, {lon:.4f})",
            "method": "Raster Colour Sampling (FDP 2031 Overlay)",
        }
    except Exception:
        return None


def _intersect_vector_overlays(cfg: dict, target_geom) -> dict:
    """Checks site point/polygon against local Master Plan & Khasra vectors if loaded."""
    result = {
        "fdp_2031_landuse": None,
        "fdp_2031_source": cfg["master_plan"].get("source_label"),
        "khasra_numbers": [],
        "revenue_villages": [],
        "tehsils": [],
        "districts": [],
        "uq_ids": [],
        "khasra_records": [],
    }

    if cfg["master_plan"].get("mode") == "vector":
        _ensure_mp_vector_loaded(cfg)
        tree = _MP_VECTOR_CACHE.get("tree")
        if tree is not None:
            idxs = tree.query(target_geom, predicate="intersects")
            zones = []
            for idx in idxs:
                p = _MP_VECTOR_CACHE["props"][idx]
                lu = p.get("landuse")
                if lu and lu not in zones:
                    zones.append(lu)
            if zones:
                result["fdp_2031_landuse"] = " / ".join(zones[:3])

    if cfg["khasra"].get("mode") in ("parquet", "geojson"):
        minx, miny, maxx, maxy = target_geom.bounds
        pad = 0.0005
        feats = _query_khasras_bbox(cfg, minx - pad, miny - pad, maxx + pad, maxy + pad, limit=200)
        k_labels, villages, tehsils, districts, uq_ids, k_records = [], [], [], [], [], []
        seen_rec_keys = set()
        is_poly = target_geom.geom_type in ("Polygon", "MultiPolygon")
        for f in feats:
            g = shape(f["geometry"])
            if is_poly:
                if not g.intersects(target_geom):
                    continue
                inter_area = g.intersection(target_geom).area
                if inter_area <= 5e-10:
                    continue
            elif not g.intersects(target_geom):
                continue

            fp = f["properties"]
            kl = fp.get("khasra_label")
            vl = fp.get("village")
            tl = fp.get("tehsil")
            dl = fp.get("district")
            uq = fp.get("uq") or make_ownership_key("", vl, fp.get("murabba", ""), fp.get("khasra_no", ""))
            poly_ac = round(compute_polygon_area_sqm(f["geometry"]) / SQM_PER_ACRE, 4)
            c = g.centroid

            if kl and kl not in k_labels:
                k_labels.append(kl)
            if vl and vl not in villages:
                villages.append(vl)
            if tl and tl not in tehsils:
                tehsils.append(tl)
            if dl and dl not in districts:
                districts.append(dl)
            if uq and uq not in uq_ids:
                uq_ids.append(uq)

            if uq not in seen_rec_keys:
                seen_rec_keys.add(uq)
                k_records.append({
                    "uq": uq,
                    "district": dl or "Gurugram",
                    "tehsil": tl or "",
                    "village": vl or "",
                    "murabba": fp.get("murabba") or "",
                    "khasra_no": fp.get("khasra_no") or "",
                    "khasra_label": kl or "",
                    "polygon_area_acres": poly_ac,
                    "lat": round(float(c.y), 6),
                    "lon": round(float(c.x), 6),
                })

        result["khasra_numbers"] = k_labels[:25]
        result["revenue_villages"] = villages[:5]
        result["tehsils"] = tehsils[:5]
        result["districts"] = districts[:3]
        result["uq_ids"] = uq_ids[:25]
        result["khasra_records"] = k_records[:25]

    return result


def compute_polygon_area_sqm(geojson_geom: dict) -> float:
    geom = shape(geojson_geom)
    if geom.is_empty:
        return 0.0
    c = geom.centroid
    lat0_rad = math.radians(c.y)
    m_per_deg_lat = 111132.92 - 559.82 * math.cos(2 * lat0_rad) + 1.175 * math.cos(4 * lat0_rad)
    m_per_deg_lon = 111412.84 * math.cos(lat0_rad) - 93.5 * math.cos(3 * lat0_rad)

    def _proj(lon, lat, z=None):
        return (lon - c.x) * m_per_deg_lon, (lat - c.y) * m_per_deg_lat

    return abs(transform(_proj, geom).area)


def load_json_safe(filename: str, default: Any):
    path = os.path.join(DATA_DIR, filename)
    if not os.path.isfile(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def normalize_sector_token(text: str) -> str:
    if not text:
        return ""
    m = re.search(r"\bSector[\s\-]*0*(\d+)\s*([A-Z]?)\b", text, flags=re.IGNORECASE)
    if m:
        return f"Sector {int(m.group(1))}{m.group(2).upper()}"
    return ""


def map_corridor_from_sector(sector_label: str) -> str:
    m = re.search(r"Sector\s+(\d+)", sector_label or "", flags=re.IGNORECASE)
    if m:
        s = int(m.group(1))
        if s in range(99, 116) or s in (36, 37, 88):
            return "Dwarka Expressway"
        if s in range(68, 80):
            return "Southern Peripheral Road (SPR)"
        if s in range(58, 68):
            return "Golf Course Extension Road (GCER)"
        if s in range(81, 96):
            return "New Gurgaon"
        if s in range(42, 58) or s in range(24, 30):
            return "Golf Course Road / DLF / Cyber City"
        if s in range(1, 24) or s in range(30, 42):
            return "Old Gurgaon / NH-48 Core"
    low = (sector_label or "").lower()
    if "dlf" in low or "golf course" in low or "cyber" in low:
        return "Golf Course Road / DLF / Cyber City"
    if "sohna" in low:
        return "Sohna Corridor"
    if "manesar" in low:
        return "IMT Manesar"
    return "Gurugram Micro-Market"


def list_collector_pdfs() -> List[Dict[str, Any]]:
    if not os.path.isdir(COLLECTOR_DIR):
        return []
    out = []
    for fn in sorted(os.listdir(COLLECTOR_DIR)):
        if fn.lower().endswith(".pdf"):
            fpath = os.path.join(COLLECTOR_DIR, fn)
            clean_lbl = (
                fn.replace("Collector_Rate_Year_2026-27_8211_", "")
                .replace(".pdf", "")
                .replace("_", " ")
                .strip()
            )
            out.append({
                "tehsil": clean_lbl or fn,
                "filename": fn,
                "size_mb": round(os.path.getsize(fpath) / (1024 * 1024), 2),
                "url": f"/collector-rates/{fn}",
            })
    return out


class FeasibilityRequest(BaseModel):
    lat: float
    lon: float
    polygon_geojson: Optional[Dict[str, Any]] = None
    selected_khasras: Optional[List[str]] = None
    selected_khasra_records: Optional[List[Dict[str, Any]]] = None
    area_acres: Optional[float] = None
    road_width_m: float = 24.0
    radius_km: float = 5.0


class OverlaySettingsUpdate(BaseModel):
    layer: str
    mode: Optional[str] = None
    service_url: Optional[str] = None
    wms_layers: Optional[str] = None
    referer: Optional[str] = None
    opacity: Optional[float] = None
    raster_bounds: Optional[List[List[float]]] = None
    source_label: Optional[str] = None


class MergePolygonsRequest(BaseModel):
    geometries: List[Dict[str, Any]]


class OwnerEntry(BaseModel):
    name: str
    name_hindi: Optional[str] = ""
    father_or_husband: Optional[str] = ""
    share_hissa: Optional[str] = ""


class ManualOwnershipRequest(BaseModel):
    uq: Optional[str] = ""
    district: Optional[str] = "Gurugram"
    tehsil: Optional[str] = ""
    village: Optional[str] = ""
    murabba: Optional[str] = ""
    khasra_no: Optional[str] = ""
    khasra_label: Optional[str] = ""
    jamabandi_year: Optional[str] = ""
    khewat_no: Optional[str] = ""
    khatauni_no: Optional[str] = ""
    owners: List[OwnerEntry] = []
    cultivator_kashtkar: Optional[str] = ""
    area_kanal: float = 0.0
    area_marla: float = 0.0
    area_sarsai: float = 0.0
    area_raw_text: Optional[str] = ""
    polygon_area_acres: float = 0.0
    land_type: Optional[str] = ""
    mutation_status: Optional[str] = ""
    encumbrance_flag: bool = False
    encumbrance_flags: List[str] = []
    remarks_kaifiyat: Optional[str] = ""
    source_type: Optional[str] = "Manual Entry"
    source_file: Optional[str] = ""
    source_original_name: Optional[str] = ""
    ai_confidence: Optional[str] = "Manual"
    verification_notes: Optional[str] = ""
    lat: Optional[float] = None
    lon: Optional[float] = None


@app.get("/")
def serve_home():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/collector-rates/{filename}")
def serve_collector_pdf(filename: str):
    safe = os.path.basename(filename)
    path = os.path.join(COLLECTOR_DIR, safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Collector rate PDF not found.")
    return FileResponse(path, media_type="application/pdf")


@app.get("/overlays/files/{filename}")
def serve_overlay_file(filename: str):
    safe = os.path.basename(filename)
    path = os.path.join(OVERLAYS_DIR, safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Overlay file not found.")
    return FileResponse(path)


@app.get("/ownership-docs/{filename}")
def serve_ownership_doc(filename: str):
    safe = os.path.basename(filename)
    path = os.path.join(OWNERSHIP_DOCS_DIR, safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Ownership document not found.")
    return FileResponse(path)


@app.get("/api/overlays/config")
def get_overlays_config():
    return JSONResponse(load_overlay_config())


@app.post("/api/overlays/settings")
def update_overlay_settings(req: OverlaySettingsUpdate):
    if req.layer not in ("master_plan", "khasra"):
        raise HTTPException(status_code=400, detail="layer must be 'master_plan' or 'khasra'.")
    cfg = load_overlay_config()
    sec = cfg[req.layer]
    for field in ("mode", "service_url", "wms_layers", "referer", "opacity", "raster_bounds", "source_label"):
        val = getattr(req, field)
        if val is not None:
            sec[field] = val
    save_overlay_config(cfg)
    return JSONResponse({"status": "ok", "config": cfg})


@app.post("/api/overlays/upload")
async def upload_overlay_file(
    layer: str = Form(...),
    file: UploadFile = File(...),
):
    if layer not in ("master_plan", "khasra"):
        raise HTTPException(status_code=400, detail="layer must be 'master_plan' or 'khasra'.")

    fname = (file.filename or "").strip()
    ext = os.path.splitext(fname)[1].lower()
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    cfg = load_overlay_config()

    if ext in (".geojson", ".json"):
        out_name = f"gurgaon_{layer}.geojson"
        out_path = os.path.join(OVERLAYS_DIR, out_name)
        with open(out_path, "wb") as f:
            f.write(raw)
        if layer == "master_plan":
            cfg["master_plan"]["mode"] = "vector"
            cfg["master_plan"]["vector_file"] = out_path
            _MP_VECTOR_CACHE["loaded"] = False
        else:
            cfg["khasra"]["mode"] = "geojson"
            cfg["khasra"]["vector_file"] = out_path
            _KH_GEOJSON_CACHE["loaded"] = False
        save_overlay_config(cfg)
        return JSONResponse({"status": "ok", "mode": cfg[layer]["mode"], "filename": out_name, "config": cfg})

    if ext == ".parquet":
        out_name = f"gurgaon_{layer}.parquet"
        out_path = os.path.join(OVERLAYS_DIR, out_name)
        with open(out_path, "wb") as f:
            f.write(raw)
        cfg[layer]["mode"] = "parquet"
        cfg[layer]["vector_file"] = out_path
        save_overlay_config(cfg)
        return JSONResponse({"status": "ok", "mode": "parquet", "filename": out_name, "config": cfg})

    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        out_name = f"{layer}_raster.png"
        out_path = os.path.join(OVERLAYS_DIR, out_name)
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
        im.thumbnail((4096, 4096))
        im.save(out_path, format="PNG")
        cfg[layer]["mode"] = "raster"
        cfg[layer]["raster_file"] = out_name
        save_overlay_config(cfg)
        return JSONResponse({"status": "ok", "mode": "raster", "filename": out_name, "config": cfg})

    if ext == ".pdf":
        try:
            import pypdfium2 as pdfium
        except ImportError:
            raise HTTPException(
                status_code=400,
                detail="To upload a PDF map directly, run `pip install pypdfium2` (or export the PDF page as a PNG/JPG first).",
            )
        pdf = pdfium.PdfDocument(raw)
        page = pdf[0]
        pil_img = page.render(scale=2.0).to_pil().convert("RGBA")
        pil_img.thumbnail((4096, 4096))
        out_name = f"{layer}_raster.png"
        out_path = os.path.join(OVERLAYS_DIR, out_name)
        pil_img.save(out_path, format="PNG")
        cfg[layer]["mode"] = "raster"
        cfg[layer]["raster_file"] = out_name
        save_overlay_config(cfg)
        return JSONResponse({"status": "ok", "mode": "raster", "filename": out_name, "config": cfg})

    raise HTTPException(status_code=400, detail="Unsupported file format. Upload .geojson, .parquet, .png, .jpg, or .pdf.")


@app.get("/api/gis/master-plan")
def get_master_plan_geojson(bbox: Optional[str] = Query(default=None)):
    cfg = load_overlay_config()
    if cfg["master_plan"].get("mode") != "vector":
        return JSONResponse({"type": "FeatureCollection", "features": []})
    _ensure_mp_vector_loaded(cfg)
    tree = _MP_VECTOR_CACHE.get("tree")
    if tree is None:
        return JSONResponse({"type": "FeatureCollection", "features": []})

    if bbox:
        try:
            min_lon, min_lat, max_lon, max_lat = [float(x) for x in bbox.split(",")]
            qbox = box(min_lon, min_lat, max_lon, max_lat)
            idxs = list(tree.query(qbox, predicate="intersects"))[:600]
        except Exception:
            idxs = list(range(min(600, len(_MP_VECTOR_CACHE["geoms"]))))
    else:
        idxs = list(range(min(600, len(_MP_VECTOR_CACHE["geoms"]))))

    feats = [
        {
            "type": "Feature",
            "geometry": mapping(_MP_VECTOR_CACHE["geoms"][i]),
            "properties": _MP_VECTOR_CACHE["props"][i],
        }
        for i in idxs
    ]
    return JSONResponse({"type": "FeatureCollection", "features": feats})


@app.get("/api/gis/khasras")
def get_khasras_geojson(bbox: str = Query(...)):
    cfg = load_overlay_config()
    if cfg["khasra"].get("mode") not in ("parquet", "geojson"):
        return JSONResponse({"type": "FeatureCollection", "features": []})
    try:
        min_lon, min_lat, max_lon, max_lat = [float(x) for x in bbox.split(",")]
    except Exception:
        raise HTTPException(status_code=400, detail="bbox must be minLon,minLat,maxLon,maxLat")

    if (max_lon - min_lon) > 0.08 or (max_lat - min_lat) > 0.08:
        return JSONResponse({"type": "FeatureCollection", "features": [], "hint": "Zoom in closer to view Khasra parcels"})

    feats = _query_khasras_bbox(cfg, min_lon, min_lat, max_lon, max_lat, limit=1200)
    return JSONResponse({"type": "FeatureCollection", "features": feats})


@app.get("/api/gis/khasras/schema")
def get_khasras_schema():
    cfg = load_overlay_config()["khasra"]
    vpath = cfg.get("vector_file")
    if not vpath or not os.path.isfile(vpath):
        return JSONResponse({"loaded": False, "mode": cfg.get("mode"), "columns": [], "sample": []})
    if vpath.lower().endswith(".parquet"):
        df = pd.read_parquet(vpath).head(3)
        cols = [c for c in df.columns if c != "geometry"]
        sample = df[cols].astype(str).to_dict(orient="records")
        return JSONResponse({"loaded": True, "mode": "parquet", "columns": cols, "sample": sample})
    return JSONResponse({"loaded": True, "mode": cfg.get("mode"), "vector_file": os.path.basename(vpath)})


@app.post("/api/gis/merge-polygons")
def merge_selected_khasras(req: MergePolygonsRequest):
    if not req.geometries:
        raise HTTPException(status_code=400, detail="No geometries supplied.")
    geoms = [shape(g.get("geometry", g)) for g in req.geometries]
    merged = unary_union(geoms)
    c = merged.centroid
    return JSONResponse({
        "geometry": mapping(merged),
        "centroid": {"lat": round(float(c.y), 6), "lon": round(float(c.x), 6)},
        "area_sqm": round(compute_polygon_area_sqm(mapping(merged)), 2),
    })


@app.get("/api/gis/proxy-wms")
def proxy_govt_wms_or_arcgis(
    layer: str = Query(...),
    bbox: str = Query(...),
    width: int = Query(256),
    height: int = Query(256),
    srs: str = Query("EPSG:3857"),
):
    if layer not in ("master_plan", "khasra"):
        raise HTTPException(status_code=400, detail="Invalid layer")
    cfg = load_overlay_config()[layer]
    mode = cfg.get("mode")
    base_url = (cfg.get("service_url") or "").strip().rstrip("/")
    if mode not in ("arcgis", "wms") or not base_url:
        return Response(status_code=204)

    if mode == "arcgis":
        export_url = base_url if base_url.lower().endswith("/export") else f"{base_url}/export"
        sr_code = "3857" if "3857" in srs else "4326"
        params = {
            "bbox": bbox,
            "bboxSR": sr_code,
            "imageSR": sr_code,
            "size": f"{width},{height}",
            "format": "png32",
            "transparent": "true",
            "f": "image",
        }
        if cfg.get("wms_layers"):
            params["layers"] = f"show:{cfg['wms_layers']}"
        full_url = f"{export_url}?{urllib.parse.urlencode(params)}"
    else:
        params = {
            "service": "WMS",
            "request": "GetMap",
            "version": "1.1.1",
            "layers": cfg.get("wms_layers", ""),
            "styles": "",
            "format": "image/png",
            "transparent": "true",
            "srs": srs,
            "bbox": bbox,
            "width": width,
            "height": height,
        }
        sep = "&" if "?" in base_url else "?"
        full_url = f"{base_url}{sep}{urllib.parse.urlencode(params)}"

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": cfg.get("referer") or "https://onemapggm.gmda.gov.in/",
        "Accept": "image/png,image/*;q=0.9,*/*;q=0.8",
    }
    try:
        req = urllib.request.Request(full_url, headers=headers)
        with urllib.request.urlopen(req, context=GOVT_SSL_CTX, timeout=12) as resp:
            content = resp.read()
            ctype = resp.headers.get("Content-Type", "image/png")
            return Response(content=content, media_type=ctype)
    except Exception:
        blank = io.BytesIO()
        Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(blank, format="PNG")
        return Response(content=blank.getvalue(), media_type="image/png")


@app.get("/api/ownership/status")
def get_ownership_status():
    init_ownership_db()
    conn = sqlite3.connect(DB_PATH)
    total_saved = conn.execute("SELECT COUNT(*) FROM khasra_ownership").fetchone()[0]
    flagged_cnt = conn.execute("SELECT COUNT(*) FROM khasra_ownership WHERE encumbrance_flag = 1").fetchone()[0]
    conn.close()
    return JSONResponse({
        "gemini": _check_gemini_status(),
        "total_cached": total_saved,
        "flagged_count": flagged_cnt,
    })


@app.get("/api/ownership/lookup")
def lookup_ownership_by_uqs(uqs: str = Query(..., description="Comma-separated HARSAC UQ keys")):
    uq_list = [x.strip() for x in uqs.split(",") if x.strip()]
    return JSONResponse({"records": _get_ownership_by_uqs(uq_list)})


@app.get("/api/ownership/saved")
def list_saved_ownership(q: Optional[str] = Query(default=None)):
    init_ownership_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    if q and q.strip():
        like_q = f"%{q.strip()}%"
        cur.execute(
            """
            SELECT * FROM khasra_ownership
            WHERE uq LIKE ? OR village LIKE ? OR tehsil LIKE ? OR khasra_label LIKE ?
                  OR owners_json LIKE ? OR khewat_no LIKE ?
            ORDER BY updated_at DESC
            LIMIT 200
            """,
            (like_q, like_q, like_q, like_q, like_q, like_q),
        )
    else:
        cur.execute("SELECT * FROM khasra_ownership ORDER BY updated_at DESC LIMIT 200")
    cols = [desc[0] for desc in cur.description]
    rows = cur.fetchall()
    conn.close()
    return JSONResponse({"items": [_row_to_ownership_dict(r, cols) for r in rows]})


@app.post("/api/ownership/extract-and-save")
async def extract_and_save_ownership(
    file: UploadFile = File(...),
    uq: str = Form(""),
    district: str = Form("Gurugram"),
    tehsil: str = Form(""),
    village: str = Form(""),
    murabba: str = Form(""),
    khasra_no: str = Form(""),
    khasra_label: str = Form(""),
    source_type: str = Form("Jamabandi Nakal (Reference Only)"),
    polygon_area_acres: str = Form("0"),
    lat: str = Form(""),
    lon: str = Form(""),
):
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded Jamabandi Nakal file is empty.")

    orig_name = os.path.basename(file.filename or "jamabandi_nakal.pdf")
    mime = _detect_doc_mime(orig_name, file.content_type)
    if mime not in ("application/pdf", "image/jpeg", "image/png", "image/webp"):
        raise HTTPException(status_code=400, detail="Upload a PDF, JPG, PNG, or WebP copy of the Jamabandi Nakal.")

    safe_base = re.sub(r"[^A-Za-z0-9._-]+", "_", orig_name).strip("_")[:80] or "nakal.pdf"
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    saved_filename = f"{ts_tag}_{safe_base}"
    saved_path = os.path.join(OWNERSHIP_DOCS_DIR, saved_filename)
    with open(saved_path, "wb") as out_f:
        out_f.write(raw)

    try:
        parsed = _parse_jamabandi_with_gemini(
            raw_bytes=raw,
            filename=orig_name,
            mime=mime,
            expected_khasra=khasra_label or khasra_no,
            expected_village=village,
        )
    except HTTPException as he:
        return JSONResponse(
            status_code=he.status_code,
            content={
                "detail": he.detail,
                "saved_file": saved_filename,
                "saved_original_name": orig_name,
                "source_doc_url": f"/ownership-docs/{urllib.parse.quote(saved_filename)}",
            },
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={
                "detail": f"Gemini extraction error: {e}",
                "saved_file": saved_filename,
                "saved_original_name": orig_name,
                "source_doc_url": f"/ownership-docs/{urllib.parse.quote(saved_filename)}",
            },
        )

    eff_murr = murabba or str(parsed.get("murabba") or "").strip()
    eff_khas = khasra_no or str(parsed.get("khasra_no") or "").strip()
    eff_vill = village or str(parsed.get("village") or "").strip()
    eff_teh = tehsil or str(parsed.get("tehsil") or "").strip()
    eff_dist = district or str(parsed.get("district") or "Gurugram").strip()

    record_in = {
        "uq": uq,
        "district": eff_dist,
        "tehsil": eff_teh,
        "village": eff_vill,
        "murabba": eff_murr,
        "khasra_no": eff_khas,
        "khasra_label": khasra_label,
        "jamabandi_year": str(parsed.get("jamabandi_year") or "").strip(),
        "khewat_no": str(parsed.get("khewat_no") or "").strip(),
        "khatauni_no": str(parsed.get("khatauni_no") or "").strip(),
        "owners": parsed.get("owners") or [],
        "cultivator_kashtkar": str(parsed.get("cultivator_kashtkar") or "").strip(),
        "area_kanal": parsed.get("area_kanal") or 0,
        "area_marla": parsed.get("area_marla") or 0,
        "area_sarsai": parsed.get("area_sarsai") or 0,
        "area_raw_text": str(parsed.get("area_raw_text") or "").strip(),
        "polygon_area_acres": _safe_float(polygon_area_acres, 0.0),
        "land_type": str(parsed.get("land_type") or "").strip(),
        "mutation_status": str(parsed.get("mutation_status") or "").strip(),
        "encumbrance_flag": bool(parsed.get("encumbrance_flag")),
        "encumbrance_flags": parsed.get("encumbrance_flags") or [],
        "remarks_kaifiyat": str(parsed.get("remarks_kaifiyat") or "").strip(),
        "source_type": source_type or "Jamabandi Nakal (Reference Only)",
        "source_file": saved_filename,
        "source_original_name": orig_name,
        "ai_confidence": str(parsed.get("ai_confidence") or "Medium").strip(),
        "verification_notes": str(parsed.get("verification_notes") or "").strip(),
        "lat": _safe_float(lat, None) if lat not in (None, "") else None,
        "lon": _safe_float(lon, None) if lon not in (None, "") else None,
    }
    saved = _upsert_ownership_record(record_in)
    return JSONResponse({"status": "ok", "record": saved})


@app.post("/api/ownership/save-manual")
def save_manual_ownership(req: ManualOwnershipRequest):
    data = req.model_dump()
    existing_key = make_ownership_key(
        data.get("uq", ""), data.get("village", ""), data.get("murabba", ""), data.get("khasra_no", "")
    )
    if not data.get("source_file"):
        prev = _get_ownership_by_uqs([existing_key]).get(existing_key)
        if prev:
            data["source_file"] = prev.get("source_file") or ""
            data["source_original_name"] = prev.get("source_original_name") or ""
    saved = _upsert_ownership_record(data)
    return JSONResponse({"status": "ok", "record": saved})


@app.delete("/api/ownership/delete")
def delete_ownership_record(uq: str = Query(...), delete_file: bool = Query(False)):
    init_ownership_db()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    row = cur.execute("SELECT source_file FROM khasra_ownership WHERE uq = ?", (uq,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Ownership record not found.")
    src_file = row[0]
    cur.execute("DELETE FROM khasra_ownership WHERE uq = ?", (uq,))
    conn.commit()
    conn.close()
    if delete_file and src_file:
        fpath = os.path.join(OWNERSHIP_DOCS_DIR, os.path.basename(src_file))
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass
    return JSONResponse({"status": "ok", "deleted_uq": uq})


@app.get("/api/bootstrap")
def get_bootstrap_data():
    sectors = load_json_safe("gurgaon_sector_coords.json", {})
    catalysts = load_json_safe("gurgaon_catalysts.json", [])
    bylaws = load_json_safe("haryana_bylaws_2026.json", {"typologies": []})
    collector_pdfs = list_collector_pdfs()
    overlay_cfg = load_overlay_config()

    init_ownership_db()
    stats = {"total_harera": 0, "active_harera": 0, "lapsed_harera": 0, "geocoded_harera": 0, "total_pois": 0, "cached_ownership": 0}
    harera_pins = []

    if os.path.isfile(DB_PATH):
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        stats["total_harera"] = cur.execute("SELECT COUNT(*) FROM harera_projects").fetchone()[0]
        stats["active_harera"] = cur.execute("SELECT COUNT(*) FROM harera_projects WHERE status='Active'").fetchone()[0]
        stats["lapsed_harera"] = cur.execute("SELECT COUNT(*) FROM harera_projects WHERE status='Lapsed'").fetchone()[0]
        stats["geocoded_harera"] = cur.execute("SELECT COUNT(*) FROM harera_projects WHERE lat IS NOT NULL").fetchone()[0]
        stats["total_pois"] = cur.execute("SELECT COUNT(*) FROM osm_pois").fetchone()[0]
        stats["cached_ownership"] = cur.execute("SELECT COUNT(*) FROM khasra_ownership").fetchone()[0]

        rows = cur.execute("""
            SELECT sector, corridor, AVG(lat), AVG(lon),
                   COUNT(*) AS total,
                   SUM(CASE WHEN status='Active' THEN 1 ELSE 0 END) AS active_cnt,
                   SUM(CASE WHEN status='Lapsed' THEN 1 ELSE 0 END) AS lapsed_cnt
            FROM harera_projects
            WHERE lat IS NOT NULL AND lon IS NOT NULL
            GROUP BY sector
        """).fetchall()
        for r in rows:
            harera_pins.append({
                "sector": r[0],
                "corridor": r[1],
                "lat": round(float(r[2]), 6),
                "lon": round(float(r[3]), 6),
                "total": r[4],
                "active": r[5],
                "lapsed": r[6],
            })
        conn.close()

    return JSONResponse({
        "stats": stats,
        "sectors": sectors,
        "catalysts": catalysts,
        "metro_stations": GURGAON_METRO_STATIONS,
        "metro_corridors": GURGAON_METRO_CORRIDORS,
        "bylaws": bylaws,
        "collector_pdfs": collector_pdfs,
        "sector_supply_pins": harera_pins,
        "overlay_config": overlay_cfg,
        "gemini_status": _check_gemini_status(),
    })


def _compute_feasibility_payload(req: FeasibilityRequest) -> dict:
    sectors = load_json_safe("gurgaon_sector_coords.json", {})
    catalysts = load_json_safe("gurgaon_catalysts.json", [])
    bylaws_data = load_json_safe("haryana_bylaws_2026.json", {"typologies": []})
    overlay_cfg = load_overlay_config()

    lat, lon = req.lat, req.lon
    area_source = "User Input"
    target_geom = Point(lon, lat)

    area_sqm = 0.0
    if req.polygon_geojson:
        geom_obj = req.polygon_geojson.get("geometry", req.polygon_geojson)
        area_sqm = compute_polygon_area_sqm(geom_obj)
        if area_sqm > 10:
            target_geom = shape(geom_obj)
            c = target_geom.centroid
            lat, lon = float(c.y), float(c.x)
            area_source = "Selected Khasra / Drawn Polygon (Geodesic)"

    if req.area_acres and req.area_acres > 0 and area_sqm <= 10:
        area_acres = float(req.area_acres)
        area_sqm = area_acres * SQM_PER_ACRE
    elif area_sqm > 10:
        area_acres = area_sqm / SQM_PER_ACRE
    else:
        area_acres = 5.0
        area_sqm = area_acres * SQM_PER_ACRE
        area_source = "Default Indicative Parcel (5.0 Acres — draw polygon or click Khasra)"

    area_sqft = area_acres * SQFT_PER_ACRE
    area_sqyd = area_acres * SQYD_PER_ACRE

    gis_hits = _intersect_vector_overlays(overlay_cfg, target_geom)
    if req.selected_khasra_records:
        gis_hits["khasra_records"] = req.selected_khasra_records
        gis_hits["khasra_numbers"] = list(dict.fromkeys([r.get("khasra_label") for r in req.selected_khasra_records if r.get("khasra_label")]))
        gis_hits["revenue_villages"] = list(dict.fromkeys([r.get("village") for r in req.selected_khasra_records if r.get("village")]))
        gis_hits["tehsils"] = list(dict.fromkeys([r.get("tehsil") for r in req.selected_khasra_records if r.get("tehsil")]))
        gis_hits["districts"] = list(dict.fromkeys([r.get("district") for r in req.selected_khasra_records if r.get("district")]))
        gis_hits["uq_ids"] = list(dict.fromkeys([r.get("uq") for r in req.selected_khasra_records if r.get("uq")]))
    elif req.selected_khasras:
        cleaned_sel = [kl for kl in req.selected_khasras if kl]
        if cleaned_sel:
            gis_hits["khasra_numbers"] = list(dict.fromkeys(cleaned_sel))

    ownership_map = _get_ownership_by_uqs(gis_hits.get("uq_ids", []))

    nearest_sector = "Gurugram"
    nearest_sec_dist = 999.0
    for sec_name, info in sectors.items():
        if not sec_name.startswith("Sector "):
            continue
        d = haversine_km(lat, lon, float(info["lat"]), float(info["lon"]))
        if d < nearest_sec_dist:
            nearest_sec_dist = d
            nearest_sector = sec_name

    for anchor_name in ("Sohna", "Manesar", "Pataudi", "Farukhnagar"):
        info = sectors.get(anchor_name)
        if info:
            d = haversine_km(lat, lon, float(info["lat"]), float(info["lon"]))
            if d < nearest_sec_dist:
                nearest_sec_dist = d
                nearest_sector = anchor_name

    corridor = map_corridor_from_sector(nearest_sector)

    # Accurate Metro & Haryana TOD Policy Evaluation (Operational + Approved Corridors)
    tod_info = evaluate_metro_and_tod(lat, lon)
    min_metro_km = tod_info["effective_tod_km"]
    tod_tier = tod_info["tod_tier"]
    tod_metro_zone = tod_info["tod_status"]

    nearby_catalysts = []
    min_rrts_km = 999.0
    in_global_city_zone = False

    for cat in catalysts:
        d_km = round(haversine_km(lat, lon, float(cat["lat"]), float(cat["lon"])), 2)
        in_influence = d_km <= float(cat.get("influence_km", 1.5))
        ctype = (cat.get("type") or "").lower()
        cname = (cat.get("name") or "").lower()

        if "rrts" in ctype or "rrts" in cname:
            min_rrts_km = min(min_rrts_km, d_km)
        if "global city" in cname and d_km <= 2.2:
            in_global_city_zone = True

        nearby_catalysts.append({
            **cat,
            "distance_km": d_km,
            "in_influence_zone": in_influence,
        })
    nearby_catalysts.sort(key=lambda x: x["distance_km"])

    poi_summary = {"within_3km": {}, "within_5km": {}, "nearest": {}}
    harera_rows = []
    if os.path.isfile(DB_PATH):
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        poi_rows = cur.execute("SELECT name, category, lat, lon FROM osm_pois").fetchall()
        by_cat: Dict[str, List[dict]] = {}
        for pname, pcat, plat, plon in poi_rows:
            d_km = haversine_km(lat, lon, float(plat), float(plon))
            if d_km <= 8.0:
                by_cat.setdefault(pcat, []).append({
                    "name": pname,
                    "category": pcat,
                    "lat": float(plat),
                    "lon": float(plon),
                    "distance_km": round(d_km, 2),
                })

        # Ensure operational Metro stations from our verified network appear in Metro/Rail Station POIs too
        metro_seen = {x["name"].lower() for x in by_cat.get("Metro/Rail Station", [])}
        for st in GURGAON_METRO_STATIONS:
            if st["status"] == "Operational" and st["name"].lower() not in metro_seen:
                d_km = haversine_km(lat, lon, st["lat"], st["lon"])
                if d_km <= 8.0:
                    by_cat.setdefault("Metro/Rail Station", []).append({
                        "name": st["name"],
                        "category": "Metro/Rail Station",
                        "lat": st["lat"],
                        "lon": st["lon"],
                        "distance_km": round(d_km, 2),
                    })

        for pcat, items in by_cat.items():
            items.sort(key=lambda x: x["distance_km"])
            poi_summary["within_3km"][pcat] = sum(1 for x in items if x["distance_km"] <= 3.0)
            poi_summary["within_5km"][pcat] = sum(1 for x in items if x["distance_km"] <= 5.0)
            poi_summary["nearest"][pcat] = items[:6]

        # Fetch ALL HARERA projects (including any with NULL lat/lon so we can resolve via verified sector coords!)
        harera_rows = cur.execute("""
            SELECT project_id, project_name, builder, location, sector, corridor,
                   certificate_no, reg_year, valid_upto, status, source_links, lat, lon
            FROM harera_projects
        """).fetchall()
        conn.close()

    # Locality-Aware HARERA Comparable Engine (re-verifies coordinates against sectors JSON + prioritizes locality)
    comps = []
    radius = max(1.0, min(req.radius_km, 15.0))
    site_sec_norm = normalize_sector_token(nearest_sector) or nearest_sector
    site_villages_low = [v.lower() for v in (gis_hits.get("revenue_villages") or []) if v]

    for r in harera_rows:
        proj_id, proj_name, builder, loc_txt, sec_raw, cor_raw, cert_no, reg_yr, valid_upto, status, links_raw, r_lat, r_lon = r
        sec_clean = normalize_sector_token(sec_raw or "") or normalize_sector_token(loc_txt or "") or (sec_raw or "Other / Village")
        proj_cor = map_corridor_from_sector(sec_clean) if sec_clean != "Other / Village" else (cor_raw or "Gurugram Micro-Market")

        # Always prefer verified sector coordinate from gurgaon_sector_coords.json when available
        sec_info = sectors.get(sec_clean)
        if not sec_info and sec_clean.startswith("Sector "):
            base_sec = re.sub(r"[A-Z]+$", "", sec_clean)
            sec_info = sectors.get(base_sec)

        if sec_info:
            plat, plon = float(sec_info["lat"]), float(sec_info["lon"])
        elif r_lat is not None and r_lon is not None:
            plat, plon = float(r_lat), float(r_lon)
        else:
            plat, plon = None, None

        loc_low = (loc_txt or "").lower()
        is_same_sector = bool(site_sec_norm and sec_clean.lower() == site_sec_norm.lower())
        is_same_village = any(v in loc_low for v in site_villages_low) if site_villages_low else False
        is_same_corridor = bool(corridor and proj_cor.lower() == corridor.lower() and corridor != "Gurugram Micro-Market")

        if plat is not None and plon is not None:
            d_km = round(haversine_km(lat, lon, plat, plon), 2)
        elif is_same_sector or is_same_village:
            d_km = 0.0
        else:
            continue

        # Include if within radius OR exact same sector / revenue village
        if d_km <= radius or is_same_sector or is_same_village:
            if is_same_sector or is_same_village:
                match_tier = "Same Sector / Locality"
                tier_rank = 0
            elif is_same_corridor:
                match_tier = "Same Corridor"
                tier_rank = 1
            else:
                match_tier = "Nearby Catchment"
                tier_rank = 2

            try:
                links = json.loads(links_raw) if links_raw else []
            except Exception:
                links = []

            comps.append({
                "project_id": proj_id,
                "project_name": proj_name,
                "builder": builder,
                "location": loc_txt,
                "sector": sec_clean,
                "corridor": proj_cor,
                "certificate_no": cert_no,
                "reg_year": reg_yr,
                "valid_upto": valid_upto,
                "status": status,
                "links": links,
                "lat": plat,
                "lon": plon,
                "distance_km": d_km,
                "locality_match": match_tier,
                "_tier_rank": tier_rank,
            })

    # Sort: Same Sector / Locality first, then closest distance, then newest launch year
    comps.sort(key=lambda x: (x["_tier_rank"], x["distance_km"], -(x["reg_year"] or 0)))
    same_sec_cnt = sum(1 for c in comps if c["_tier_rank"] == 0)
    same_cor_cnt = sum(1 for c in comps if c["_tier_rank"] == 1)
    for c in comps:
        c.pop("_tier_rank", None)

    active_comps = sum(1 for c in comps if c["status"] == "Active")
    lapsed_comps = sum(1 for c in comps if c["status"] == "Lapsed")
    lapsed_pct = round((lapsed_comps / len(comps) * 100.0), 1) if comps else 0.0

    year_counts: Dict[str, int] = {}
    builder_counts: Dict[str, int] = {}
    for c in comps:
        if c["reg_year"]:
            y = str(c["reg_year"])
            year_counts[y] = year_counts.get(y, 0) + 1
        if c["builder"]:
            b = c["builder"]
            builder_counts[b] = builder_counts.get(b, 0) + 1
    top_builders = sorted(
        [{"builder": k, "projects": v} for k, v in builder_counts.items()],
        key=lambda x: -x["projects"],
    )[:8]

    rrts_tod_flag = (
        f"Inside 1.5 km Namo Bharat RRTS Influence Zone ({min_rrts_km:.2f} km)"
        if min_rrts_km <= 1.5
        else f"Outside 1.5 km RRTS Zone (Nearest: {min_rrts_km:.2f} km)"
    )

    # Pure Regulatory & Development Feasibility Matrix (NO VALUATION / RLV)
    hbu_matrix = []
    for typ in bylaws_data.get("typologies", []):
        tname = typ["name"]
        min_acres = float(typ.get("min_area_acres", 1.0))
        gc_pct = float(typ.get("max_ground_coverage_pct", 35))
        base_far = float(typ.get("base_far", 175))
        max_far = float(typ.get("max_far_with_tdr", base_far))

        eligible = True
        reasons = []

        if area_acres < min_acres:
            eligible = False
            reasons.append(f"Plot ({area_acres:.2f} ac) < min {min_acres} ac")
        if "TOD - Intense" in tname and tod_tier != "Intense":
            eligible = False
            reasons.append(f"Metro corridor {min_metro_km:.2f} km away (>0.5 km)")
        elif "TOD - Transition" in tname and tod_tier not in ("Intense", "Transition"):
            eligible = False
            reasons.append(f"Outside 800 m Metro TOD band ({min_metro_km:.2f} km)")
        elif "Global City" in tname and not in_global_city_zone:
            eligible = False
            reasons.append("Outside Sectors 36-37B Global City zone")
        elif ("TOD" in tname or "Group Housing" in tname) and req.road_width_m < 18:
            reasons.append("Verify >=18m-24m sector approach road")

        status_lbl = "Eligible" if (eligible and not reasons) else ("Conditional" if eligible else "Ineligible")

        max_gc_sqft = area_sqft * (gc_pct / 100.0)
        base_far_sqft = area_sqft * (base_far / 100.0)
        max_far_sqft = area_sqft * (max_far / 100.0)

        hbu_matrix.append({
            "typology": tname,
            "eligibility": status_lbl,
            "reason": "; ".join(reasons) if reasons else "Meets area & spatial criteria (subject to FDP 2031 zoning & title check)",
            "min_area_acres": min_acres,
            "max_ground_coverage_pct": gc_pct,
            "base_far": base_far,
            "max_far_with_tdr": max_far,
            "max_gc_sqft": round(max_gc_sqft),
            "base_far_sqft": round(base_far_sqft),
            "max_far_sqft": round(max_far_sqft),
            "parking_norm": typ.get("parking_norm", ""),
            "notes": typ.get("notes", ""),
        })

    m_score = 40
    m_score += min(20, poi_summary["within_5km"].get("Hospital", 0) * 2)
    m_score += min(15, poi_summary["within_5km"].get("School", 0) * 2)
    m_score += min(15, poi_summary["within_5km"].get("Mall / Retail", 0) * 3)
    m_score += 10 if min_metro_km <= 0.8 else (7 if min_metro_km <= 2.5 else (4 if min_metro_km <= 5.0 else 0))
    if lapsed_pct > 30:
        m_score = max(25, m_score - 10)
    m_score = min(100, m_score)

    mp_cfg = overlay_cfg.get("master_plan", {})
    sampled_raster = _sample_raster_fdp_zone(mp_cfg, lat, lon) if not gis_hits["fdp_2031_landuse"] else None
    resolved_zone = (
        gis_hits["fdp_2031_landuse"]
        or (sampled_raster["zone_name"] if sampled_raster else None)
        or f"Near {nearest_sector} ({corridor} — inspect FDP 2031 overlay)"
    )

    eligible_typologies = [
        {
            "typology": row["typology"],
            "eligibility": row["eligibility"],
            "base_far": row["base_far"],
            "max_far_with_tdr": row["max_far_with_tdr"],
            "max_ground_coverage_pct": row["max_ground_coverage_pct"],
            "max_far_sqft": row["max_far_sqft"],
        }
        for row in hbu_matrix
        if row["eligibility"] != "Ineligible"
    ]

    mp_details = {
        "zone_name": resolved_zone,
        "detection_method": (
            "Vector Polygon Intersection (FDP 2031 GeoJSON)"
            if gis_hits["fdp_2031_landuse"]
            else (sampled_raster["method"] if sampled_raster else "Corridor / Sector Reference (Overlay Mode: " + str(mp_cfg.get("mode", "none")) + ")")
        ),
        "zone_notes": (
            sampled_raster["detail"]
            if sampled_raster
            else "Cross-check exact zone boundary, green belt/sector road reservation, and CLU status on notified FDP 2031."
        ),
        "overlay_mode": mp_cfg.get("mode", "none"),
        "source_label": mp_cfg.get("source_label", "DTCP Haryana Final Development Plan 2031"),
        "nearest_sector": nearest_sector,
        "corridor": corridor,
        "metro_tod_status": tod_metro_zone,
        "rrts_tod_status": rrts_tod_flag,
        "global_city_300_far": in_global_city_zone,
        "eligible_typologies": eligible_typologies,
    }

    return {
        "site": {
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "nearest_sector": nearest_sector,
            "nearest_sector_dist_km": round(nearest_sec_dist, 2),
            "corridor": corridor,
            "area_acres": round(area_acres, 3),
            "area_sqyd": round(area_sqyd, 1),
            "area_sqft": round(area_sqft, 1),
            "area_sqm": round(area_sqm, 1),
            "area_source": area_source,
            "road_width_m": req.road_width_m,
            "khasra_numbers": gis_hits["khasra_numbers"],
            "revenue_villages": gis_hits["revenue_villages"],
            "tehsils": gis_hits["tehsils"],
            "districts": gis_hits["districts"],
            "uq_ids": gis_hits["uq_ids"],
            "khasra_records": gis_hits.get("khasra_records", []),
        },
        "transit_tod": tod_info,
        "ownership": {
            "records": ownership_map,
            "cached_count": len(ownership_map),
            "gemini": _check_gemini_status(),
        },
        "regulatory_flags": {
            "fdp_2031_landuse": resolved_zone,
            "metro_tod_status": tod_metro_zone,
            "tod_tier": tod_tier,
            "nearest_metro_km": tod_info["effective_tod_km"],
            "nearest_operational_metro_name": tod_info["nearest_operational_station"]["name"],
            "nearest_operational_metro_km": tod_info["nearest_operational_station"]["distance_km"],
            "rrts_tod_status": rrts_tod_flag,
            "global_city_300_far": in_global_city_zone,
            "bylaw_authority": bylaws_data.get("authority", "DTCP Haryana"),
            "disclaimer": "Technical & Regulatory Desk Pre-Feasibility (Non-Valuation). Verify final FDP 2031 zoning, PLPA/Aravalli NCZ, approach road revenue rasta, and certified Jamabandi title prior to sanction.",
        },
        "master_plan_details": mp_details,
        "marketability": {
            "score": m_score,
            "radius_km": radius,
            "poi_summary": poi_summary,
            "catalysts": nearby_catalysts[:8],
        },
        "harera_supply": {
            "radius_km": radius,
            "total_projects": len(comps),
            "same_sector_count": same_sec_cnt,
            "same_corridor_count": same_cor_cnt,
            "active_projects": active_comps,
            "lapsed_projects": lapsed_comps,
            "lapsed_pct": lapsed_pct,
            "launch_timeline": dict(sorted(year_counts.items())),
            "top_builders": top_builders,
            "projects": comps[:160],
        },
        "hbu_matrix": hbu_matrix,
        "collector_pdfs": list_collector_pdfs(),
    }


@app.post("/api/feasibility/analyze")
def analyze_land_parcel(req: FeasibilityRequest):
    return JSONResponse(_compute_feasibility_payload(req))


@app.post("/api/feasibility/export-docx")
def export_feasibility_docx(req: FeasibilityRequest):
    """Generates and downloads a detailed DOCX Feasibility Report with embedded Satellite, Khasra & Master Plan plates."""
    analysis = _compute_feasibility_payload(req)
    overlay_cfg = load_overlay_config()
    plates = _render_report_map_plates(analysis, req.polygon_geojson, overlay_cfg, OVERLAYS_DIR, _query_khasras_bbox)
    docx_bytes = _build_feasibility_docx(analysis, plates)
    sec_slug = re.sub(r"[^A-Za-z0-9]+", "_", analysis["site"]["nearest_sector"]).strip("_") or "Gurugram"
    fname = f"Feasibility_Report_{sec_slug}_{datetime.now().strftime('%Y%m%d_%H%M')}.docx"
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ==================== LIVE UTTAR PRADESH BHUNAKSHA (ALL 75 DISTRICTS) ====================

@app.get("/api/up/districts")
def api_up_districts():
    try:
        return JSONResponse({"items": get_up_districts()})
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"UP BhuNaksha districts error: {e}")


@app.get("/api/up/tehsils")
def api_up_tehsils(district: str = Query(...)):
    try:
        return JSONResponse({"items": get_up_tehsils(district)})
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"UP BhuNaksha tehsils error: {e}")


@app.get("/api/up/villages")
def api_up_villages(district: str = Query(...), tehsil: str = Query(...)):
    try:
        return JSONResponse({"items": get_up_villages(district, tehsil)})
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"UP BhuNaksha villages error: {e}")


@app.get("/api/up/extent")
def api_up_village_extent(district: str = Query(...), tehsil: str = Query(...), village: str = Query(...)):
    try:
        return JSONResponse(get_up_village_extent(district, tehsil, village))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"UP BhuNaksha extent error: {e}")


@app.get("/api/up/wms-tile")
def api_up_wms_tile(
    gis_code: str = Query(...),
    bbox: str = Query(...),
    width: int = Query(256),
    height: int = Query(256),
):
    content, ctype = fetch_up_wms_tile(gis_code, bbox, width=width, height=height)
    return Response(content=content, media_type=ctype)


@app.get("/api/up/plot-at-xy")
def api_up_plot_at_xy(
    gis_code: str = Query(...),
    lat: float = Query(...),
    lon: float = Query(...),
    crs: str = Query(""),
):
    try:
        return JSONResponse(get_up_plot_at_latlon(gis_code, lat, lon, crs=crs))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"UP BhuNaksha plot lookup error: {e}")


@app.get("/api/up/plot-by-no")
def api_up_plot_by_no(
    gis_code: str = Query(...),
    plot_no: str = Query(...),
    crs: str = Query(""),
):
    try:
        return JSONResponse(get_up_plot_by_number(gis_code, plot_no, crs=crs))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"UP BhuNaksha plot search error: {e}")


class UpCalibrationRequest(BaseModel):
    gis_code: str
    dx_m: float = 0.0
    dy_m: float = 0.0
    preferred_mode: str = "tile_111_4326_s0"


@app.get("/api/up/calibration")
def api_up_get_calibration(gis_code: str = Query(...)):
    return JSONResponse(get_up_calibration(gis_code))


@app.post("/api/up/calibration")
def api_up_set_calibration(req: UpCalibrationRequest):
    return JSONResponse(set_up_calibration(req.gis_code, req.dx_m, req.dy_m, req.preferred_mode))

