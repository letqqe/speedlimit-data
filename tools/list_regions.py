#!/usr/bin/env python3
"""Print a GitHub Actions matrix ({"include": [...]}) of Geofabrik regions to build now.

Leaf = a region no other region lists as its parent. Regions whose PBF is larger than
MAX_BYTES (40 GB, bigger than the runner's scratch disk) are skipped; each skip is printed
to stderr. A region is built when it has no entry yet, or when its entry is at least
MAX_AGE old and Geofabrik's Last-Modified differs from the one it was built from. The
oldest builds go first, and one run downloads at most BUDGET_BYTES, because Geofabrik
refuses addresses that download too much.
Usage: list_regions.py --index index-v1.json --entries DIR --offset 0 --count 256
"""
import argparse
import glob
import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MAX_BYTES = 40 * 1024**3
BUDGET_BYTES = 50 * 1024**3
MAX_AGE = 7 * 86400


def head(url):
    """Size and Last-Modified of a Geofabrik file; (0, "") when the request fails."""
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return int(r.headers.get("Content-Length") or 0), r.headers.get("Last-Modified") or ""
    except Exception:
        return 0, ""


def load_entries(directory):
    by_region = {}
    for path in glob.glob(os.path.join(directory, "entry-*.json")):
        name = os.path.basename(path)[len("entry-"):-len(".json")]
        region = re.sub(r"-r\d+c\d+$", "", name)
        with open(path, encoding="utf-8") as f:
            by_region.setdefault(region, []).append(json.load(f))
    return by_region


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", required=True, help="Geofabrik index-v1.json file")
    ap.add_argument("--entries", required=True, help="directory with the entry-*.json files of every release")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--count", type=int, default=256)
    args = ap.parse_args()

    with open(args.index, encoding="utf-8") as f:
        feats = json.load(f)["features"]
    parents = {f["properties"].get("parent") for f in feats}
    leaves = []
    for f in feats:
        p = f["properties"]
        pbf = (p.get("urls") or {}).get("pbf")
        if pbf and p["id"] not in parents:
            leaves.append({"id": p["id"].replace("/", "-"), "url": pbf})
    leaves.sort(key=lambda x: x["id"])

    entries = load_entries(args.entries)
    with ThreadPoolExecutor(max_workers=16) as ex:
        heads = list(ex.map(lambda x: head(x["url"]), leaves))

    now = time.time()
    candidates = []
    for leaf, (size, modified) in zip(leaves, heads):
        if size > MAX_BYTES:
            print(f"skip {leaf['id']}: {size / 1024**3:.1f} GB", file=sys.stderr)
            continue
        mine = entries.get(leaf["id"])
        if not mine:
            built = 0
            need = True
        else:
            built = min(e.get("built_at", 0) for e in mine)
            changed = any(e.get("source_modified") != modified for e in mine)
            need = now - built >= MAX_AGE and (changed or not modified)
        if need:
            candidates.append((built, leaf, size, modified))

    candidates.sort(key=lambda c: (c[0], c[1]["id"]))
    todo, total = [], 0
    for built, leaf, size, modified in candidates:
        if todo and total + size > BUDGET_BYTES:
            break
        total += size
        todo.append({"id": leaf["id"], "url": leaf["url"], "modified": modified})

    chunk = todo[args.offset:args.offset + args.count]
    print(f"{len(leaves)} regions, {len(candidates)} to refresh, {len(todo)} within budget, "
          f"this run: {len(chunk)}", file=sys.stderr)
    print(json.dumps({"include": chunk}))


if __name__ == "__main__":
    main()
