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

# Region boxes as fractions of the full image (x0, y0, x1, y1).
# Calibrated by eye on a 380x760 image: check with --image and adjust.
W0, H0 = 380, 760
REGIONS = [
    ("north_judean", "צפון מדבר יהודה", (272, 378, 296, 412)),
    ("south_judean", "דרום מדבר יהודה", (262, 412, 284, 458)),
    ("negev",        "נגב",            (211, 464, 262, 535)),
]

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
    """Per-region rain stats (mm/6h) from one map image."""
    img = img.convert("RGB")
    w, h = img.size
    out = {}
    for rid, _name, (x0, y0, x1, y1) in REGIONS:
        box = (int(x0 / W0 * w), int(y0 / H0 * h), int(x1 / W0 * w), int(y1 / H0 * h))
        vals = []
        for y in range(box[1], box[3]):
            for x in range(box[0], box[2]):
                v = classify(img.getpixel((x, y)))
                if v is not None:
                    vals.append(v)
        vals.sort()
        if vals:
            p90 = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
            out[rid] = {"p90": p90, "max": vals[-1], "mean": round(sum(vals) / len(vals), 2)}
        else:
            out[rid] = {"p90": 0.0, "max": 0.0, "mean": 0.0}
    return out


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "he,en;q=0.8"})
    s.get(BASE + "/he/ModelMapPanel", timeout=30)  # picks up cookies
    return s


def fetch_json(s):
    for attempt in range(3):
        r = s.get(INDEX, timeout=30, headers={"Accept": "application/json", "Referer": BASE + "/he/ModelMapPanel"})
        if r.ok:
            return r.json()
        time.sleep(3)
    r.raise_for_status()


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
    runs = idx["model_map"]["cosmo"]
    run = sorted(runs)[-1]
    maps = runs[run]["il"]["Surface"]["precPoster"]["Z-2"]
    times = sorted(maps)

    series = {rid: [] for rid, _, _ in REGIONS}
    for t in times:
        r = s.get(BASE + maps[t], timeout=60)
        r.raise_for_status()
        stats = sample(Image.open(io.BytesIO(r.content)))
        for rid in series:
            series[rid].append(stats[rid])

    iso = lambda t: t.replace(" ", "T") + "Z"  # IMS times are UTC (Z)
    data = {
        "model_run": iso(run),
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "step_hours": 6,
        "times": [iso(t) for t in times],  # end of each 6h accumulation
        "regions": [
            {"id": rid, "name": name,
             "mm6": [p["p90"] for p in series[rid]],
             "mm6_max": [p["max"] for p in series[rid]]}
            for rid, name, _ in REGIONS
        ],
    }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("wrote", a.out, "run", run, "images", len(times))


if __name__ == "__main__":
    sys.exit(main())
