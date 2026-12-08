# kj-controller/tests/unit/test_library_archive.py
"""Remove-from-library: archive a master-drive song with a reason."""
import json
import os
import unicodedata

import pytest

import library_archive
from catalog import ExternalCatalog

SONGS = [
    "HyperMule/DCK/DCK384-04 - Boyband Example - Quiet Outro Song.zip",
    "HyperMule/SC/SC8123-04 - ABBA - SOS.zip",
    "HyperMule/SC/SC9000-01 - Céline Dion - Pour que tu m'aimes.zip",
]


@pytest.fixture
def drive(tmp_path):
    """A fake library drive with real files, its manifest, a built catalog
    and a config pointing at all of it."""
    mount = tmp_path / "Nomad4TBOne"
    paths = []
    for rel in SONGS:
        p = mount / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"zipbytes-" + rel.encode())
        paths.append(str(p))
    manifest = tmp_path / "manifest.txt"
    manifest.write_text("\n".join(paths) + "\n", encoding="utf-8")
    cfg = {
        "external_catalog_db": str(tmp_path / "cat.db"),
        "external_media_mount": str(mount),
        "library_archive_log": str(tmp_path / "kjdata" / "library-archive.jsonl"),
    }
    cat = ExternalCatalog(cfg)
    cat.build_from_file_list(str(manifest))
    yield {"cfg": cfg, "cat": cat, "mount": mount, "paths": paths,
           "manifest": str(manifest), "tmp": tmp_path}
    cat.close()


def _fts_rowids(cat, term):
    """Rowids the FTS index itself returns (orphan postings included)."""
    return [r[0] for r in cat._get_conn().execute(
        "SELECT rowid FROM media_fts WHERE media_fts MATCH ?", (term,))]


def test_archive_moves_file_records_reason_and_unindexes(drive):
    cfg, cat, src = drive["cfg"], drive["cat"], drive["paths"][0]
    assert cat.search("quiet outro")

    rec = library_archive.archive_song(src, "  goes quiet at 3:05  ", cfg, catalog=cat)

    # File moved (not deleted), into the archive folder, same relative path.
    assert not os.path.exists(src)
    expected = os.path.join(str(drive["mount"]), "Nomad Library Archive", SONGS[0])
    assert rec["archive_path"] == expected
    assert open(expected, "rb").read().startswith(b"zipbytes-")
    # Reason recorded in the ledger and in a sidecar next to the file.
    assert rec["reason"] == "goes quiet at 3:05"
    assert rec["artist"] == "Boyband Example" and rec["disc_id"] == "DCK384-04"
    ledger = library_archive.read_log(cfg)
    assert len(ledger) == 1 and ledger[0]["original_path"] == src
    side = json.load(open(expected + ".removed.json"))
    assert side["reason"] == "goes quiet at 3:05"
    # Gone from search, with NO orphan FTS postings or trigram rows.
    assert cat.search("quiet outro") == []
    assert _fts_rowids(cat, "quiet") == []
    assert cat._get_conn().execute(
        "SELECT COUNT(*) FROM media_trigram WHERE norm_text MATCH 'quiet'").fetchone()[0] == 0
    assert cat.count() == 2
    # The other songs still search, and the delete trigger was restored.
    assert cat.search("abba sos")
    assert cat._get_conn().execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='media_ad'").fetchone()
    assert "warnings" not in rec


def test_rebuild_from_manifest_does_not_bring_it_back(drive):
    cfg, cat = drive["cfg"], drive["cat"]
    library_archive.archive_song(drive["paths"][0], "bad track", cfg, catalog=cat)
    cat.build_from_file_list(drive["manifest"],
                             skip_paths=library_archive.archived_paths(cfg))
    assert cat.count() == 2
    assert cat.search("quiet outro") == []


def test_archive_nfd_catalog_path_with_nfc_click(drive):
    cfg, cat = drive["cfg"], drive["cat"]
    nfc = unicodedata.normalize("NFC", drive["paths"][2])
    rec = library_archive.archive_song(nfc, "duplicate", cfg, catalog=cat)
    assert rec["title"].startswith("Pour que")
    assert cat.search("pour que tu") == []


@pytest.mark.parametrize("reason", ["", "   ", None])
def test_reason_is_required(drive, reason):
    with pytest.raises(library_archive.ArchiveError) as e:
        library_archive.archive_song(drive["paths"][0], reason, drive["cfg"], catalog=drive["cat"])
    assert e.value.status == 400
    assert os.path.exists(drive["paths"][0])


def test_reason_length_capped(drive):
    with pytest.raises(library_archive.ArchiveError):
        library_archive.archive_song(drive["paths"][0], "x" * 2001, drive["cfg"])


