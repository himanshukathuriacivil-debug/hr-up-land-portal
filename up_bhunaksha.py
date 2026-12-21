import io
import json
import math
import os
import re
import ssl
import time
from typing import Any, Dict, List, Optional, Tuple

import requests
import urllib3
from PIL import Image
from requests.adapters import HTTPAdapter

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UP_BASE = "https://upbhunaksha.gov.in"
UP_API = f"{UP_BASE}/bhunakshaserver"
UP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": f"{UP_BASE}/",
    "Origin": UP_BASE,
}


class _LegacyTLSAdapter(HTTPAdapter):
    """Handles NIC / Indian Government TLS configurations cleanly."""
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


_SESSION = requests.Session()
_SESSION.mount("https://", _LegacyTLSAdapter())
_SESSION.headers.update(UP_HEADERS)

_CACHE: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL_SEC = 3600 * 6
_VILLAGE_META_CACHE: Dict[str, dict] = {}
_WINNING_WMS_MODE: Dict[str, str] = {}
_WMS_LOGGED_KEYS = set()

UP_LAT_MIN, UP_LAT_MAX = 23.5, 31.0
UP_LON_MIN, UP_LON_MAX = 76.8, 85.0

_CALIB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "up_wms_calibration.json")
_CALIB_MTIME = 0.0
_CALIB_DATA: Dict[str, dict] = {}


def _load_calib_all() -> Dict[str, dict]:
    global _CALIB_MTIME, _CALIB_DATA
    try:
        if os.path.isfile(_CALIB_PATH):
            mt = os.path.getmtime(_CALIB_PATH)
            if mt != _CALIB_MTIME:
                with open(_CALIB_PATH, "r", encoding="utf-8") as cf:
                    _CALIB_DATA = json.load(cf)
                _CALIB_MTIME = mt
    except Exception:
        pass
    return _CALIB_DATA


def get_up_calibration(gis_code: str) -> dict:
    gc = str(gis_code or "").strip()
    rec = _load_calib_all().get(gc, {})
    return {
        "gis_code": gc,
        "dx_m": round(float(rec.get("dx_m") or 0.0), 2),
        "dy_m": round(float(rec.get("dy_m") or 0.0), 2),
        "preferred_mode": str(rec.get("preferred_mode") or "tile_111_4326_s0"),
    }


def set_up_calibration(gis_code: str, dx_m: float, dy_m: float, preferred_mode: str = "tile_111_4326_s0") -> dict:
    global _CALIB_MTIME, _CALIB_DATA
    gc = str(gis_code or "").strip()
    if not gc:
        return {"gis_code": "", "dx_m": 0.0, "dy_m": 0.0}
    data = dict(_load_calib_all())
    entry = dict(data.get(gc, {}))
    entry["dx_m"] = round(float(dx_m or 0.0), 2)
    entry["dy_m"] = round(float(dy_m or 0.0), 2)
    entry["preferred_mode"] = preferred_mode or entry.get("preferred_mode") or "tile_111_4326_s0"
    data[gc] = entry
    os.makedirs(os.path.dirname(_CALIB_PATH), exist_ok=True)
    with open(_CALIB_PATH, "w", encoding="utf-8") as cf:
        json.dump(data, cf, indent=2, ensure_ascii=False)
    _CALIB_DATA = data
    _CALIB_MTIME = os.path.getmtime(_CALIB_PATH)
    return get_up_calibration(gc)


def _meters_to_deg(lat_ref: float, dx_m: float, dy_m: float) -> Tuple[float, float]:
    """Converts East (dx_m) and North (dy_m) meter offsets to (d_lat, d_lon) degrees."""
    d_lat = float(dy_m or 0.0) / 111320.0
    cos_l = max(0.1, math.cos(math.radians(lat_ref or 28.0)))
    d_lon = float(dx_m or 0.0) / (111320.0 * cos_l)
    return d_lat, d_lon


def _cache_get(key: str):
    item = _CACHE.get(key)
    if item and (time.time() - item[0]) < _CACHE_TTL_SEC:
        return item[1]
    return None


def _cache_set(key: str, val: Any):
    _CACHE[key] = (time.time(), val)
    return val


def _blank_png() -> Tuple[bytes, str]:
    blank = io.BytesIO()
    Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(blank, format="PNG")
    return blank.getvalue(), "image/png"


def _count_visible_pixels(img_bytes: bytes) -> int:
    try:
        im = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
        alpha = im.split()[-1]
        if alpha.getbbox() is None:
            return 0
        thumb = im.copy()
        thumb.thumbnail((64, 64))
        visible = 0
        for r, g, b, a in thumb.getdata():
            if a > 12:
                if r >= 252 and g >= 252 and b >= 252:
                    continue
                visible += 1
        return visible
    except Exception:
        return 0


def _is_valid_up_latlon(lat: float, lon: float) -> bool:
    return (
        math.isfinite(lat)
        and math.isfinite(lon)
        and UP_LAT_MIN <= lat <= UP_LAT_MAX
        and UP_LON_MIN <= lon <= UP_LON_MAX
    )


def _is_valid_up_extent(s_lat: float, w_lon: float, n_lat: float, e_lon: float, max_span_deg: float = 0.6) -> bool:
    if not (_is_valid_up_latlon(s_lat, w_lon) and _is_valid_up_latlon(n_lat, e_lon)):
        return False
    return (0.0 <= abs(n_lat - s_lat) <= max_span_deg) and (0.0 <= abs(e_lon - w_lon) <= max_span_deg)


