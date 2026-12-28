#!/usr/bin/env python3
"""Collect COSMO-IL 6h rain maps from the Israel Meteorological Service
and write data.json for the flood dashboard.

Usage:
  python collect.py                  # fetch latest run, write data.json
  python collect.py --image map.png  # test: classify one local image
"""
import argparse, io, json, sys, time
from datetime import datetime, timezone

import requests
from PIL import Image

BASE = "https://ims.gov.il"
INDEX = BASE + "/he/model_maps/P"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# Catchment boxes per stream as (lat_s, lat_n, lon_w, lon_e): approximate headwater-to-Dead-Sea areas.
# Converted to pixels using a calibration made by eye on a 380x760 map image.
GROUPS = [
    ("north_judean", "צפון מדבר יהודה", [
        ("og",     "אוג",     (31.72, 31.82, 35.25, 35.42)),
        ("kidron", "קדרון",   (31.65, 31.80, 35.20, 35.40)),
        ("qumran", "קומראן",  (31.72, 31.80, 35.33, 35.45)),
    ]),
    ("south_judean", "דרום מדבר יהודה", [
        ("darga",  "דרגה",    (31.55, 31.65, 35.22, 35.40)),
        ("hever",  "חבר",     (31.38, 31.48, 35.20, 35.40)),
        ("arugot", "ערוגות",  (31.43, 31.53, 35.15, 35.38)),
    ]),
    ("negev", "נגב", [
        ("hemar",   "חמר",    (30.95, 31.15, 35.00, 35.35)),
        ("rahaf",   "רחף",    (31.22, 31.34, 35.20, 35.38)),
        ("tzeelim", "צאלים",  (31.18, 31.36, 35.05, 35.30)),
    ]),
]
W0, H0 = 380, 760


def to_box(latlon):
    s, n, w, e = latlon
    px = lambda lon: 297 + (lon - 35.45) * 101
    py = lambda lat: 385 + (31.77 - lat) * 118
    return (px(w), py(n), px(e), py(s))


# Legend: RGB -> representative mm per 6 hours (bin midpoint).
LEGEND = [
    ((255, 255, 255), 0.0),    # 0 - 0.1
    ((2, 232, 230),   0.3),    # 0.1 - 0.5
    ((2, 157, 240),   0.75),   # 0.5 - 1
    ((3, 3, 241),     2.0),    # 1 - 3
    ((4, 248, 2),     4.0),    # 3 - 5
    ((1, 199, 2),     7.5),    # 5 - 10
    ((3, 141, 2),     12.5),   # 10 - 15
    ((250, 246, 1),   17.5),   # 15 - 20
    ((229, 188, 2),   25.0),   # 20 - 30
    ((249, 147, 3),   35.0),   # 30 - 40
    ((249, 6, 2),     50.0),   # 40 - 60
    ((209, 5, 4),     70.0),   # 60 - 80
    ((184, 6, 4),     90.0),   # 80 - 100
    ((246, 2, 248),   125.0),  # 100 - 150
    ((152, 82, 198),  175.0),  # 150 - 200
    ((100, 100, 100), 200.0),  # > 200
]


def classify(px):
    """Return mm for a pixel, or None for map lines / unknown colors."""
    if max(px) < 60:  # black coastline / border
        return None
    best, bd = None, 1e9
    for rgb, mm in LEGEND:
        d = sum((a - b) ** 2 for a, b in zip(px, rgb))
        if d < bd:
            best, bd = mm, d
    return best if bd < 70 ** 2 else None


