#!/usr/bin/env python3
"""Replay whole karaoke nights through Auto Order, old rules vs new.

Where ``auto_order_sim.py`` / ``auto_order_review.py`` look at single queue
snapshots, this harness re-plays a NIGHT: every song request arrives at its real
time, Auto Order re-runs on every new request (exactly as the KJ's auto mode
does), songs play for their real linked length plus a turnaround, and singers who
left (status Left) drop out at the moment they were marked Left. It reports how
long people actually waited:

  * first-song wait  = request -> start of their first song tonight
  * return wait      = max(request, end of their previous song) -> next start
    (only while they had a song queued; a song never sung counts up to when they
    left / the end of the night)

Both measured for songs after the first hour (the busy part of the night),
as p50 / p90 / max minutes. Songs by the KJ ("Andrew") are excluded: the KJ
bumps himself and only sings when it's quiet.

It also replays two made-up nights where 20 and 10 people walk in together at
23:30 while 8 regulars are mid-rotation (everyone keeps one song queued).

Usage:
    scp nomadpctunnel:~/kjdata/rotation.db /tmp/nomadpc_rotation_snapshot.db
    python3 scripts/auto_order_replay.py [--db /tmp/nomadpc_rotation_snapshot.db]

NOTE: ``rotation_archive.night_date`` is the date the night was ARCHIVED (when
the next night opened), not the date it happened; the table prints both.
Nothing here touches production — it only reads a DB snapshot.

Background + results: docs/archive/2026-12-13-new-singer-weave-plan.md
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "kj-controller"))

from auto_order import AutoOrderConfig, EntryView, compute_auto_order  # noqa: E402

DEFAULT_DB = "/tmp/nomadpc_rotation_snapshot.db"
TURNAROUND_MIN = 0.5
KJ_NAME = "andrew"


def _ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S") if s else None


def _members(singer, singers_json=None):
    if singers_json:
        try:
            names = json.loads(singers_json)
            if isinstance(names, list) and names:
                return tuple(str(m).strip().lower() for m in names)
        except (ValueError, TypeError):
            pass
    s = singer.lower().replace(" and ", " & ").replace("+", "&")
    return tuple(m.strip() for m in s.split("&") if m.strip()) or (singer.lower(),)


# ---------------------------------------------------------------------------
# Loading real nights
# ---------------------------------------------------------------------------

def load_night(db, table, night=None):
    """Return (requests, show_start, show_end) for one night."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    if table == "live":
        rows = conn.execute("SELECT * FROM rotation_entries ORDER BY created_at").fetchall()
    else:
        rows = conn.execute("SELECT * FROM rotation_archive WHERE night_date=? ORDER BY created_at",
                            (night,)).fetchall()
    conn.close()
    reqs = []
    for i, r in enumerate(rows):
        ms = _members(r["singer"], r["singers_json"])
        if r["status"] == "Cancelled" or KJ_NAME in ms:
            continue
        reqs.append(dict(id=i + 1, singer=r["singer"], members=ms, t=_ts(r["created_at"]),
                         dur=(r["duration"] or 240) / 60.0,
                         left=_ts(r["updated_at"]) if r["status"] == "Left" else None))
    done = [r for r in rows if r["done_at"] and KJ_NAME not in _members(r["singer"], r["singers_json"])]
    if not done:
        return None
    first = min(done, key=lambda r: r["position"])
    start = _ts(first["done_at"]) - timedelta(minutes=(first["duration"] or 240) / 60.0)
    end = max(_ts(r["done_at"]) for r in done)
    return reqs, start, end


def archived_nights(db):
    conn = sqlite3.connect(db)
    out = conn.execute(
        "SELECT night_date, MIN(created_at) FROM rotation_archive WHERE done_at IS NOT NULL "
        "GROUP BY night_date HAVING COUNT(*) >= 30 ORDER BY night_date").fetchall()
    conn.close()
    return out


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

def simulate(reqs, start, cfg, reactive=None):
    """Play a night. Returns (performance log, requests never sung)."""
    pending = sorted(reqs, key=lambda r: r["t"])
    queue, log = [], []          # queue[0] is next up (the song on stage isn't in it)
    sung, last_sang, first_req = {}, {}, {}
    recent_first = []
    t, singing_until, next_id = start, None, 100000

    def reorder(now):
        views, per_owner = [], {}
        for idx, q in enumerate(queue):
            ms = q["members"]
            waits = []
            for m in ms:
                ref = last_sang.get(m) or first_req.get(m)
                if ref:
                    waits.append((now - ref).total_seconds() / 60)
            here = max((now - first_req[m]).total_seconds() / 60 for m in ms if m in first_req)
            owner = q["singer"].lower()
            seq = per_owner.get(owner, 0)
            per_owner[owner] = seq + 1
            views.append(EntryView(
                id=q["id"], owner=owner, sung=min(sung.get(m, 0) for m in ms),
                wait_minutes=int(max(waits)) if waits else None, seq=seq, orig_index=idx,
                singer=q["singer"], members=ms, duration=q["dur"] * 60, here_minutes=here))
        res = compute_auto_order(views, cfg, recent_first=tuple(recent_first[-6:]))
        by_id = {q["id"]: q for q in queue}
        queue[:] = [by_id[i] for i in res.ordered_ids]

    def drop_left(now):
        queue[:] = [q for q in queue if not (q["left"] and q["left"] <= now)]

    while pending or queue or singing_until:
        if singing_until is None and queue and t >= start:
            drop_left(t)
            if queue:
                q = queue.pop(0)
                recent_first.append(all(sung.get(m, 0) == 0 for m in q["members"]))
                log.append(dict(q, start=t))
                singing_until = t + timedelta(minutes=q["dur"] + TURNAROUND_MIN)
                for m in q["members"]:
                    sung[m] = sung.get(m, 0) + 1
                    last_sang[m] = singing_until
                if reactive:
                    nr = reactive(q, singing_until)
                    if nr:
                        next_id += 1
                        nr["id"] = next_id
                        pending.append(nr)
                        pending.sort(key=lambda r: r["t"])
                continue
        next_arr = pending[0]["t"] if pending else datetime.max
        next_end = singing_until or (start if (queue and t < start) else datetime.max)
        if next_arr == datetime.max and next_end == datetime.max:
            break
        if next_arr <= next_end:
            t = max(t, next_arr)
            r = pending.pop(0)
            for m in r["members"]:
                first_req.setdefault(m, r["t"])
            queue.append(r)
            drop_left(t)
            reorder(t)
        else:
            t, singing_until = next_end, None
    sang = {entry["id"] for entry in log}
    return log, [r for r in reqs if r["id"] not in sang]