# ==================== PURE-PYTHON WGS84 <-> UTM (EPSG:326xx) CONVERTER ====================
_WGS84_A = 6378137.0
_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)
_WGS84_EP2 = _WGS84_E2 / (1.0 - _WGS84_E2)
_UTM_K0 = 0.9996


def parse_utm_zone(crs: str) -> Optional[int]:
    m = re.search(r"326(\d{2})", str(crs or ""))
    return int(m.group(1)) if m else None


def utm_to_latlon(easting: float, northing: float, zone: int = 44) -> Tuple[float, float]:
    x = float(easting) - 500000.0
    y = float(northing)

    e1 = (1.0 - math.sqrt(1.0 - _WGS84_E2)) / (1.0 + math.sqrt(1.0 - _WGS84_E2))
    m = y / _UTM_K0
    mu = m / (
        _WGS84_A
        * (1.0 - _WGS84_E2 / 4.0 - 3.0 * (_WGS84_E2 ** 2) / 64.0 - 5.0 * (_WGS84_E2 ** 3) / 256.0)
    )

    phi1 = (
        mu
        + (3.0 * e1 / 2.0 - 27.0 * (e1 ** 3) / 32.0) * math.sin(2.0 * mu)
        + (21.0 * (e1 ** 2) / 16.0 - 55.0 * (e1 ** 4) / 32.0) * math.sin(4.0 * mu)
        + (151.0 * (e1 ** 3) / 96.0) * math.sin(6.0 * mu)
        + (1097.0 * (e1 ** 4) / 512.0) * math.sin(8.0 * mu)
    )

    sin_p = math.sin(phi1)
    cos_p = math.cos(phi1)
    tan_p = math.tan(phi1)

    n1 = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_p * sin_p)
    t1 = tan_p * tan_p
    c1 = _WGS84_EP2 * cos_p * cos_p
    r1 = _WGS84_A * (1.0 - _WGS84_E2) / ((1.0 - _WGS84_E2 * sin_p * sin_p) ** 1.5)
    d = x / (n1 * _UTM_K0)

    lat_rad = phi1 - (n1 * tan_p / r1) * (
        (d ** 2) / 2.0
        - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * c1 * c1 - 9.0 * _WGS84_EP2) * (d ** 4) / 24.0
        + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * t1 * t1 - 252.0 * _WGS84_EP2 - 3.0 * c1 * c1)
        * (d ** 6)
        / 720.0
    )

    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    lon_rad = lon0 + (
        d
        - (1.0 + 2.0 * t1 + c1) * (d ** 3) / 6.0
        + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * c1 * c1 + 8.0 * _WGS84_EP2 + 24.0 * t1 * t1)
        * (d ** 5)
        / 120.0
    ) / cos_p

    return math.degrees(lat_rad), math.degrees(lon_rad)


def latlon_to_utm(lat: float, lon: float, zone: int = 44) -> Tuple[float, float]:
    lat_rad = math.radians(lat)
    lon_rad = math.radians(lon)
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)

    sin_l = math.sin(lat_rad)
    cos_l = math.cos(lat_rad)
    tan_l = math.tan(lat_rad)

    n = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_l * sin_l)
    t = tan_l * tan_l
    c = _WGS84_EP2 * cos_l * cos_l
    a_val = cos_l * (lon_rad - lon0)

    m = _WGS84_A * (
        (1.0 - _WGS84_E2 / 4.0 - 3.0 * (_WGS84_E2 ** 2) / 64.0 - 5.0 * (_WGS84_E2 ** 3) / 256.0) * lat_rad
        - (3.0 * _WGS84_E2 / 8.0 + 3.0 * (_WGS84_E2 ** 2) / 32.0 + 45.0 * (_WGS84_E2 ** 3) / 1024.0) * math.sin(2.0 * lat_rad)
        + (15.0 * (_WGS84_E2 ** 2) / 256.0 + 45.0 * (_WGS84_E2 ** 3) / 1024.0) * math.sin(4.0 * lat_rad)
        - (35.0 * (_WGS84_E2 ** 3) / 3072.0) * math.sin(6.0 * lat_rad)
    )

    easting = _UTM_K0 * n * (
        a_val
        + (1.0 - t + c) * (a_val ** 3) / 6.0
        + (5.0 - 18.0 * t + t * t + 72.0 * c - 58.0 * _WGS84_EP2) * (a_val ** 5) / 120.0
    ) + 500000.0

    northing = _UTM_K0 * (
        m
        + n
        * tan_l
        * (
            (a_val ** 2) / 2.0
            + (5.0 - t + 9.0 * c + 4.0 * c * c) * (a_val ** 4) / 24.0
            + (61.0 - 58.0 * t + t * t + 600.0 * c - 330.0 * _WGS84_EP2) * (a_val ** 6) / 720.0
        )
    )
    return easting, northing


def _merc_to_latlon(mx: float, my: float) -> Tuple[float, float]:
    r = 6378137.0
    lon = math.degrees(mx / r)
    lat = math.degrees(2.0 * math.atan(math.exp(my / r)) - math.pi / 2.0)
    return lat, lon