def sample(img):
    """Per-stream rain stats (mm/6h) from one map image."""
    img = img.convert("RGB")
    w, h = img.size
    out = {}
    for _gid, _gname, streams in GROUPS:
        for sid, _name, latlon in streams:
            x0, y0, x1, y1 = to_box(latlon)
            box = (int(x0 / W0 * w), int(y0 / H0 * h), int(x1 / W0 * w), int(y1 / H0 * h))
            vals = []
            for y in range(box[1], box[3]):
                for x in range(box[0], box[2]):
                    v = classify(img.getpixel((x, y)))
                    if v is not None:
                        vals.append(v)
            vals.sort()
            p90 = vals[min(len(vals) - 1, int(len(vals) * 0.9))] if vals else 0.0
            out[sid] = {"p90": p90, "max": vals[-1] if vals else 0.0}
    return out


def get_retry(s, url, attempts=4, **kw):
    """GET with retries on connection errors and 5xx; 404 is returned as-is
    (a frame that is not published yet). Raises after the last attempt."""
    last = None
    for attempt in range(attempts):
        try:
            r = s.get(url, **kw)
            if r.ok or r.status_code == 404:
                return r
            last = requests.HTTPError(f"{r.status_code} for {url}", response=r)
            print(f"GET {url} -> {r.status_code} (attempt {attempt + 1}/{attempts})", flush=True)
        except requests.RequestException as e:
            last = e
            print(f"GET {url} failed: {e!r} (attempt {attempt + 1}/{attempts})", flush=True)
        if attempt < attempts - 1:
            time.sleep(3 * (attempt + 1))
    raise last


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "he,en;q=0.8"})
    get_retry(s, BASE + "/he/ModelMapPanel", timeout=30)  # picks up cookies
    return s


def fetch_json(s):
    r = get_retry(s, INDEX, timeout=30,
                  headers={"Accept": "application/json", "Referer": BASE + "/he/ModelMapPanel"})
    r.raise_for_status()
    return r.json()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image")
    ap.add_argument("--out", default="data.json")
    a = ap.parse_args()

    if a.image:
        print(json.dumps(sample(Image.open(a.image)), indent=2))
        return

    s = session()
    idx = fetch_json(s)["data"]
    iso = lambda t: t.replace(" ", "T") + "Z"  # IMS times are UTC (Z)
    models = {}
    for key in ("cosmo", "icon", "ifs"):
        try:
            runs = idx["model_map"][key]
            got = None
            # newest run first; a run can be listed before its images are published (404) -> fall back
            for run in sorted(runs, reverse=True):
                maps = runs[run]["il"]["Surface"]["precPoster"]["Z-2"]
                times, series = [], {sid: [] for _g, _n, ss in GROUPS for sid, _x, _y in ss}
                for t in sorted(maps):
                    r = get_retry(s, BASE + maps[t], timeout=60)
                    if r.status_code == 404:
                        continue  # frame not published yet
                    r.raise_for_status()
                    im = Image.open(io.BytesIO(r.content))
                    if not times:
                        print(key, run, "image size", im.size)
                    st = sample(im)
                    times.append(t)
                    for sid in series:
                        series[sid].append(st[sid]["p90"])
                if times:
                    got = (run, times, series)
                    break
                print(key, "run", run, "has no published images yet, trying previous run")
            if not got:
                raise RuntimeError("no run with published images")
            run, times, series = got
            models[key] = {"name": idx["models"][key]["name"], "run": iso(run),
                           "times": [iso(t) for t in times], "streams": series}
        except Exception as e:  # keep going if one model fails
            import traceback
            print(f"::warning::model {key} failed: {e!r}", flush=True)
            traceback.print_exc()

    if not models:
        sys.exit("no model data collected; keeping previous data.json")
    c = models.get("cosmo") or next(iter(models.values()))
    data = {
        "model_run": c["run"],
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "step_hours": 6,
        "times": c["times"],  # end of each 6h accumulation
        "regions": [
            {"id": gid, "name": gname,
             "streams": [{"id": sid, "name": name, "mm6": c["streams"][sid]} for sid, name, _ in streams]}
            for gid, gname, streams in GROUPS
        ],
        "models": models,
    }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("wrote", a.out, "run", c["run"], "images", len(c["times"]))


if __name__ == "__main__":
    sys.exit(main())
