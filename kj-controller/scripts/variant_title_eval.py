#!/usr/bin/env python3
"""Offline eval of variant_titles against a YouTube-titles dump.

Input: JSONL rows {"status": 200, "yt_title", "kn_artist", "kn_title", "brand",
"channel"} — one per KaraokeNerds community video (the 2026-12-08 data study
fetched these with YouTube Data API videos.list). Prints the flag rate, counts
per kind and a few random examples per kind, so the lexicon can be re-tuned
against fresh data instead of guessed.

Usage: python scripts/variant_title_eval.py yt_all.jsonl [examples_per_kind]
"""
import collections
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import variant_titles as vt  # noqa: E402


def main(path, per_kind=5):
    live = flagged = 0
    by_kind = collections.defaultdict(list)
    labelled = collections.Counter()
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("status") != 200:
                continue
            live += 1
            for k in {t.kind for t in vt.variant_tags(r["kn_title"], segment="qualifiers")}:
                labelled[k] += 1
            tags = vt.contradiction(
                r["yt_title"], f'{r["kn_artist"]} - {r["kn_title"]}',
                ignore_text=f'{r.get("brand") or ""} {r.get("channel") or ""}')
            if not tags:
                continue
            flagged += 1
            by_kind[vt.primary_kind(tags)].append(r)
    print(f"live videos {live}  flagged {flagged} ({100 * flagged / max(live, 1):.2f}%)")
    print("KN-labelled variants by kind:", dict(labelled.most_common()))
    rng = random.Random(1)
    for kind in vt.KINDS:
        rows = by_kind.get(kind) or []
        if not rows:
            continue
        print(f"\n== {kind}: {len(rows)}")
        for r in rng.sample(rows, min(per_kind, len(rows))):
            print(f'   {r["yt_title"][:90]}  || KN: {r["kn_artist"]} - {r["kn_title"]}'[:170])


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 5)