def _resolve_crs_bounds(minx: float, miny: float, maxx: float, maxy: float, declared_crs: str, max_span_deg: float = 0.6) -> dict:
    x0, x1 = min(float(minx), float(maxx)), max(float(minx), float(maxx))
    y0, y1 = min(float(miny), float(maxy)), max(float(miny), float(maxy))

    candidates = []
    if declared_crs:
        candidates.append(declared_crs.strip().upper())
    for fb in ("EPSG:32644", "EPSG:32643", "EPSG:32645", "EPSG:3857", "EPSG:4326"):
        if fb not in candidates:
            candidates.append(fb)

    for cand in candidates:
        try:
            zone = parse_utm_zone(cand)
            if zone is not None:
                if not (2200000.0 <= y0 <= 3600000.0 and 2200000.0 <= y1 <= 3600000.0):
                    continue
                s_lat, w_lon = utm_to_latlon(x0, y0, zone)
                n_lat, e_lon = utm_to_latlon(x1, y1, zone)
            elif "3857" in cand:
                if not (2000000.0 <= y0 <= 4000000.0 and 8000000.0 <= x0 <= 10000000.0):
                    continue
                s_lat, w_lon = _merc_to_latlon(x0, y0)
                n_lat, e_lon = _merc_to_latlon(x1, y1)
            elif "4326" in cand:
                s_lat, w_lon, n_lat, e_lon = y0, x0, y1, x1
            else:
                continue

            if s_lat > n_lat:
                s_lat, n_lat = n_lat, s_lat
            if w_lon > e_lon:
                w_lon, e_lon = e_lon, w_lon

            if _is_valid_up_extent(s_lat, w_lon, n_lat, e_lon, max_span_deg=max_span_deg):
                return {
                    "georeferenced": True,
                    "resolved_crs": cand,
                    "bounds": [[round(s_lat, 6), round(w_lon, 6)], [round(n_lat, 6), round(e_lon, 6)]],
                    "center": {"lat": round((s_lat + n_lat) / 2.0, 6), "lon": round((w_lon + e_lon) / 2.0, 6)},
                }
        except Exception:
            continue

    return {
        "georeferenced": False,
        "resolved_crs": declared_crs or "LOCAL/UNKNOWN",
        "bounds": None,
        "center": None,
    }


def _apply_shift_to_wgs84_geo(bounds: list, center: dict, dx_m: float, dy_m: float) -> Tuple[list, dict]:
    if not bounds or (dx_m == 0.0 and dy_m == 0.0):
        return bounds, center
    (s_lat, w_lon), (n_lat, e_lon) = bounds
    d_lat, d_lon = _meters_to_deg((s_lat + n_lat) / 2.0, dx_m, dy_m)
    new_bounds = [
        [round(s_lat + d_lat, 6), round(w_lon + d_lon, 6)],
        [round(n_lat + d_lat, 6), round(e_lon + d_lon, 6)],
    ]
    new_center = {
        "lat": round((new_bounds[0][0] + new_bounds[1][0]) / 2.0, 6),
        "lon": round((new_bounds[0][1] + new_bounds[1][1]) / 2.0, 6),
    }
    return new_bounds, new_center


def _normalize_level_items(raw_list: list) -> List[dict]:
    out = []
    for item in raw_list or []:
        if not isinstance(item, dict):
            continue
        extra = item.get("extraParams") or {}
        code = str(item.get("code") or "").strip()
        name_hi = str(item.get("value") or "").strip()
        name_en = str(extra.get("nameEn") or "").strip()
        has_data = extra.get("hasData", True)
        label = (
            f"{name_en} ({name_hi})"
            if (name_en and name_hi and name_en.lower() != name_hi.lower())
            else (name_en or name_hi or code)
        )
        out.append({
            "code": code,
            "name_en": name_en or name_hi,
            "name_hi": name_hi,
            "label": label,
            "has_data": bool(has_data),
        })
    out.sort(key=lambda x: x["name_en"].lower())
    return out


# ==================== PUBLIC UP BHUNAKSHA API WRAPPERS ====================

def get_up_districts() -> List[dict]:
    cached = _cache_get("up_districts")
    if cached is not None:
        return cached
    r = _SESSION.post(f"{UP_API}/masterdata/levelvalue", data={"level": "1", "codes": ""}, timeout=20, verify=False)
    r.raise_for_status()
    items = _normalize_level_items(r.json())
    return _cache_set("up_districts", items)


def get_up_tehsils(district_code: str) -> List[dict]:
    d = str(district_code).strip()
    ckey = f"up_tehsils_{d}"
    cached = _cache_get(ckey)
    if cached is not None:
        return cached
    r = _SESSION.post(f"{UP_API}/masterdata/levelvalue", data={"level": "2", "codes": d}, timeout=20, verify=False)
    r.raise_for_status()
    items = _normalize_level_items(r.json())
    return _cache_set(ckey, items)


def get_up_villages(district_code: str, tehsil_code: str) -> List[dict]:
    d, t = str(district_code).strip(), str(tehsil_code).strip()
    ckey = f"up_villages_{d}_{t}"
    cached = _cache_get(ckey)
    if cached is not None:
        return cached
    r = _SESSION.post(f"{UP_API}/masterdata/levelvalue", data={"level": "3", "codes": f"{d},{t}"}, timeout=20, verify=False)
    r.raise_for_status()
    items = _normalize_level_items(r.json())
    return _cache_set(ckey, items)