def test_refuses_paths_off_the_drive(drive, tmp_path):
    outside = tmp_path / "elsewhere.zip"
    outside.write_bytes(b"x")
    with pytest.raises(library_archive.ArchiveError) as e:
        library_archive.archive_song(str(outside), "why", drive["cfg"])
    assert e.value.status == 403
    traversal = os.path.join(str(drive["mount"]), "..", "elsewhere.zip")
    with pytest.raises(library_archive.ArchiveError) as e:
        library_archive.archive_song(traversal, "why", drive["cfg"])
    assert e.value.status == 403
    assert outside.exists()


def test_missing_file_is_404(drive):
    with pytest.raises(library_archive.ArchiveError) as e:
        library_archive.archive_song(
            os.path.join(str(drive["mount"]), "HyperMule", "nope.zip"), "why", drive["cfg"])
    assert e.value.status == 404


def test_already_archived_file_is_refused(drive):
    rec = library_archive.archive_song(drive["paths"][1], "dup", drive["cfg"], catalog=drive["cat"])
    with pytest.raises(library_archive.ArchiveError) as e:
        library_archive.archive_song(rec["archive_path"], "again", drive["cfg"])
    assert e.value.status == 409


def test_name_clash_in_archive_gets_a_suffix(drive):
    cfg = drive["cfg"]
    first = library_archive.archive_song(drive["paths"][1], "one", cfg)
    # Same path shows up again (e.g. re-copied onto the drive) and is removed again.
    with open(drive["paths"][1], "wb") as f:
        f.write(b"again")
    second = library_archive.archive_song(drive["paths"][1], "two", cfg)
    assert first["archive_path"] != second["archive_path"]
    assert os.path.exists(first["archive_path"]) and os.path.exists(second["archive_path"])
    assert "(removed " in second["archive_path"]


def test_ledger_failure_puts_the_file_back(drive, monkeypatch):
    cfg = drive["cfg"]
    # A directory where the ledger file should be makes the append fail.
    os.makedirs(cfg["library_archive_log"])
    with pytest.raises(library_archive.ArchiveError) as e:
        library_archive.archive_song(drive["paths"][0], "why", cfg, catalog=drive["cat"])
    assert e.value.status == 500
    assert os.path.exists(drive["paths"][0])
    assert drive["cat"].search("quiet outro")  # still indexed


def test_torn_ledger_line_does_not_swallow_next_record(drive):
    cfg = drive["cfg"]
    os.makedirs(os.path.dirname(cfg["library_archive_log"]))
    with open(cfg["library_archive_log"], "w") as f:
        f.write('{"original_path": "/torn"')  # no newline, no closing brace
    library_archive.archive_song(drive["paths"][1], "dup", cfg)
    assert drive["paths"][1] in library_archive.archived_paths(cfg)


def test_no_drive_configured(tmp_path):
    with pytest.raises(library_archive.ArchiveError):
        library_archive.archive_song(str(tmp_path / "a.zip"), "why", {})


def test_read_log_skips_bad_lines(tmp_path):
    log = tmp_path / "l.jsonl"
    log.write_text('{"original_path": "/a"}\nnot json\n\n{"catalog_path": "/b"}\n')
    cfg = {"library_archive_log": str(log)}
    assert len(library_archive.read_log(cfg)) == 2
    assert library_archive.archived_paths(cfg) == {"/a", "/b"}


def test_remove_path_unknown_returns_none(drive):
    assert drive["cat"].remove_path("/nope.zip") is None
    assert drive["cat"].remove_path("") is None


# --- Route ---------------------------------------------------------------

@pytest.fixture
def archive_client(mock_config, drive):
    from app import create_app
    mock_config.update({
        "external_catalog_db": drive["cfg"]["external_catalog_db"],
        "external_media_mount": drive["cfg"]["external_media_mount"],
        "library_archive_log": drive["cfg"]["library_archive_log"],
        "external_file_list": drive["manifest"],
    })
    app = create_app(config=mock_config)
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c, app
    app.catalog.close()


def test_route_archives_and_rebuild_skips(archive_client, drive):
    client, app = archive_client
    r = client.post("/library/archive", json={"file_path": drive["paths"][0],
                                              "reason": "goes quiet"})
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["success"] and body["record"]["reason"] == "goes quiet"
    assert app.catalog.search("quiet outro") == []

    r = client.post("/catalog/build", json={})
    assert r.status_code == 200 and r.get_json()["count"] == 2
    assert app.catalog.search("quiet outro") == []


def test_route_errors(archive_client, drive):
    client, _ = archive_client
    r = client.post("/library/archive", json={"file_path": drive["paths"][0]})
    assert r.status_code == 400 and "why" in r.get_json()["error"]
    r = client.post("/library/archive", json={"reason": "x"})
    assert r.status_code == 400
    assert os.path.exists(drive["paths"][0])
