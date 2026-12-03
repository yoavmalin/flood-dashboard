#!/usr/bin/env python3
"""Rain-radar collector: reads IMS radar frames (every 5 min), measures rain rate
inside each stream's catchment box, keeps ~4 days of history and writes radar.json
with hourly rain (mm) per stream.

Usage:
  python radar.py                 # fetch new frames, update radar.json
  python radar.py --image f.png   # test: print rain rate per stream for one local frame
"""
import argparse, io, json, math, os, sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from PIL import Image

import collect  # shared: BASE, session(), GROUPS

# Georeference of the 940x940 IMSRadar4GIS PNG (calibrated by eye against the IMS map):
# centred on the Bet Dagan radar, ~0.57 km per pixel, plus a small empirical shift.
RLAT, RLON, KM_PX, C = 32.018, 34.821, 0.57, 470
DLAT, DLON = -0.0224, -0.0264
KEEP_HOURS = 96
OUT = "radar.json"
IL = ZoneInfo("Asia/Jerusalem")


def latlon_to_px(lat, lon):
    y = C + (RLAT + DLAT - lat) * 111.2 / KM_PX
    x = C + (lon - RLON - DLON) * 111.32 * math.cos(math.radians(lat)) / KM_PX
    return x, y


def stream_boxes():
    out = {}
    for _g, _n, streams in collect.GROUPS:
        for sid, _name, (s, n, w, e) in streams:
            (x0, y1), (x1, y0) = latlon_to_px(s, w), latlon_to_px(n, e)
            out[sid] = (int(x0), int(y0), int(x1), int(y1))
    return out


def legend_from(idx):
    items = idx["radar_colorbar"]["items"].values()
    rows = sorted(((float(i["mark"]), i["color"]) for i in items))
    leg = []
    for k, (mark, hexc) in enumerate(rows):
        nxt = rows[k + 1][0] if k + 1 < len(rows) else mark
        rate = (mark + nxt) / 2 if nxt > mark else mark  # class midpoint, mm/h
        h = hexc.lstrip("#")
        leg.append((tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)), rate))
    return leg


def frame_rates(img, leg, boxes):
    """p90 rain rate (mm/h) inside each box; pixels without echo count as 0."""
    rgba = img.convert("RGBA")
    px = rgba.load()
    cache, out = {}, {}
    for sid, (x0, y0, x1, y1) in boxes.items():
        vals = []
        for y in range(max(0, y0), min(rgba.height, y1)):
            for x in range(max(0, x0), min(rgba.width, x1)):
                r, g, b, a = px[x, y]
                if a == 0:
                    vals.append(0.0)
                    continue
                key = (r, g, b)
                if key not in cache:
                    cache[key] = min(leg, key=lambda t: sum((u - v) ** 2 for u, v in zip(t[0], key)))[1]
                vals.append(cache[key])
        vals.sort()
        out[sid] = vals[min(len(vals) - 1, int(len(vals) * 0.9))] if vals else 0.0
    return out


def to_utc(local_str):
    d = datetime.strptime(local_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IL)
    return d.astimezone(timezone.utc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image")
    a = ap.parse_args()
    boxes = stream_boxes()

    if a.image:  # offline test, legend from the known IMS colour bar
        demo = {"radar_colorbar": {"items": {str(i): {"mark": m, "color": c} for i, (m, c) in enumerate([
            (200, "#ff00fe"), (100, "#d00078"), (50, "#e10a12"), (40, "#fb3f00"), (30, "#ff7d01"), (24, "#ffa800"),
            (18, "#ffcf00"), (13, "#fefd19"), (9, "#7cff21"), (6, "#12f218"), (4, "#01d31c"), (2, "#00b02c"),
            (1.2, "#008c4d"), (0.7, "#00a09b"), (0.2, "#00c3c9"), (0.1, "#0165ef")])}}}
        print(json.dumps(frame_rates(Image.open(a.image), legend_from(demo), boxes), indent=1))
        return

    s = collect.session()
    r = s.get(collect.BASE + "/he/radar_satellite", timeout=30,
              headers={"Accept": "application/json", "Referer": collect.BASE + "/he/RadarSatellite"})
    r.raise_for_status()
    idx = r.json()["data"]
    leg = legend_from(idx)

    hist = {"frames": {}}
    if os.path.exists(OUT):
        try:
            hist = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            pass
    frames = hist.get("frames", {})

    new = 0
    for fr in idx["types"]["IMSRadar"]:
        t = to_utc(fr["forecast_time"]).strftime("%Y-%m-%dT%H:%M:%SZ")
        if t in frames:
            continue
        resp = s.get(collect.BASE + fr["file_name"], timeout=60)
        if resp.status_code == 404:
            continue
        resp.raise_for_status()
        frames[t] = {k: round(v, 2) for k, v in frame_rates(Image.open(io.BytesIO(resp.content)), leg, boxes).items()}
        new += 1

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=KEEP_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    frames = {t: v for t, v in frames.items() if t >= cutoff}

    # hourly rain (mm) per stream = mean rate of the frames in that UTC hour x 1 h
    byhour = {}
    for t, v in frames.items():
        byhour.setdefault(t[:13] + ":00:00Z", []).append(v)
    hours = sorted(byhour)
    sids = list(boxes)
    out = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "frames": frames,
        "hours": hours,                        # start of each hour, UTC
        "n": [len(byhour[h]) for h in hours],  # frames per hour (12 = complete)
        "streams": {sid: [round(sum(f[sid] for f in byhour[h]) / len(byhour[h]), 2) for h in hours] for sid in sids},
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("radar.json: +%d frames, %d total, %d hours" % (new, len(frames), len(hours)))


if __name__ == "__main__":
    sys.exit(main())