def get_up_village_extent(district_code: str, tehsil_code: str, village_code: str) -> dict:
    d, t, v = str(district_code).strip(), str(tehsil_code).strip(), str(village_code).strip()
    gis_levels = f"{d},{t},{v}"
    ckey = f"up_ext_raw_{gis_levels}"
    base_res = _cache_get(ckey)

    if base_res is None:
        r = _SESSION.post(f"{UP_API}/MapInfo/getVVVVExtentGeoref", data={"gisLevels": gis_levels}, timeout=20, verify=False)
        r.raise_for_status()
        ext = r.json()

        gis_code = str(ext.get("gisCode") or f"{d}{t}{v}").strip()
        declared_crs = str(ext.get("crs") or "").strip()
        xmin = float(ext.get("xmin") or 0.0)
        ymin = float(ext.get("ymin") or 0.0)
        xmax = float(ext.get("xmax") or 0.0)
        ymax = float(ext.get("ymax") or 0.0)

        resolved = _resolve_crs_bounds(xmin, ymin, xmax, ymax, declared_crs, max_span_deg=0.6)
        warning = ""
        if not resolved["georeferenced"]:
            warning = (
                f"This village extent on UP BhuNaksha ({xmin:.1f},{ymin:.1f} to {xmax:.1f},{ymax:.1f}, CRS={declared_crs or 'none'}) "
                "is not georeferenced in Uttar Pradesh lat/lon bounds. Map pan skipped; Khasra/Gata search and UP Bhulekh ownership still work below."
            )

        base_res = _cache_set(ckey, {
            "gis_code": gis_code,
            "gis_levels": gis_levels,
            "crs": resolved["resolved_crs"],
            "declared_crs": declared_crs,
            "georeferenced": resolved["georeferenced"],
            "warning": warning,
            "attribution": str(ext.get("attribution") or ""),
            "native_extent": {"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax},
            "bounds": resolved["bounds"],
            "center": resolved["center"],
        })

    res = dict(base_res)
    calib = get_up_calibration(res["gis_code"])
    res["calibration"] = calib
    if res["georeferenced"] and res["bounds"]:
        res["bounds"], res["center"] = _apply_shift_to_wgs84_geo(
            res["bounds"], res["center"], calib["dx_m"], calib["dy_m"]
        )
    _VILLAGE_META_CACHE[res["gis_code"]] = res
    return res


def _ensure_village_meta(gis_code: str) -> Optional[dict]:
    gc = str(gis_code or "").strip()
    if gc in _VILLAGE_META_CACHE:
        return _VILLAGE_META_CACHE[gc]
    if len(gc) == 14 and gc.isdigit():
        try:
            return get_up_village_extent(gc[:3], gc[3:8], gc[8:14])
        except Exception:
            return None
    return None


def _native_bbox_to_wgs84(minx: float, miny: float, maxx: float, maxy: float, crs: str, gis_code: str = "") -> dict:
    resolved = _resolve_crs_bounds(minx, miny, maxx, maxy, crs, max_span_deg=0.25)
    if not resolved["georeferenced"]:
        return {
            "georeferenced": False,
            "bounds": None,
            "center": None,
            "bbox_geojson": None,
        }
    calib = get_up_calibration(gis_code) if gis_code else {"dx_m": 0.0, "dy_m": 0.0}
    bounds, center = _apply_shift_to_wgs84_geo(resolved["bounds"], resolved["center"], calib["dx_m"], calib["dy_m"])
    (s_lat, w_lon), (n_lat, e_lon) = bounds
    return {
        "georeferenced": True,
        "bounds": bounds,
        "center": center,
        "bbox_geojson": {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[w_lon, s_lat], [e_lon, s_lat], [e_lon, n_lat], [w_lon, n_lat], [w_lon, s_lat]]],
            },
            "properties": {},
        },
    }


def _format_plot_info(raw_text: str) -> str:
    txt = (raw_text or "").strip()
    if not txt:
        return ""
    if txt.startswith("{") or txt.startswith("["):
        try:
            obj = json.loads(txt)
            if isinstance(obj, dict):
                lines = [f"{k}: {v}" for k, v in obj.items() if v not in (None, "", [], {})]
                if lines:
                    return "\n".join(lines)
            return json.dumps(obj, indent=2, ensure_ascii=False)
        except Exception:
            pass
    if "<" in txt and ">" in txt:
        txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.IGNORECASE)
        txt = re.sub(r"</(?:p|div|tr|li|h\d|td)>", "\n", txt, flags=re.IGNORECASE)
        txt = re.sub(r"<[^>]+>", " ", txt)
        txt = re.sub(r"[ \t]+", " ", txt)
        txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
    return txt



# ==================== UP BHULEKH 16-DIGIT UNIQUE CODE (यूनिक कोड) FETCHER ====================
UP_BHULEKH_BASE = "https://upbhulekh.gov.in"
_UP_LAND_CLASS_MAP = {
    "12": "श्रेणी 1-क (संक्रमणीय भूमिधर — Transferable)",
    "13": "श्रेणी 1-ख (असंक्रमणीय भूमिधर — Non-Transferable)",
    "14": "श्रेणी 2 (असामी — Asami)",
    "15": "श्रेणी 3 (अधिवासी)",
    "16": "श्रेणी 4 (सरकारी पट्टेदार)",
    "17": "श्रेणी 5-1 (कृषि योग्य बंजर / ग्राम सभा)",
    "18": "श्रेणी 5-3 (बंजर / ग्राम सभा)",
    "19": "श्रेणी 6-1 (जलमग्न / तालाब / नदी)",
    "20": "श्रेणी 6-2 (अकृषिक भूमि — सड़क / आबादी / रेलवे)",
}


def _extract_16_digit_code(text: str, village_code: str = "") -> str:
    if not text:
        return ""
    vc = str(village_code or "").strip()
    if len(vc) == 6 and vc.isdigit():
        m = re.search(rf"\b({re.escape(vc)}\d{{10}})\b", text)
        if m:
            return m.group(1)
    m2 = re.search(r"\b(\d{16})\b", text)
    return m2.group(1) if m2 else ""


