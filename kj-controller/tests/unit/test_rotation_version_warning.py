"""version_warning: the KJ ⚠ when a linked YouTube video's own title says it's a
variant (parody, shortened, live, …) the entry didn't ask for.

Stamped on every link (fresh download, reused download, manual link) and
cleared on relink/unlink. Uses a real MediaLibraryStore so the raw_original_name
→ YouTube title path is exercised end to end.
"""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from media_library import MediaLibraryStore
from rotation import RotationManager

SIMLISH_RAW = ("nfQpjCO9dbY__Black Lodge Karaoke__Katy Perry - Last Friday Night "
               "(VR Karaoke Simlish version from Sims 4).mp4")
SIMLISH_PATH = "/dl/youtube/Katy Perry - Last Friday Night (T.G.I.F.) [yt-nfQpjCO9dbY].mp4"
REGULAR_RAW = "abcdefghijk__Sing King__Katy Perry - Last Friday Night (Karaoke Version).mp4"
REGULAR_PATH = "/dl/youtube/Katy Perry - Last Friday Night [yt-abcdefghijk].mp4"
LOCAL_PATH = "/media/ssd/EDKARA-0758 - Katy Perry - Last Friday Night.mp4"


@pytest.fixture
def mgr(tmp_path):
    lib = MediaLibraryStore(str(tmp_path / "media_library.db"))
    lib.upsert({"media_id": "yt-nfQpjCO9dbY", "source": "youtube", "source_ref": "nfQpjCO9dbY",
                "artist": "Katy Perry", "title": "Last Friday Night (T.G.I.F.)",
                "raw_original_name": SIMLISH_RAW, "file_path": SIMLISH_PATH, "ext": ".mp4"})
    lib.upsert({"media_id": "yt-abcdefghijk", "source": "youtube", "source_ref": "abcdefghijk",
                "artist": "Katy Perry", "title": "Last Friday Night",
                "raw_original_name": REGULAR_RAW, "file_path": REGULAR_PATH, "ext": ".mp4"})
    lib.upsert({"media_id": "loc-1", "source": "local", "artist": "Katy Perry",
                "title": "Last Friday Night", "raw_original_name": SIMLISH_RAW,
                "file_path": LOCAL_PATH, "ext": ".mp4"})
    m = RotationManager(str(tmp_path / "rotation.db"))
    m.media = SimpleNamespace(index={}, media_library=lib)
    return m


def _warning(mgr, entry_id):
    raw = mgr.store.get_entry(entry_id)["version_warning"]
    return json.loads(raw) if raw else None


def test_link_youtube_parody_sets_warning(mgr):
    e = mgr.add_entry("Tim P & Nate L", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    w = _warning(mgr, e["id"])
    assert w["kind"] == "parody"
    assert w["kinds"] == ["parody"]
    assert w["youtube_title"] == "Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)"
    assert w["channel"] == "Black Lodge Karaoke"
    assert w["video_id"] == "nfQpjCO9dbY"
    assert "simlish" in w["phrases"]


def test_link_regular_youtube_no_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], REGULAR_PATH)
    assert _warning(mgr, e["id"]) is None


def test_link_non_youtube_no_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], LOCAL_PATH)
    assert _warning(mgr, e["id"]) is None


def test_missing_media_row_no_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], "/dl/youtube/unknown [yt-zzzzzzzzzzz].mp4")
    assert _warning(mgr, e["id"]) is None


def test_no_media_no_warning(tmp_path):
    m = RotationManager(str(tmp_path / "rotation.db"))
    e = m.add_entry("Ana", "Last Friday Night - Katy Perry")
    m.link_file(e["id"], SIMLISH_PATH)
    assert m.store.get_entry(e["id"])["version_warning"] is None


def test_empty_song_text_no_warning(mgr):
    e = mgr.add_entry("Ana", "")
    mgr.link_file(e["id"], SIMLISH_PATH)
    assert _warning(mgr, e["id"]) is None


def test_expected_song_already_asks_for_variant(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night (Simlish Version) - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    assert _warning(mgr, e["id"]) is None


def test_relink_clears_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    mgr.link_file(e["id"], REGULAR_PATH)
    assert _warning(mgr, e["id"]) is None


def test_unlink_clears_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    mgr.unlink_file(e["id"])
    assert _warning(mgr, e["id"]) is None


def test_complete_download_sets_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.set_download_status(e["id"], "youtube", "downloading", "dl-1")
    mgr.complete_download("dl-1", SIMLISH_PATH, title="Katy Perry - Last Friday Night")
    assert _warning(mgr, e["id"])["kind"] == "parody"


def test_complete_download_empty_song_text_uses_no_title_backfill(mgr):
    e = mgr.add_entry("Ana", "")
    mgr.set_download_status(e["id"], "youtube", "downloading", "dl-2")
    mgr.complete_download("dl-2", SIMLISH_PATH, title="Katy Perry - Last Friday Night")
    entry = mgr.store.get_entry(e["id"])
    assert entry["version_warning"] is None
    assert entry["song_artist"] == "Katy Perry - Last Friday Night"


def test_undo_keeps_version_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    mgr.add_entry("Bob", "Creep - Radiohead")
    mgr.undo()
    assert _warning(mgr, e["id"])["kind"] == "parody"


def test_set_playability_warning_leaves_version_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    mgr.store.set_playability_warning(e["id"], None)
    assert _warning(mgr, e["id"])["kind"] == "parody"


def test_rotation_listing_includes_version_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    row = next(r for r in mgr.get_rotation() if r["id"] == e["id"])
    assert json.loads(row["version_warning"])["kind"] == "parody"


def test_archive_carries_version_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    mgr.link_file(e["id"], SIMLISH_PATH)
    mgr.store.archive()
    conn = sqlite3.connect(mgr.store.db_path)
    (raw,) = conn.execute("SELECT version_warning FROM rotation_archive").fetchone()
    assert json.loads(raw)["kind"] == "parody"


def test_migration_adds_column(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE rotation_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                 "singer TEXT, song_artist TEXT, status TEXT, notes TEXT, position INTEGER, "
                 "file_path TEXT, duration INTEGER, created_at TEXT, updated_at TEXT)")
    conn.commit()
    conn.close()
    m = RotationManager(str(db))
    cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(rotation_entries)")}
    assert "version_warning" in cols
    assert m.get_rotation() == []


def test_add_entry_with_file_path_sets_warning(mgr):
    """Library pick of an already-downloaded YouTube file (/rotation/add with
    file_path, approving a source_type=local request) never calls link_file."""
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry", file_path=SIMLISH_PATH)
    assert _warning(mgr, e["id"])["kind"] == "parody"


def test_add_entry_without_file_path_no_warning(mgr):
    e = mgr.add_entry("Ana", "Last Friday Night - Katy Perry")
    assert _warning(mgr, e["id"]) is None
