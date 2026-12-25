#!/usr/bin/env python3
"""Replay every identify query singers have typed through two versions of the
matcher and print each query whose outcome (status, best song) changes.

Run on the NomadPC before shipping a song_identify.py change (copy both versions
under /var/tmp first; never edit the live checkout):

  nice ./venv/bin/python scripts/song_id_replay.py OLD_DIR NEW_DIR \\
      [--db song_id.db] [--log search_log.db]

OLD_DIR / NEW_DIR each hold a song_identify.py (its helpers, e.g. text_normalize,
come from OLD_DIR if present, else from this checkout). Avoid the daily catalog sync
(12:15 UTC): a rebuild mid-run would give the two versions different indexes. Read-only: opens both databases in read-only mode.
"""
import argparse
import importlib.util
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _key(r):
    b = r["best"]
    return r["status"], (b["artist"], b["title"]) if b else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("old_dir")
    ap.add_argument("new_dir")
    ap.add_argument("--db", default=os.path.join(HERE, "song_id.db"))
    ap.add_argument("--log", default=os.path.join(HERE, "search_log.db"))
    a = ap.parse_args()
    sys.path.insert(0, a.old_dir)
    sys.path.append(HERE)   # text_normalize etc. from this checkout if OLD_DIR lacks them
    old = _load("sid_old", os.path.join(a.old_dir, "song_identify.py")).SongIdentifier(a.db)
    new = _load("sid_new", os.path.join(a.new_dir, "song_identify.py")).SongIdentifier(a.db)
    if not (old.available and new.available):
        sys.exit(f"song_id.db not found at {a.db}: pass --db (nothing was compared)")
    log = sqlite3.connect(f"file:{a.log}?mode=ro", uri=True)
    queries = [q for (q,) in log.execute(
        "SELECT DISTINCT query FROM search_events WHERE type='identify' AND query IS NOT NULL")]
    changed = 0
    for q in queries:
        before, after = _key(old.identify(q)), _key(new.identify(q))
        if before != after:
            changed += 1
            print(json.dumps({"q": q, "old": before, "new": after}, ensure_ascii=False))
    print(f"{changed} of {len(queries)} queries changed")


if __name__ == "__main__":
    main()