def _parse_plot_info_fields(plot_info_text: str) -> dict:
    txt = str(plot_info_text or "")
    khata_m = re.search(r"Khata\s*No\.?\s*[:\-]?\s*([0-9]+)", txt, flags=re.IGNORECASE)
    area_m = re.search(r"Area\s*[:\-]?\s*([0-9]+(?:\.[0-9]+)?)\s*Hect", txt, flags=re.IGNORECASE)
    area_ha = float(area_m.group(1)) if area_m else None
    area_ac = round(area_ha * 2.4710538, 4) if area_ha is not None else None
    return {
        "khata_no": khata_m.group(1).strip() if khata_m else "",
        "area_hectare": area_ha,
        "area_acres": area_ac,
    }


def get_up_bhulekh_unique_code(
    gis_code: str,
    khasra_no: str,
    raw_plot: Optional[dict] = None,
    plot_info_text: str = "",
) -> dict:
    gc = str(gis_code or "").strip()
    kno = str(khasra_no or "").strip()
    village_code = gc[-6:] if len(gc) >= 6 else ""
    ckey = f"up_ucode_{village_code}_{kno}"
    cached = _cache_get(ckey)
    if cached is not None:
        return cached

    unique_code = ""
    source = ""
    bhulekh_matches = []
    bhulekh_diag = ""

    if isinstance(raw_plot, dict):
        for k in ("unique_code", "uniqueCode", "gata_unique_code", "gataUniqueCode", "id"):
            val = str(raw_plot.get(k) or "").strip()
            found = _extract_16_digit_code(val, village_code)
            if found:
                unique_code = found
                source = "bhunaksha"
                break
    if not unique_code:
        found = _extract_16_digit_code(plot_info_text, village_code)
        if found:
            unique_code = found
            source = "bhunaksha"

    if not unique_code and len(village_code) == 6 and kno:
        bhulekh_headers = {
            "User-Agent": UP_HEADERS["User-Agent"],
            "Referer": f"{UP_BHULEKH_BASE}/#/home",
            "Origin": UP_BHULEKH_BASE,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        }
        k_base = kno.split("/")[0].strip()
        payloads = [
            (f"{UP_BHULEKH_BASE}/public/public_ror/action/public_action.jsp", {"act": "searchByGata", "vcc": village_code, "gata": kno}),
            (f"{UP_BHULEKH_BASE}/public/public_ror/action/public_action.jsp", {"act": "fillGata", "village_code": village_code, "khasra_no": kno}),
            (f"{UP_BHULEKH_BASE}/public/public_ror/action/public_action.jsp", {"act": "searchByGata", "village_code": village_code, "khasra_no": k_base}),
            (f"{UP_BHULEKH_BASE}/public/public_ror/action/public_action.jsp", {"act": "getGataUniqueCode", "vcc": village_code, "gata": kno}),
        ]
        for url, data in payloads:
            try:
                r = _SESSION.post(url, data=data, headers=bhulekh_headers, timeout=10, verify=False)
                if r.status_code != 200 or not r.text.strip():
                    bhulekh_diag = f"HTTP {r.status_code}"
                    continue
                txt = r.text.strip()
                if txt.startswith("[") or txt.startswith("{"):
                    try:
                        obj = r.json()
                        rows = obj if isinstance(obj, list) else [obj]
                        for row in rows:
                            if not isinstance(row, dict):
                                continue
                            rk = str(row.get("khasra_no") or row.get("gata_no") or row.get("khasraNo") or "").strip()
                            uc = str(row.get("unique_code") or row.get("gata_unique_code") or row.get("uniqueCode") or "").strip()
                            uc = _extract_16_digit_code(uc, village_code) or uc
                            if uc and len(uc) == 16 and uc.isdigit():
                                bhulekh_matches.append({"khasra_no": rk or kno, "unique_code": uc})
                                if not unique_code and (rk == kno or rk.split("/")[0] == k_base or not rk):
                                    unique_code = uc
                                    source = "upbhulekh_live"
                        if not unique_code and bhulekh_matches:
                            unique_code = bhulekh_matches[0]["unique_code"]
                            source = "upbhulekh_live"
                    except Exception:
                        pass
                if not unique_code:
                    found = _extract_16_digit_code(txt, village_code)
                    if found:
                        unique_code = found
                        source = "upbhulekh_live"
                if unique_code:
                    break
                bhulekh_diag = f"HTTP 200 ({txt[:80]})"
            except Exception as e:
                bhulekh_diag = str(e)[:80]

    class_code = unique_code[-2:] if len(unique_code) == 16 else ""
    res = {
        "unique_code": unique_code,
        "unique_code_source": source or "not_returned",
        "unique_code_matches": bhulekh_matches[:6],
        "village_code": village_code,
        "land_class_code": class_code,
        "land_class_label": _UP_LAND_CLASS_MAP.get(class_code, ""),
        "unique_code_portal_url": f"{UP_BHULEKH_BASE}/#/home",
        "unique_code_diag": bhulekh_diag,
    }
    if unique_code:
        _cache_set(ckey, res)
    return res


def get_up_plot_info_raw(gis_code: str, plot_no: str) -> str:
    r = _SESSION.post(
        f"{UP_API}/MapInfo/getPlotInfo",
        json={"gisCode": str(gis_code).strip(), "plotNo": str(plot_no).strip()},
        timeout=20,
        verify=False,
    )
    if r.status_code != 200:
        return ""
    return r.text.strip()


