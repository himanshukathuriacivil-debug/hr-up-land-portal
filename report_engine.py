import io
import math
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException
from PIL import Image, ImageDraw
from shapely.geometry import LineString, Point, shape

EARTH_R = 6378137.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _ll_to_merc(lat: float, lon: float):
    x = EARTH_R * math.radians(lon)
    y = EARTH_R * math.log(math.tan(math.pi / 4.0 + math.radians(lat) / 2.0))
    return x, y


def _merc_to_ll(mx: float, my: float):
    lon = math.degrees(mx / EARTH_R)
    lat = math.degrees(2.0 * math.atan(math.exp(my / EARTH_R)) - math.pi / 2.0)
    return lat, lon


# ==================== AUTHORITATIVE GURUGRAM METRO NETWORK (FOR EXACT TOD MATH) ====================
# Haryana TOD Policy (2016 / 2026): Intense TOD = 0-500m from Metro Corridor RoW, Transition TOD = 500-800m.
GURGAON_METRO_STATIONS: List[Dict[str, Any]] = [
    # --- Operational DMRC Yellow Line (Gurugram Stretch) ---
    {"name": "Millennium City Centre (HUDA City Centre)", "line": "DMRC Yellow Line", "status": "Operational", "lat": 28.4593, "lon": 77.0724},
    {"name": "IFFCO Chowk Metro", "line": "DMRC Yellow Line", "status": "Operational", "lat": 28.4753, "lon": 77.0718},
    {"name": "MG Road Metro", "line": "DMRC Yellow Line", "status": "Operational", "lat": 28.4796, "lon": 77.0803},
    {"name": "Sikanderpur Metro (Interchange)", "line": "DMRC Yellow Line / Rapid Metro", "status": "Operational", "lat": 28.4818, "lon": 77.0924},
    {"name": "Guru Dronacharya Metro", "line": "DMRC Yellow Line", "status": "Operational", "lat": 28.4820, "lon": 77.1023},

    # --- Operational Rapid Metro Gurgaon (Golf Course Road + Cyber City Loop) ---
    {"name": "Sector 55-56 Rapid Metro", "line": "Rapid Metro (Golf Course Rd)", "status": "Operational", "lat": 28.4237, "lon": 77.1049},
    {"name": "Sector 54 Chowk Rapid Metro", "line": "Rapid Metro (Golf Course Rd)", "status": "Operational", "lat": 28.4401, "lon": 77.1050},
    {"name": "Sector 53-54 Rapid Metro", "line": "Rapid Metro (Golf Course Rd)", "status": "Operational", "lat": 28.4488, "lon": 77.1050},
    {"name": "Sector 42-43 Rapid Metro", "line": "Rapid Metro (Golf Course Rd)", "status": "Operational", "lat": 28.4573, "lon": 77.0972},
    {"name": "DLF Phase 1 Rapid Metro", "line": "Rapid Metro (Golf Course Rd)", "status": "Operational", "lat": 28.4701, "lon": 77.0942},
    {"name": "DLF Phase 2 Rapid Metro", "line": "Rapid Metro (Cyber City Loop)", "status": "Operational", "lat": 28.4885, "lon": 77.0888},
    {"name": "Belvedere Towers Rapid Metro", "line": "Rapid Metro (Cyber City Loop)", "status": "Operational", "lat": 28.4963, "lon": 77.0933},
    {"name": "Cyber City (IndusInd Bank) Rapid Metro", "line": "Rapid Metro (Cyber City Loop)", "status": "Operational", "lat": 28.4959, "lon": 77.0888},
    {"name": "Moulsari Avenue Rapid Metro", "line": "Rapid Metro (Cyber City Loop)", "status": "Operational", "lat": 28.5015, "lon": 77.0929},
    {"name": "DLF Phase 3 Rapid Metro", "line": "Rapid Metro (Cyber City Loop)", "status": "Operational", "lat": 28.4937, "lon": 77.0972},

    # --- Approved / Under-Construction GMRL Gurugram Metro (28.5 km, 27 Stations, MCC-Cyber City) ---
    {"name": "Sector 45 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4465, "lon": 77.0672},
    {"name": "Cyber Park (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4426, "lon": 77.0585},
    {"name": "Sector 47 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4310, "lon": 77.0490},
    {"name": "Subhash Chowk (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4287, "lon": 77.0368},
    {"name": "Sector 48 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4190, "lon": 77.0365},
    {"name": "Sector 72A (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4140, "lon": 77.0240},
    {"name": "Hero Honda Chowk (GMRL Interchange)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4357, "lon": 77.0074},
    {"name": "Udyog Vihar Phase 6 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4368, "lon": 76.9990},
    {"name": "Sector 10 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4450, "lon": 77.0055},
    {"name": "Sector 37 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4495, "lon": 76.9960},
    {"name": "Basai Village (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4620, "lon": 76.9950},
    {"name": "Sector 101 Dwarka Expy Spur (GMRL)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4695, "lon": 76.9825},
    {"name": "Sector 9 (GMRL Phase 1)", "line": "GMRL Gurugram Metro", "status": "Under Construction", "lat": 28.4685, "lon": 77.0035},
    {"name": "Sector 7 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4715, "lon": 77.0125},
    {"name": "Sector 4 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4765, "lon": 77.0110},
    {"name": "Sector 5 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4815, "lon": 77.0185},
    {"name": "Ashok Vihar (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4890, "lon": 77.0205},
    {"name": "Sector 3 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4970, "lon": 77.0210},
    {"name": "Bajghera Road (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.5060, "lon": 77.0250},
    {"name": "Palam Vihar Extension (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.5110, "lon": 77.0360},
    {"name": "Palam Vihar (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.5100, "lon": 77.0445},
    {"name": "Sector 23A (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.5070, "lon": 77.0535},
    {"name": "Sector 22 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.5050, "lon": 77.0650},
    {"name": "Udyog Vihar Phase 4 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4995, "lon": 77.0760},
    {"name": "Udyog Vihar Phase 5 (GMRL Phase 2)", "line": "GMRL Gurugram Metro", "status": "Approved / Tendered", "lat": 28.4970, "lon": 77.0835},
]

# Corridor polylines (lat, lon) so TOD 500m / 800m is measured accurately from the Metro RoW
GURGAON_METRO_CORRIDORS: List[Dict[str, Any]] = [
    {
        "name": "DMRC Yellow Line (Gurugram)",
        "status": "Operational",
        "coords": [(28.4593, 77.0724), (28.4753, 77.0718), (28.4796, 77.0803), (28.4818, 77.0924), (28.4820, 77.1023)],
    },
    {
        "name": "Rapid Metro Golf Course Road",
        "status": "Operational",
        "coords": [
            (28.4237, 77.1049), (28.4401, 77.1050), (28.4488, 77.1050),
            (28.4573, 77.0972), (28.4701, 77.0942), (28.4818, 77.0924),
        ],
    },
    {
        "name": "Rapid Metro Cyber City Loop",
        "status": "Operational",
        "coords": [
            (28.4818, 77.0924), (28.4885, 77.0888), (28.4959, 77.0888),
            (28.5015, 77.0929), (28.4963, 77.0933), (28.4937, 77.0972), (28.4818, 77.0924),
        ],
    },
    {
        "name": "GMRL Gurugram Metro Phase 1 (MCC - Sector 9)",
        "status": "Under Construction",
        "coords": [
            (28.4593, 77.0724), (28.4465, 77.0672), (28.4426, 77.0585), (28.4310, 77.0490),
            (28.4287, 77.0368), (28.4190, 77.0365), (28.4140, 77.0240), (28.4357, 77.0074),
            (28.4368, 76.9990), (28.4450, 77.0055), (28.4495, 76.9960), (28.4620, 76.9950),
            (28.4685, 77.0035),
        ],
    },
    {
        "name": "GMRL Dwarka Expressway Spur (Basai - Sec 101)",
        "status": "Under Construction",
        "coords": [(28.4620, 76.9950), (28.4695, 76.9825)],
    },
    {
        "name": "GMRL Gurugram Metro Phase 2 (Sector 9 - Cyber City)",
        "status": "Approved / Tendered",
        "coords": [
            (28.4685, 77.0035), (28.4715, 77.0125), (28.4765, 77.0110), (28.4815, 77.0185),
            (28.4890, 77.0205), (28.4970, 77.0210), (28.5060, 77.0250), (28.5110, 77.0360),
            (28.5100, 77.0445), (28.5070, 77.0535), (28.5050, 77.0650), (28.4995, 77.0760),
            (28.4970, 77.0835), (28.4959, 77.0888),
        ],
    },
]


def _point_to_polyline_km(lat: float, lon: float, coords_latlon: List[Tuple[float, float]]) -> float:
    """Computes exact shortest geodesic distance (km) from a point to a polyline using local tangent projection."""
    lat0_rad = math.radians(lat)
    m_lat = 111132.92 - 559.82 * math.cos(2 * lat0_rad) + 1.175 * math.cos(4 * lat0_rad)
    m_lon = 111412.84 * math.cos(lat0_rad) - 93.5 * math.cos(3 * lat0_rad)
    pts_m = [((lo - lon) * m_lon, (la - lat) * m_lat) for la, lo in coords_latlon]
    line = LineString(pts_m)
    return float(Point(0.0, 0.0).distance(line)) / 1000.0


def evaluate_metro_and_tod(lat: float, lon: float) -> dict:
    """Evaluates distance to operational & approved Metro stations AND corridors per Haryana TOD Policy."""
    op_stations = []
    all_stations = []
    for st in GURGAON_METRO_STATIONS:
        d = haversine_km(lat, lon, st["lat"], st["lon"])
        item = {**st, "distance_km": round(d, 2)}
        all_stations.append(item)
        if st["status"] == "Operational":
            op_stations.append(item)

    op_stations.sort(key=lambda x: x["distance_km"])
    all_stations.sort(key=lambda x: x["distance_km"])
    nearest_op_st = op_stations[0]
    nearest_any_st = all_stations[0]

    op_corridors = []
    all_corridors = []
    for cor in GURGAON_METRO_CORRIDORS:
        d = _point_to_polyline_km(lat, lon, cor["coords"])
        item = {"name": cor["name"], "status": cor["status"], "distance_km": round(d, 2)}
        all_corridors.append(item)
        if cor["status"] == "Operational":
            op_corridors.append(item)

    op_corridors.sort(key=lambda x: x["distance_km"])
    all_corridors.sort(key=lambda x: x["distance_km"])
    nearest_op_cor = op_corridors[0]
    nearest_any_cor = all_corridors[0]

    # Effective TOD distance uses shortest distance to notified Metro corridor RoW (operational or approved GMRL)
    eff_tod_km = min(nearest_any_cor["distance_km"], nearest_any_st["distance_km"])
    op_tod_km = min(nearest_op_cor["distance_km"], nearest_op_st["distance_km"])

    if op_tod_km <= 0.50:
        tod_status = f"Intense TOD Zone (0-500 m from Operational {nearest_op_cor['name']})"
        tod_tier = "Intense"
    elif op_tod_km <= 0.80:
        tod_status = f"Transition TOD Zone (500-800 m from Operational {nearest_op_cor['name']})"
        tod_tier = "Transition"
    elif eff_tod_km <= 0.50:
        tod_status = f"Intense TOD Zone (0-500 m from Approved {nearest_any_cor['name']})"
        tod_tier = "Intense"
    elif eff_tod_km <= 0.80:
        tod_status = f"Transition TOD Zone (500-800 m from Approved {nearest_any_cor['name']})"
        tod_tier = "Transition"
    else:
        tod_status = f"Outside 800 m Metro TOD Corridor (Nearest: {nearest_any_cor['name']} at {eff_tod_km:.2f} km)"
        tod_tier = "Outside"

    return {
        "tod_tier": tod_tier,
        "tod_status": tod_status,
        "effective_tod_km": round(eff_tod_km, 2),
        "operational_corridor_km": nearest_op_cor["distance_km"],
        "nearest_operational_corridor": nearest_op_cor["name"],
        "nearest_operational_station": nearest_op_st,
        "nearest_any_station": nearest_any_st,
        "nearest_any_corridor": nearest_any_cor,
        "nearby_stations": all_stations[:5],
    }


def ist_timestamp() -> str:
    ist = timezone(timedelta(hours=5, minutes=30))
    return datetime.now(ist).strftime("%d-%b-%Y %I:%M %p IST")



# ==================== SERVER-SIDE MAP SCREENSHOT COMPOSITOR (ZERO CORS) ====================

def _ll_to_world_px(lat: float, lon: float, zoom: int) -> Tuple[float, float]:
    n = 2.0 ** zoom
    x = (lon + 180.0) / 360.0 * n * 256.0
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n * 256.0
    return x, y


def _world_px_to_ll(wx: float, wy: float, zoom: int) -> Tuple[float, float]:
    n = 2.0 ** zoom
    lon = (wx / (256.0 * n)) * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * wy / (256.0 * n))))
    return math.degrees(lat_rad), lon


def _fetch_single_tile(args: Tuple[int, int, int]) -> Tuple[int, int, Optional[Image.Image]]:
    z, tx, ty = args
    urls = [
        f"https://mt1.google.com/vt/lyrs=y&x={tx}&y={ty}&z={z}",
        f"https://tile.openstreetmap.org/{z}/{tx}/{ty}.png",
    ]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    for u in urls:
        try:
            req = urllib.request.Request(u, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read()
                im = Image.open(io.BytesIO(raw)).convert("RGBA")
                return tx, ty, im
        except Exception:
            continue
    return tx, ty, None


def _render_satellite_canvas(lat: float, lon: float, zoom: int, width: int = 960, height: int = 560) -> Tuple[Image.Image, dict]:
    cx, cy = _ll_to_world_px(lat, lon, zoom)
    left_wx = cx - width / 2.0
    top_wy = cy - height / 2.0
    right_wx = cx + width / 2.0
    bottom_wy = cy + height / 2.0

    min_tx = int(math.floor(left_wx / 256.0))
    max_tx = int(math.floor(right_wx / 256.0))
    min_ty = int(math.floor(top_wy / 256.0))
    max_ty = int(math.floor(bottom_wy / 256.0))

    canvas = Image.new("RGBA", (width, height), (24, 34, 48, 255))
    tile_jobs = [(zoom, tx, ty) for tx in range(min_tx, max_tx + 1) for ty in range(min_ty, max_ty + 1)]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for tx, ty, tile_im in ex.map(_fetch_single_tile, tile_jobs):
            if tile_im is not None:
                px = int(round(tx * 256 - left_wx))
                py = int(round(ty * 256 - top_wy))
                canvas.paste(tile_im, (px, py))

    north_lat, west_lon = _world_px_to_ll(left_wx, top_wy, zoom)
    south_lat, east_lon = _world_px_to_ll(right_wx, bottom_wy, zoom)
    meta = {
        "zoom": zoom,
        "width": width,
        "height": height,
        "left_wx": left_wx,
        "top_wy": top_wy,
        "south_lat": south_lat,
        "west_lon": west_lon,
        "north_lat": north_lat,
        "east_lon": east_lon,
    }
    return canvas, meta


def _ll_to_canvas_px(lat: float, lon: float, meta: dict) -> Tuple[float, float]:
    wx, wy = _ll_to_world_px(lat, lon, meta["zoom"])
    return wx - meta["left_wx"], wy - meta["top_wy"]


def _draw_geojson_geom(draw: ImageDraw.ImageDraw, geom_obj, meta: dict, outline, fill=None, width: int = 2):
    if geom_obj is None or geom_obj.is_empty:
        return
    gtype = geom_obj.geom_type
    if gtype == "Polygon":
        pts = [_ll_to_canvas_px(y, x, meta) for x, y in geom_obj.exterior.coords]
        if len(pts) >= 3:
            if fill is not None:
                draw.polygon(pts, fill=fill)
            draw.line(pts + [pts[0]], fill=outline, width=width)
    elif gtype == "MultiPolygon":
        for poly in geom_obj.geoms:
            _draw_geojson_geom(draw, poly, meta, outline=outline, fill=fill, width=width)


def _draw_plate_header(img: Image.Image, title: str, subtitle: str):
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rectangle([0, 0, img.width, 48], fill=(15, 23, 42, 215))
    d.text((14, 7), title, fill=(255, 255, 255, 255))
    d.text((14, 26), subtitle, fill=(148, 226, 213, 255))
    # North badge top-right
    d.rectangle([img.width - 52, 8, img.width - 12, 40], fill=(30, 41, 59, 230), outline=(148, 163, 184, 200))
    d.text((img.width - 37, 17), "N ↑", fill=(255, 255, 255, 255))
    return Image.alpha_composite(img, overlay)


def _render_report_map_plates(analysis: dict, polygon_geojson: Optional[dict], overlay_cfg: dict, overlays_dir: str, query_khasras_fn: Callable) -> Dict[str, bytes]:
    """Generates 3 high-resolution PNG map plates for the DOCX feasibility report."""
    s = analysis["site"]
    lat, lon = float(s["lat"]), float(s["lon"])
    subj_geom = shape(polygon_geojson.get("geometry", polygon_geojson)) if polygon_geojson else None
    plates: Dict[str, bytes] = {}

    # --- PLATE 1: GOOGLE SATELLITE LOCATION & TRANSIT CATCHMENT ---
    im1, m1 = _render_satellite_canvas(lat, lon, zoom=14, width=960, height=540)
    ov1 = Image.new("RGBA", im1.size, (0, 0, 0, 0))
    d1 = ImageDraw.Draw(ov1)

    # Draw 1 km radius ring around site
    px_c, py_c = _ll_to_canvas_px(lat, lon, m1)
    px_1k, _ = _ll_to_canvas_px(lat, lon + (1.0 / (111.32 * math.cos(math.radians(lat)))), m1)
    r_1k = abs(px_1k - px_c)
    d1.ellipse([px_c - r_1k, py_c - r_1k, px_c + r_1k, py_c + r_1k], outline=(16, 185, 129, 210), width=2)
    d1.text((px_c + r_1k + 4, py_c - 6), "1 km", fill=(209, 250, 229, 255))

    # Draw nearest operational metro station pin if visible
    op_st = (analysis.get("transit_tod") or {}).get("nearest_operational_station")
    if op_st:
        mx, my = _ll_to_canvas_px(op_st["lat"], op_st["lon"], m1)
        if 10 <= mx <= m1["width"] - 10 and 50 <= my <= m1["height"] - 10:
            d1.ellipse([mx - 7, my - 7, mx + 7, my + 7], fill=(2, 132, 199, 255), outline=(255, 255, 255, 255), width=2)
            lbl = f"Metro: {op_st['name'][:30]} ({op_st['distance_km']} km)"
            d1.rectangle([mx + 10, my - 10, mx + 14 + len(lbl) * 6, my + 8], fill=(15, 23, 42, 210))
            d1.text((mx + 13, my - 7), lbl, fill=(255, 255, 255, 255))

    # Draw subject polygon or pin
    if subj_geom is not None:
        _draw_geojson_geom(d1, subj_geom, m1, outline=(16, 185, 129, 255), fill=(16, 185, 129, 85), width=3)
    d1.ellipse([px_c - 7, py_c - 7, px_c + 7, py_c + 7], fill=(220, 38, 38, 255), outline=(255, 255, 255, 255), width=2)

    im1 = Image.alpha_composite(im1, ov1)
    im1 = _draw_plate_header(
        im1,
        f"PLATE 1: GOOGLE SATELLITE LOCATION & CATCHMENT — {s['nearest_sector']} ({s['corridor']})",
        f"Coordinates: {lat:.5f}, {lon:.5f} | Parcel Area: {s['area_acres']} Acres | TOD: {analysis['regulatory_flags']['metro_tod_status'][:65]}",
    )
    b1 = io.BytesIO()
    im1.convert("RGB").save(b1, format="PNG", optimize=True)
    plates["satellite"] = b1.getvalue()

    # --- PLATE 2: KHASRA / CADASTRAL OVERLAY MAP ---
    kh_zoom = 16 if float(s["area_acres"]) >= 2.5 else 17
    im2, m2 = _render_satellite_canvas(lat, lon, zoom=kh_zoom, width=960, height=540)
    ov2 = Image.new("RGBA", im2.size, (0, 0, 0, 0))
    d2 = ImageDraw.Draw(ov2)

    feats = query_khasras_fn(overlay_cfg, m2["west_lon"], m2["south_lat"], m2["east_lon"], m2["north_lat"], limit=450)
    for f in feats:
        g = shape(f["geometry"])
        _draw_geojson_geom(d2, g, m2, outline=(34, 211, 238, 235), fill=(6, 182, 212, 26), width=2)
        lbl = (f["properties"].get("khasra_label") or "").strip()
        if lbl:
            c = g.centroid
            lx, ly = _ll_to_canvas_px(c.y, c.x, m2)
            if 15 <= lx <= m2["width"] - 25 and 55 <= ly <= m2["height"] - 15:
                tw = len(lbl) * 6 + 6
                d2.rectangle([lx - tw / 2, ly - 7, lx + tw / 2, ly + 7], fill=(15, 23, 42, 200), outline=(34, 211, 238, 200))
                d2.text((lx - tw / 2 + 3, ly - 5), lbl, fill=(248, 250, 252, 255))

    if subj_geom is not None:
        _draw_geojson_geom(d2, subj_geom, m2, outline=(16, 185, 129, 255), fill=(16, 185, 129, 95), width=4)
    px2, py2 = _ll_to_canvas_px(lat, lon, m2)
    d2.ellipse([px2 - 6, py2 - 6, px2 + 6, py2 + 6], fill=(220, 38, 38, 255), outline=(255, 255, 255, 255), width=2)

    im2 = Image.alpha_composite(im2, ov2)
    kh_lbl_str = ", ".join((s.get("khasra_numbers") or [])[:6]) or "Subject Parcel"
    vill_str = ", ".join((s.get("revenue_villages") or [])[:2]) or s["nearest_sector"]
    im2 = _draw_plate_header(
        im2,
        f"PLATE 2: HARSAC KHASRA / CADASTRAL OVERLAY — {vill_str}",
        f"Khasra(s): {kh_lbl_str} | Tehsil: {', '.join(s.get('tehsils') or ['Gurugram'])} | Geodesic Area: {s['area_acres']} Acres",
    )
    b2 = io.BytesIO()
    im2.convert("RGB").save(b2, format="PNG", optimize=True)
    plates["khasra"] = b2.getvalue()

    # --- PLATE 3: DTCP MASTER PLAN 2031 (FDP) OVERLAY MAP ---
    im3, m3 = _render_satellite_canvas(lat, lon, zoom=14, width=960, height=540)
    mp_cfg = overlay_cfg.get("master_plan", {})
    if mp_cfg.get("mode") == "raster" and mp_cfg.get("raster_file") and mp_cfg.get("raster_bounds"):
        rpath = os.path.join(overlays_dir, os.path.basename(mp_cfg["raster_file"]))
        if os.path.isfile(rpath):
            try:
                (rs_lat, rw_lon), (rn_lat, re_lon) = mp_cfg["raster_bounds"]
                r_min_mx, r_min_my = _ll_to_merc(float(rs_lat), float(rw_lon))
                r_max_mx, r_max_my = _ll_to_merc(float(rn_lat), float(re_lon))
                c_min_mx, c_min_my = _ll_to_merc(m3["south_lat"], m3["west_lon"])
                c_max_mx, c_max_my = _ll_to_merc(m3["north_lat"], m3["east_lon"])

                # Overlap in Web Mercator
                ov_min_mx = max(r_min_mx, c_min_mx)
                ov_max_mx = min(r_max_mx, c_max_mx)
                ov_min_my = max(r_min_my, c_min_my)
                ov_max_my = min(r_max_my, c_max_my)

                if ov_max_mx > ov_min_mx and ov_max_my > ov_min_my:
                    mp_im = Image.open(rpath).convert("RGBA")
                    rw, rh = mp_im.size
                    sx0 = int(round((ov_min_mx - r_min_mx) / (r_max_mx - r_min_mx) * rw))
                    sx1 = int(round((ov_max_mx - r_min_mx) / (r_max_mx - r_min_mx) * rw))
                    sy0 = int(round((r_max_my - ov_max_my) / (r_max_my - r_min_my) * rh))
                    sy1 = int(round((r_max_my - ov_min_my) / (r_max_my - r_min_my) * rh))
                    sx0, sx1 = max(0, sx0), min(rw, sx1)
                    sy0, sy1 = max(0, sy0), min(rh, sy1)

                    if sx1 > sx0 and sy1 > sy0:
                        dx0 = int(round((ov_min_mx - c_min_mx) / (c_max_mx - c_min_mx) * m3["width"]))
                        dx1 = int(round((ov_max_mx - c_min_mx) / (c_max_mx - c_min_mx) * m3["width"]))
                        dy0 = int(round((c_max_my - ov_max_my) / (c_max_my - c_min_my) * m3["height"]))
                        dy1 = int(round((c_max_my - ov_min_my) / (c_max_my - c_min_my) * m3["height"]))
                        if dx1 > dx0 and dy1 > dy0:
                            crop_mp = mp_im.crop((sx0, sy0, sx1, sy1)).resize((dx1 - dx0, dy1 - dy0), Image.Resampling.BILINEAR)
                            # Apply ~68% opacity so both satellite roads & FDP colours stay legible
                            r_ch, g_ch, b_ch, a_ch = crop_mp.split()
                            a_ch = a_ch.point(lambda p: int(p * 0.68))
                            crop_mp = Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))
                            mp_layer = Image.new("RGBA", im3.size, (0, 0, 0, 0))
                            mp_layer.paste(crop_mp, (dx0, dy0))
                            im3 = Image.alpha_composite(im3, mp_layer)
            except Exception as e:
                print("Plate 3 raster blend error:", e)

    ov3 = Image.new("RGBA", im3.size, (0, 0, 0, 0))
    d3 = ImageDraw.Draw(ov3)
    if subj_geom is not None:
        _draw_geojson_geom(d3, subj_geom, m3, outline=(220, 38, 38, 255), fill=(220, 38, 38, 70), width=3)
    px3, py3 = _ll_to_canvas_px(lat, lon, m3)
    d3.ellipse([px3 - 8, py3 - 8, px3 + 8, py3 + 8], fill=(220, 38, 38, 255), outline=(255, 255, 255, 255), width=2)
    im3 = Image.alpha_composite(im3, ov3)
    im3 = _draw_plate_header(
        im3,
        f"PLATE 3: DTCP MASTER PLAN 2031 (FDP) OVERLAY — {s['nearest_sector']}",
        f"Detected Land Use: {analysis['regulatory_flags']['fdp_2031_landuse']} | Source: {mp_cfg.get('source_label', 'DTCP Haryana')}",
    )
    b3 = io.BytesIO()
    im3.convert("RGB").save(b3, format="PNG", optimize=True)
    plates["master_plan"] = b3.getvalue()

    return plates


def _build_feasibility_docx(analysis: dict, plates: Dict[str, bytes]) -> bytes:
    """Generates a detailed, institutional-grade DOCX Feasibility Report with 3 embedded map plates."""
    try:
        from docx import Document
        from docx.enum.table import WD_TABLE_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Inches, Pt, RGBColor
    except ImportError:
        raise HTTPException(
            status_code=503,
            detail="python-docx is not installed. Run `python -m pip install python-docx` and restart Uvicorn.",
        )

    def _set_cell_bg(cell, hex_color: str):
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:fill"), hex_color)
        tc_pr.append(shd)

    def _style_table(table, col_widths=None):
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"
        for r_idx, row in enumerate(table.rows):
            for c_idx, cell in enumerate(row.cells):
                if col_widths and c_idx < len(col_widths):
                    cell.width = Inches(col_widths[c_idx])
                if r_idx == 0:
                    _set_cell_bg(cell, "0F172A")
                    for p in cell.paragraphs:
                        for run in p.runs:
                            run.bold = True
                            run.font.color.rgb = RGBColor(255, 255, 255)
                            run.font.size = Pt(8.5)
                else:
                    if r_idx % 2 == 0:
                        _set_cell_bg(cell, "F8FAFC")
                    for p in cell.paragraphs:
                        for run in p.runs:
                            run.font.size = Pt(8.5)

    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)
        section.left_margin = Inches(0.65)
        section.right_margin = Inches(0.65)

    s = analysis["site"]
    rf = analysis["regulatory_flags"]
    mp = analysis.get("master_plan_details", {})
    tod = analysis.get("transit_tod", {})
    m = analysis["marketability"]
    hs = analysis["harera_supply"]
    hbu = analysis["hbu_matrix"]
    own_recs = list((analysis.get("ownership", {}).get("records") or {}).values())

    # Title Block
    title_p = doc.add_paragraph()
    r1 = title_p.add_run("GURUGRAM LAND & DEVELOPMENT FEASIBILITY REPORT")
    r1.bold = True
    r1.font.size = Pt(16)
    r1.font.color.rgb = RGBColor(15, 23, 42)

    sub_p = doc.add_paragraph()
    r2 = sub_p.add_run(
        f"Subject Site: {s['nearest_sector']} ({s['corridor']})  |  Coordinates: {s['lat']}, {s['lon']}  |  Generated: {ist_timestamp()}"
    )
    r2.font.size = Pt(9.5)
    r2.font.color.rgb = RGBColor(71, 85, 105)

    # Executive Summary Snapshot Table
    doc.add_heading("1. Executive Feasibility Snapshot", level=1)
    snap_rows = [
        ("Parameter", "Verified Desk Assessment"),
        ("Location & Micro-Market", f"{s['nearest_sector']} (approx. {s['nearest_sector_dist_km']} km from sector centroid) — {s['corridor']}"),
        ("Cadastral Identity", f"Khasra(s): {', '.join(s.get('khasra_numbers') or ['Not selected'])} | Village: {', '.join(s.get('revenue_villages') or ['NA'])} | Tehsil: {', '.join(s.get('tehsils') or ['Gurugram'])}"),
        ("Parcel Area & Road Width", f"{s['area_acres']} Acres ({s['area_sqyd']:,.1f} Sq.yd / {s['area_sqft']:,.0f} Sq.ft / {s['area_sqm']:,.1f} Sq.m) | Approach Road: {s['road_width_m']} m"),
        ("FDP 2031 Land Use Zone", f"{rf['fdp_2031_landuse']} ({mp.get('detection_method', 'FDP 2031')})"),
        ("Metro & Haryana TOD Status", f"{rf['metro_tod_status']} | Operational Metro: {(tod.get('nearest_operational_station') or {}).get('name', 'NA')} ({(tod.get('nearest_operational_station') or {}).get('distance_km', 'NA')} km)"),
        ("RRTS & Special Policy Zones", f"{rf['rrts_tod_status']} | Global City 300 FAR: {'Yes (Inside Zone)' if rf['global_city_300_far'] else 'No'}"),
        ("Marketability Index", f"{m['score']} / 100 (based on OSM social/transit infrastructure density & HARERA execution track record)"),
        ("HARERA Supply & Execution Risk", f"{hs['total_projects']} projects within {hs['radius_km']} km ({hs['same_sector_count']} Same Sector, {hs['active_projects']} Active, {hs['lapsed_projects']} Lapsed — {hs['lapsed_pct']}% Lapsed)"),
    ]
    t_snap = doc.add_table(rows=len(snap_rows), cols=2)
    for i, (k, v) in enumerate(snap_rows):
        t_snap.cell(i, 0).text = str(k)
        t_snap.cell(i, 1).text = str(v)
    _style_table(t_snap, col_widths=[2.2, 5.0])

    # Section 2: Visual GIS Plates (3 Embedded Screenshots)
    doc.add_heading("2. GIS Map Plates (Satellite, Khasra Overlay & Master Plan 2031)", level=1)
    plate_meta = [
        ("satellite", "Figure 2.1 — Google Satellite Location, 1 km Catchment & Nearest Metro Station"),
        ("khasra", "Figure 2.2 — HARSAC Cadastral / Khasra Boundary Overlay"),
        ("master_plan", "Figure 2.3 — DTCP Final Development Plan (FDP) 2031 Overlay"),
    ]
    for key, caption in plate_meta:
        if key in plates:
            p_img = doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.add_run().add_picture(io.BytesIO(plates[key]), width=Inches(6.85))
            cap_p = doc.add_paragraph()
            cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            cr = cap_p.add_run(caption)
            cr.italic = True
            cr.font.size = Pt(8.5)
            cr.font.color.rgb = RGBColor(71, 85, 105)

    # Section 3: Master Plan 2031 & Transit Compliance
    doc.add_heading("3. Master Plan 2031 (FDP) & Transit-Oriented Development (TOD) Audit", level=1)
    doc.add_paragraph(
        f"Detected FDP 2031 Zone: {mp.get('zone_name', rf['fdp_2031_landuse'])}. "
        f"Detection Method: {mp.get('detection_method', 'FDP 2031')}. "
        f"Notes: {mp.get('zone_notes', '')}"
    )
    near_st = tod.get("nearby_stations") or []
    if near_st:
        t_st = doc.add_table(rows=len(near_st) + 1, cols=4)
        for ci, h in enumerate(["Metro Station", "Corridor / Line", "Operational Status", "Distance (km)"]):
            t_st.cell(0, ci).text = h
        for ri, st in enumerate(near_st, 1):
            t_st.cell(ri, 0).text = str(st["name"])
            t_st.cell(ri, 1).text = str(st["line"])
            t_st.cell(ri, 2).text = str(st["status"])
            t_st.cell(ri, 3).text = f"{st['distance_km']} km"
        _style_table(t_st, col_widths=[2.5, 2.2, 1.4, 1.1])

    # Section 4: Haryana Building Code 2026 — Development Feasibility Matrix (NO VALUATION)
    doc.add_heading("4. Haryana 2026 Regulatory & Development Feasibility Matrix", level=1)
    doc.add_paragraph(
        "Permissible development potential evaluated strictly under DTCP Haryana / Haryana Building Code (2026 amendments) "
        "and Haryana TOD Policy norms (non-valuation technical feasibility only)."
    )
    t_hbu = doc.add_table(rows=len(hbu) + 1, cols=7)
    headers_hbu = ["Typology", "Status", "Min Area", "Max GC (% / Sqft)", "Base FAR (% / Sqft)", "Max FAR w/ TDR (% / Sqft)", "Parking & Regulatory Remarks"]
    for ci, h in enumerate(headers_hbu):
        t_hbu.cell(0, ci).text = h
    for ri, row in enumerate(hbu, 1):
        t_hbu.cell(ri, 0).text = str(row["typology"])
        t_hbu.cell(ri, 1).text = str(row["eligibility"])
        t_hbu.cell(ri, 2).text = f"{row['min_area_acres']} Ac"
        t_hbu.cell(ri, 3).text = f"{row['max_ground_coverage_pct']}%\n({row['max_gc_sqft']:,} sf)"
        t_hbu.cell(ri, 4).text = f"{row['base_far']}%\n({row['base_far_sqft']:,} sf)"
        t_hbu.cell(ri, 5).text = f"{row['max_far_with_tdr']}%\n({row['max_far_sqft']:,} sf)"
        t_hbu.cell(ri, 6).text = f"{row['reason']}" + (f" | Parking: {row['parking_norm']}" if row.get("parking_norm") else "")
    _style_table(t_hbu, col_widths=[1.4, 0.75, 0.65, 1.0, 1.0, 1.05, 1.35])

    # Section 5: Social Infrastructure & Catalysts
    doc.add_heading("5. Social Infrastructure & Growth Catalysts", level=1)
    cats_list = ["Hospital", "School", "Mall / Retail", "Metro/Rail Station"]
    t_poi = doc.add_table(rows=len(cats_list) + 1, cols=4)
    for ci, h in enumerate(["Category", "Within 3 km", "Within 5 km", "Nearest Verified Landmarks (OSM)"]):
        t_poi.cell(0, ci).text = h
    for ri, cat in enumerate(cats_list, 1):
        t_poi.cell(ri, 0).text = cat
        t_poi.cell(ri, 1).text = str(m["poi_summary"]["within_3km"].get(cat, 0))
        t_poi.cell(ri, 2).text = str(m["poi_summary"]["within_5km"].get(cat, 0))
        near_names = ", ".join(f"{x['name']} ({x['distance_km']} km)" for x in (m["poi_summary"]["nearest"].get(cat) or [])[:3])
        t_poi.cell(ri, 3).text = near_names or "None mapped within 8 km"
    _style_table(t_poi, col_widths=[1.35, 0.85, 0.85, 4.15])

    # Section 6: Locality-Matched HARERA Comparable Supply
    doc.add_heading(f"6. Locality-Matched HARERA Gurugram Comparable Supply ({hs['radius_km']} km)", level=1)
    doc.add_paragraph(
        f"Total Projects in Catchment: {hs['total_projects']}  |  Same-Sector Matches: {hs['same_sector_count']}  |  "
        f"Same-Corridor Matches: {hs['same_corridor_count']}  |  Active: {hs['active_projects']}  |  "
        f"Lapsed: {hs['lapsed_projects']} ({hs['lapsed_pct']}%)."
    )
    top_comps = (hs.get("projects") or [])[:30]
    if top_comps:
        t_comp = doc.add_table(rows=len(top_comps) + 1, cols=6)
        for ci, h in enumerate(["Project Name & RERA ID", "Developer / Promoter", "Sector", "Match Tier", "Dist", "Status / Validity"]):
            t_comp.cell(0, ci).text = h
        for ri, c in enumerate(top_comps, 1):
            t_comp.cell(ri, 0).text = f"{c['project_name']}\n({c['project_id']})"
            t_comp.cell(ri, 1).text = str(c["builder"] or "NA")
            t_comp.cell(ri, 2).text = str(c["sector"])
            t_comp.cell(ri, 3).text = str(c["locality_match"])
            t_comp.cell(ri, 4).text = f"{c['distance_km']} km"
            t_comp.cell(ri, 5).text = f"{c['status']}\n({c['valid_upto'] or 'NA'})"
        _style_table(t_comp, col_widths=[2.1, 1.55, 0.85, 0.95, 0.65, 1.1])

    # Section 7: Cached Jamabandi Ownership Summary (if available)
    doc.add_heading("7. Jamabandi Ownership & Encumbrance Verification", level=1)
    if own_recs:
        t_own = doc.add_table(rows=len(own_recs) + 1, cols=5)
        for ci, h in enumerate(["Khasra / Village", "Khewat / Year", "Owners & Shares", "Doc Area vs Map", "Mutation & Kaifiyat Flags"]):
            t_own.cell(0, ci).text = h
        for ri, o in enumerate(own_recs, 1):
            owners_s = "; ".join(f"{x.get('name')} ({x.get('share_hissa') or 'NA'})" for x in (o.get("owners") or [])) or "NA"
            mm = f" ({o['area_mismatch_pct']:+.1f}% vs map)" if o.get("area_mismatch_pct") is not None else ""
            flags_s = ", ".join(o.get("encumbrance_flags") or []) or ("Encumbered" if o.get("encumbrance_flag") else "No adverse remark cached")
            t_own.cell(ri, 0).text = f"{o.get('khasra_label') or o.get('khasra_no')}\n{o.get('village')} ({o.get('tehsil')})"
            t_own.cell(ri, 1).text = f"Khewat {o.get('khewat_no') or 'NA'}\n{o.get('jamabandi_year') or 'NA'}"
            t_own.cell(ri, 2).text = owners_s
            t_own.cell(ri, 3).text = f"{o.get('area_raw_text') or 'NA'}\n{o.get('area_acres_doc', 0)} Ac{mm}"
            t_own.cell(ri, 4).text = f"{o.get('mutation_status') or 'Verify intkal'}\n{flags_s}"
        _style_table(t_own, col_widths=[1.25, 0.95, 1.9, 1.3, 1.8])
    else:
        doc.add_paragraph(
            "No Jamabandi Nakal has been cached for the selected Khasra(s) yet. Use Tab 5 (Ownership) in the platform to "
            "retrieve and attach the official Nakal from jamabandi.nic.in or revenueharyana.gov.in prior to sanction."
        )

    # Section 8: Due-Diligence Checklist & Disclaimer
    doc.add_heading("8. Technical Due-Diligence Checklist & Disclaimer", level=1)
    checks = [
        "Verify exact plot zoning, sector road RoW, and green belt reservation against the gazetted DTCP FDP 2031 sheet.",
        "Obtain certified Jamabandi Nakal & latest Mutation (Intkal) extract from revenueharyana.gov.in / Patwari office.",
        "Confirm physical and revenue-record approach road (Rasta) width meets Haryana Building Code 2026 minimums.",
        "Check PLPA / Aravalli NCZ notifications, Forest NOC, HT line / GAIL pipeline corridors, and AAI height clearance (if applicable).",
    ]
    for chk in checks:
        doc.add_paragraph(chk, style="List Bullet")

    disc = doc.add_paragraph()
    dr = disc.add_run(f"Disclaimer: {rf['disclaimer']}")
    dr.italic = True
    dr.font.size = Pt(8.5)
    dr.font.color.rgb = RGBColor(100, 116, 139)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()