def waits(log, unsung, start, end):
    """(first-song waits, return waits) in minutes, for songs after the first hour."""
    first, ret = [], []
    prev_end, seen = {}, set()
    items = [(e["start"], e, True) for e in log]
    items += [(min(q["left"] or end, end), q, False) for q in unsung]
    for when, e, sang in sorted(items, key=lambda x: x[0]):
        ms = e["members"]
        is_first = not any(m in seen for m in ms)
        ready = e["t"] if is_first else max([e["t"]] + [prev_end[m] for m in ms if m in prev_end])
        if when >= start + timedelta(minutes=60):
            (first if is_first else ret).append(max(0.0, (when - ready).total_seconds() / 60))
        if sang:
            for m in ms:
                seen.add(m)
                prev_end[m] = when + timedelta(minutes=e["dur"] + TURNAROUND_MIN)
    return first, ret


def crowd_night(n_new, arrive_hm=(23, 30)):
    """8 regulars from 21:00; ``n_new`` people walk in together. Everyone keeps one
    song queued (re-requests 2 min after singing) until 01:30."""
    day = datetime(2026, 1, 1)
    reqs, i = [], 0
    for k in range(8):
        for j in range(2):
            i += 1
            reqs.append(dict(id=i, singer=f"Reg{k}", members=(f"reg{k}",),
                             t=day + timedelta(hours=21, minutes=4 * k + j), dur=4.0, left=None))
    arrive = day + timedelta(hours=arrive_hm[0], minutes=arrive_hm[1])
    for k in range(n_new):
        i += 1
        reqs.append(dict(id=i, singer=f"New{k}", members=(f"new{k}",),
                         t=arrive + timedelta(seconds=15 * k), dur=4.0, left=None))
    stop = day + timedelta(days=1, hours=1, minutes=30)

    def reactive(q, t_end):
        nt = t_end + timedelta(minutes=2)
        return None if nt > stop else dict(singer=q["singer"], members=q["members"], t=nt,
                                           dur=4.0, left=None)
    return reqs, day + timedelta(hours=21, minutes=5), stop, reactive


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _pct(xs, p):
    if not xs:
        return 0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def _fmt(xs):
    return f"{_pct(xs, .5):3.0f}/{_pct(xs, .9):3.0f}/{(max(xs) if xs else 0):3.0f}"


def policies():
    # The queue the simulator reorders excludes the song on stage, so the locked
    # head is one row shorter than on the device (rows 1-3 there include Now Singing).
    def cfg(**kw):
        c = AutoOrderConfig(always_lock=2, lock_head=4)
        for k, v in kw.items():
            setattr(c, k, v)
        return c
    return {
        "before 2026-12 (no weave)": cfg(newcomer_window=0, rate_fairness=False,
                                        max_wait_minutes=60, w_overdue=450.0),
        "current defaults": cfg(),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--no-synthetic", action="store_true")
    args = ap.parse_args()

    cases = []
    for label, first_created in archived_nights(args.db):
        cases.append((f"{first_created[:10]} (archive {label})", "archive", label, None))
    cases.append(("current night (live table)", "live", None, None))
    if not args.no_synthetic:
        cases += [("made-up: 20 arrive together", None, None, 20),
                  ("made-up: 10 arrive together", None, None, 10)]

    pols = policies()
    print("Minutes, as p50/p90/max. first = wait for a first song; return = wait for a "
          "next turn while queued.\n")
    print(f"{'night':<36}" + "".join(f"| {name:<28}" for name in pols))
    print(f"{'':<36}" + "".join(f"| {'first        return':<28}" for _ in pols))
    for name, table, label, crowd in cases:
        row = f"{name:<36}"
        for cfg in pols.values():
            if crowd:
                reqs, start, end, reactive = crowd_night(crowd)
                log, _uns = simulate([dict(r) for r in reqs], start, cfg, reactive)
                unsung = []
            else:
                loaded = load_night(args.db, table, label)
                if loaded is None:
                    break
                reqs, start, end = loaded
                log, unsung = simulate([dict(r) for r in reqs], start, cfg)
            f, r = waits(log, unsung, start, end)
            row += f"| {_fmt(f)}  {_fmt(r)}   "
        print(row)


if __name__ == "__main__":
    main()