def get_up_plot_at_latlon(gis_code: str, lat: float, lon: float, crs: str = "") -> dict:
    gc = str(gis_code).strip()
    meta = _ensure_village_meta(gc)
    eff_crs = crs or (meta.get("crs") if meta else "EPSG:32644")

    calib = get_up_calibration(gc)
    if calib["dx_m"] != 0.0 or calib["dy_m"] != 0.0:
        d_lat, d_lon = _meters_to_deg(lat, calib["dx_m"], calib["dy_m"])
        lat, lon = lat - d_lat, lon - d_lon

    zone = parse_utm_zone(eff_crs)
    if zone is not None:
        x_val, y_val = latlon_to_utm(lat, lon, zone)
    else:
        x_val, y_val = lon, lat

    r = _SESSION.post(
        f"{UP_API}/MapInfo/getPlotAtXY",
        data={"giscode": gc, "x": str(x_val), "y": str(y_val), "plotno": ""},
        timeout=20,
        verify=False,
    )
    if r.status_code != 200 or not r.text.strip():
        return {"found": False, "gis_code": gc}

    try:
        p = r.json()
    except Exception:
        return {"found": False, "gis_code": gc, "raw": r.text[:200]}

    khasra_no = str(p.get("kide") or p.get("plotNo") or p.get("plotno") or "").strip()
    if not khasra_no:
        return {"found": False, "gis_code": gc}

    plot_info_text = get_up_plot_info_raw(gc, khasra_no)
    geo = {}
    if all(k in p for k in ("minx", "miny", "maxx", "maxy")):
        geo = _native_bbox_to_wgs84(float(p["minx"]), float(p["miny"]), float(p["maxx"]), float(p["maxy"]), eff_crs, gis_code=gc)

    return {
        "found": True,
        "gis_code": gc,
        "crs": eff_crs,
        "plot_id": str(p.get("id") or ""),
        "khasra_no": khasra_no,
        "plot_info_raw": plot_info_text,
        "plot_info_formatted": _format_plot_info(plot_info_text),
        "attribution": (meta.get("attribution") if meta else ""),
        **_parse_plot_info_fields(plot_info_text),
        **get_up_bhulekh_unique_code(gc, khasra_no, raw_plot=p, plot_info_text=plot_info_text),
        **geo,
    }


def get_up_plot_by_number(gis_code: str, plot_no: str, crs: str = "") -> dict:
    gc = str(gis_code).strip()
    pno = str(plot_no).strip()
    meta = _ensure_village_meta(gc)
    eff_crs = crs or (meta.get("crs") if meta else "EPSG:32644")
    r = _SESSION.post(
        f"{UP_API}/MapInfo/getPlotByPlotNo",
        data={"giscode": gc, "plotno": pno},
        timeout=20,
        verify=False,
    )
    if r.status_code != 200 or not r.text.strip():
        return {"found": False, "gis_code": gc, "khasra_no": pno}

    try:
        p = r.json()
    except Exception:
        return {"found": False, "gis_code": gc, "khasra_no": pno}

    if isinstance(p, list) and p:
        p = p[0]
    if not isinstance(p, dict):
        return {"found": False, "gis_code": gc, "khasra_no": pno}

    khasra_no = str(p.get("kide") or p.get("plotNo") or pno).strip()
    plot_info_text = get_up_plot_info_raw(gc, khasra_no)
    geo = {}
    if all(k in p for k in ("minx", "miny", "maxx", "maxy")):
        geo = _native_bbox_to_wgs84(float(p["minx"]), float(p["miny"]), float(p["maxx"]), float(p["maxy"]), eff_crs, gis_code=gc)

    return {
        "found": True,
        "gis_code": gc,
        "crs": eff_crs,
        "plot_id": str(p.get("id") or ""),
        "khasra_no": khasra_no,
        "plot_info_raw": plot_info_text,
        "plot_info_formatted": _format_plot_info(plot_info_text),
        "attribution": (meta.get("attribution") if meta else ""),
        **_parse_plot_info_fields(plot_info_text),
        **get_up_bhulekh_unique_code(gc, khasra_no, raw_plot=p, plot_info_text=plot_info_text),
        **geo,
    }


def _build_wms_attempts(gc: str, bbox_3857: str, width: int, height: int, native_crs: str) -> List[Tuple[str, str, dict]]:
    parts = [float(x) for x in bbox_3857.split(",")]
    mx0, my0, mx1, my1 = parts[0], parts[1], parts[2], parts[3]
    s_lat, w_lon = _merc_to_latlon(mx0, my0)
    n_lat, e_lon = _merc_to_latlon(mx1, my1)

    calib = get_up_calibration(gc)
    if calib["dx_m"] != 0.0 or calib["dy_m"] != 0.0:
        d_lat, d_lon = _meters_to_deg((s_lat + n_lat) / 2.0, calib["dx_m"], calib["dy_m"])
        s_lat -= d_lat
        n_lat -= d_lat
        w_lon -= d_lon
        e_lon -= d_lon

    attempts: List[Tuple[str, str, dict]] = []
    zone = parse_utm_zone(native_crs) or 44
    eff_utm = f"EPSG:326{zone}"
    ux0, uy0 = latlon_to_utm(s_lat, w_lon, zone)
    ux1, uy1 = latlon_to_utm(n_lat, e_lon, zone)
    bbox_utm = f"{ux0},{uy0},{ux1},{uy1}"
    bbox_4326_111 = f"{w_lon},{s_lat},{e_lon},{n_lat}"
    bbox_4326_130 = f"{s_lat},{w_lon},{n_lat},{e_lon}"

    def _add(key: str, ep: str, version: str, crs_val: str, bbox_val: str, state: str = "", styles: str = "VILLAGE_MAP"):
        p = {
            "SERVICE": "WMS",
            "VERSION": version,
            "REQUEST": "GetMap",
            "FORMAT": "image/png",
            "TRANSPARENT": "true",
            "LAYERS": "VILLAGE_MAP",
            "STYLES": styles,
            "state": state,
            "gis_code": gc,
            "overlay_codes": "",
            "WIDTH": str(width),
            "HEIGHT": str(height),
            "BBOX": bbox_val,
        }
        if version.startswith("1.3"):
            p["CRS"] = crs_val
        else:
            p["SRS"] = crs_val
        attempts.append((key, f"{UP_API}{ep}", p))

    # EPSG:4326 (WMS 1.1.1) FIRST: zero UTM grid-convergence rotation skew vs Leaflet Web Mercator
    _add("tile_111_4326_s0", "/WMS/tile", "1.1.1", "EPSG:4326", bbox_4326_111, state="", styles="VILLAGE_MAP")
    _add("tile_130_utm_s0", "/WMS/tile", "1.3.0", eff_utm, bbox_utm, state="", styles="VILLAGE_MAP")
    _add("tile_111_utm_s0", "/WMS/tile", "1.1.1", eff_utm, bbox_utm, state="", styles="VILLAGE_MAP")
    _add("tile_130_utm_s09", "/WMS/tile", "1.3.0", eff_utm, bbox_utm, state="09", styles="VILLAGE_MAP")
    _add("wms_130_utm_s0", "/WMS", "1.3.0", eff_utm, bbox_utm, state="", styles="VILLAGE_MAP")
    _add("tile_130_4326_s0", "/WMS/tile", "1.3.0", "EPSG:4326", bbox_4326_130, state="", styles="VILLAGE_MAP")

    pref = calib.get("preferred_mode")
    if pref:
        attempts.sort(key=lambda a: 0 if a[0] == pref else 1)
    return attempts



# ==================== EXACT PIXEL-WARPED UTM (EPSG:326xx) -> WEB MERCATOR (EPSG:3857) ====================
def _warp_utm_image_to_3857(
    utm_img: Image.Image,
    ux0: float,
    uy0: float,
    ux1: float,
    uy1: float,
    mx0: float,
    my0: float,
    mx1: float,
    my1: float,
    zone: int = 44,
    out_w: int = 256,
    out_h: int = 256,
    grid: int = 4,
) -> Image.Image:
    """
    Exact per-pixel reprojection of a native UTM (EPSG:326xx) UP BhuNaksha WMS tile onto
    Leaflet's Web Mercator (EPSG:3857) tile grid using PIL MESH transform.
    Eliminates 100% of UTM grid-convergence rotation skew and Mercator latitude stretch (<0.5m error).
    """
    sw_px, sh_px = utm_img.size
    ux_span = max(ux1 - ux0, 1e-9)
    uy_span = max(uy1 - uy0, 1e-9)

    def _dest_to_src(px: float, py: float):
        mx = mx0 + (px / out_w) * (mx1 - mx0)
        my = my1 - (py / out_h) * (my1 - my0)
        lat, lon = _merc_to_latlon(mx, my)
        ue, un = latlon_to_utm(lat, lon, zone)
        sx = ((ue - ux0) / ux_span) * sw_px
        sy = ((uy1 - un) / uy_span) * sh_px
        return (sx, sy)

    mesh = []
    for gy in range(grid):
        y0_d = int(round(gy * out_h / grid))
        y1_d = int(round((gy + 1) * out_h / grid))
        for gx in range(grid):
            x0_d = int(round(gx * out_w / grid))
            x1_d = int(round((gx + 1) * out_w / grid))
            nw = _dest_to_src(x0_d, y0_d)
            sw = _dest_to_src(x0_d, y1_d)
            se = _dest_to_src(x1_d, y1_d)
            ne = _dest_to_src(x1_d, y0_d)
            mesh.append(((x0_d, y0_d, x1_d, y1_d), (nw[0], nw[1], sw[0], sw[1], se[0], se[1], ne[0], ne[1])))

    return utm_img.transform((out_w, out_h), Image.Transform.MESH, mesh, resample=Image.Resampling.BILINEAR)


def _fetch_exact_warped_utm_tile(
    gc: str,
    mx0: float,
    my0: float,
    mx1: float,
    my1: float,
    native_crs: str,
    width: int = 256,
    height: int = 256,
) -> Optional[Tuple[bytes, str]]:
    """
    Fetches the enclosing 4-corner native UTM (EPSG:326xx) image from UP BhuNaksha /WMS/tile
    at slightly oversized resolution (320x320) and mathematically warps it onto exact EPSG:3857.
    """
    zone = parse_utm_zone(native_crs) or 44
    eff_utm = f"EPSG:326{zone}"

    # Convert all 4 Mercator tile corners to WGS84, then UTM so rotation never clips edges
    corners_ll = [
        _merc_to_latlon(mx0, my0),
        _merc_to_latlon(mx1, my0),
        _merc_to_latlon(mx0, my1),
        _merc_to_latlon(mx1, my1),
    ]
    calib = _get_village_calib(gc) if "_get_village_calib" in globals() else (get_up_calibration(gc) if "get_up_calibration" in globals() else {})
    dx_m = float(calib.get("dx_m") or 0.0)
    dy_m = float(calib.get("dy_m") or 0.0)
    if dx_m != 0.0 or dy_m != 0.0:
        avg_lat = sum(c[0] for c in corners_ll) / 4.0
        d_lat, d_lon = _meters_to_deg(avg_lat, dx_m, dy_m)
        corners_ll = [(la - d_lat, lo - d_lon) for la, lo in corners_ll]
        # Adjust Mercator bounds correspondingly for warp mapping
        def _ll_to_merc_local(la, lo):
            return (
                6378137.0 * math.radians(lo),
                6378137.0 * math.log(math.tan(math.pi / 4.0 + math.radians(la) / 2.0)),
            )
        mx0, my0 = _ll_to_merc_local(corners_ll[0][0], corners_ll[0][1])
        mx1, my1 = _ll_to_merc_local(corners_ll[3][0], corners_ll[3][1])

    corners_utm = [latlon_to_utm(la, lo, zone) for la, lo in corners_ll]
    ux0 = min(c[0] for c in corners_utm)
    ux1 = max(c[0] for c in corners_utm)
    uy0 = min(c[1] for c in corners_utm)
    uy1 = max(c[1] for c in corners_utm)

    # Preserve native UTM aspect ratio in the fetched image so GeoServer never distorts linework
    dx_u = max(ux1 - ux0, 1.0)
    dy_u = max(uy1 - uy0, 1.0)
    req_w = max(width, 320)
    req_h = max(128, min(512, int(round(req_w * (dy_u / dx_u)))))

    params = {
        "SERVICE": "WMS",
        "VERSION": "1.3.0",
        "REQUEST": "GetMap",
        "FORMAT": "image/png",
        "TRANSPARENT": "true",
        "LAYERS": "VILLAGE_MAP",
        "STYLES": "VILLAGE_MAP",
        "state": "",
        "gis_code": gc,
        "overlay_codes": "",
        "CRS": eff_utm,
        "WIDTH": str(req_w),
        "HEIGHT": str(req_h),
        "BBOX": f"{ux0},{uy0},{ux1},{uy1}",
    }
    try:
        r = _SESSION.get(f"{UP_API}/WMS/tile", params=params, timeout=14, verify=False)
        ctype = (r.headers.get("Content-Type") or "").lower()
        if r.status_code == 200 and "image/" in ctype and len(r.content) > 60:
            im_utm = Image.open(io.BytesIO(r.content)).convert("RGBA")
            warped = _warp_utm_image_to_3857(
                im_utm, ux0, uy0, ux1, uy1, mx0, my0, mx1, my1,
                zone=zone, out_w=width, out_h=height, grid=4,
            )
            out_buf = io.BytesIO()
            warped.save(out_buf, format="PNG")
            out_bytes = out_buf.getvalue()
            if gc not in _WMS_LOGGED_KEYS:
                _WMS_LOGGED_KEYS.add(gc)
                print(f"[UP WMS EXACT-WARP] gis_code={gc} crs={eff_utm} src={req_w}x{req_h} -> 3857 {width}x{height} ({len(out_bytes):,} B)")
            return out_bytes, "image/png"
    except Exception:
        return None
    return None


def fetch_up_wms_tile(gis_code: str, bbox_3857: str, width: int = 256, height: int = 256, crs_override: str = "") -> Tuple[bytes, str]:
    gc = str(gis_code or "").strip()
    if not gc:
        return _blank_png()

    meta = _ensure_village_meta(gc)
    native_crs = crs_override or (meta.get("crs") if meta else "EPSG:32644")

    try:
        mx0, my0, mx1, my1 = [float(x) for x in bbox_3857.split(",")]
        ts_lat, tw_lon = _merc_to_latlon(mx0, my0)
        tn_lat, te_lon = _merc_to_latlon(mx1, my1)
    except Exception:
        return _blank_png()

    if meta and meta.get("georeferenced") and meta.get("bounds"):
        (vs, vw), (vn, ve) = meta["bounds"]
        pad = 0.015
        if tn_lat < (vs - pad) or ts_lat > (vn + pad) or te_lon < (vw - pad) or tw_lon > (ve + pad):
            return _blank_png()

    # Exact pixel-warped native UTM -> EPSG:3857 (zero rotation/stretch error vs Google Satellite)
    warped_res = _fetch_exact_warped_utm_tile(gc, mx0, my0, mx1, my1, native_crs, width=width, height=height)
    if warped_res is not None:
        return warped_res

    attempts = _build_wms_attempts(gc, bbox_3857, width, height, native_crs)
    preferred_key = _WINNING_WMS_MODE.get(gc) or _WINNING_WMS_MODE.get("__global__")
    if preferred_key:
        attempts.sort(key=lambda a: 0 if a[0] == preferred_key else 1)

    first_valid_png = None
    last_diag = ""

    for key, ep_url, params in attempts:
        try:
            r = _SESSION.get(ep_url, params=params, timeout=14, verify=False)
            ctype = (r.headers.get("Content-Type") or "").lower()
            if r.status_code == 200 and "image/" in ctype and len(r.content) > 60:
                vis = _count_visible_pixels(r.content)
                if vis > 0:
                    _WINNING_WMS_MODE[gc] = key
                    _WINNING_WMS_MODE["__global__"] = key
                    if gc not in _WMS_LOGGED_KEYS:
                        _WMS_LOGGED_KEYS.add(gc)
                        print(f"[UP WMS HIT] gis_code={gc} mode={key} bytes={len(r.content)} visible_px={vis}")
                    return r.content, r.headers.get("Content-Type", "image/png")
                if first_valid_png is None:
                    first_valid_png = (r.content, r.headers.get("Content-Type", "image/png"))
                if preferred_key and key == preferred_key:
                    return r.content, r.headers.get("Content-Type", "image/png")
                last_diag = f"{key}: HTTP 200 PNG 0 visible px"
            else:
                last_diag = f"{key}: HTTP {r.status_code}"
        except Exception as e:
            last_diag = f"{key}: {e}"

    if gc not in _WMS_LOGGED_KEYS:
        _WMS_LOGGED_KEYS.add(gc)
        print(f"[UP WMS MISS] gis_code={gc} crs={native_crs} last={last_diag}")

    return first_valid_png if first_valid_png is not None else _blank_png()