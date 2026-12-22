"""Replaced Nomad releases (gen's "Replaces Old" admin action).

Origin: NOMAD-0165 "This Is Me Smiling - So Excited to Sleep" (2023) was remade as
NOMAD-1986. The 4TB library drive keeps the old copy, so the box must hide it and move
queued singers onto the remake.
"""
import json
import os
import types

import pytest

import release_replacements as rr
import scripts.sync_masters as sm

OLD = "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4"
NEW = "NOMAD-1986 - This Is Me Smiling - So Excited to Sleep.mp4"
MANIFEST = {"version": 1, "replacements": [
    {"old": "NOMAD-0165", "new": "NOMAD-1986", "artist": "This Is Me Smiling", "title": "So Excited to Sleep"},
]}


@pytest.fixture
def cfg(tmp_path):
    masters = tmp_path / "NOMAD-720p"
    masters.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    return {
        "master_sync_dest": str(masters),
        "release_replacements_file": str(tmp_path / "release-replacements.json"),
        "_library": str(library),
    }


def write_manifest(cfg, data=MANIFEST):
    with open(cfg["release_replacements_file"], "w") as fh:
        json.dump(data, fh)
    # Different content in the same second must still be re-read.
    st = os.stat(cfg["release_replacements_file"])
    os.utime(cfg["release_replacements_file"], ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def touch(folder, name):
    path = os.path.join(folder, name)
    open(path, "wb").close()
    return path


class TestManifest:
    def test_no_manifest_means_nothing_replaced(self, cfg):
        assert rr.load_map(cfg) == {}
        assert rr.superseded_by(OLD, cfg) is None

    def test_loads_and_reloads_on_change(self, cfg):
        write_manifest(cfg)
        assert rr.load_map(cfg) == {"NOMAD-0165": "NOMAD-1986"}
        write_manifest(cfg, {"replacements": []})
        assert rr.load_map(cfg) == {}

    def test_ignores_malformed_entries_and_files(self, cfg):
        write_manifest(cfg, {"replacements": [
            {"old": "NOMAD", "new": "NOMAD-1"}, {"old": "NOMAD-0001", "new": "NOMAD-0001"},
            {"old": "NOMAD-0002"}, {"old": "NOMAD-0003", "new": "NOMAD-0004"},
        ]})
        assert rr.load_map(cfg) == {"NOMAD-0003": "NOMAD-0004"}
        with open(cfg["release_replacements_file"], "w") as fh:
            fh.write("{not json")
        os.utime(cfg["release_replacements_file"], ns=(1, 1))
        assert rr.load_map(cfg) == {}

    def test_default_path_is_next_to_rotation_db_not_in_the_mirror(self, tmp_path):
        config = {"rotation_db_path": str(tmp_path / "kj" / "rotation.db"),
                  "master_sync_dest": str(tmp_path / "NOMAD-720p")}
        assert rr.manifest_path(config) == str(tmp_path / "kj" / "release-replacements.json")
        assert rr.manifest_path({"rotation_db_path": ":memory:", "download_folder": "/d"}) == \
            "/d/release-replacements.json"


class TestMatching:
    def test_matches_only_the_exact_code(self, cfg):
        write_manifest(cfg)
        assert rr.superseded_by(f"/x/{OLD}", cfg) == "NOMAD-1986"
        assert rr.superseded_by("/x/NOMAD-01650 - Other - Song.mp4", cfg) is None
        assert rr.superseded_by("/x/NOMAD-0166 - Other - Song.mp4", cfg) is None
        assert rr.superseded_by("/x/Some Song.mp4", cfg) is None
        assert rr.superseded_by("", cfg) is None

    def test_drop_superseded_filters_any_path_field(self, cfg):
        write_manifest(cfg)
        rows = [{"path": f"/lib/{OLD}"}, {"filename": OLD}, {"file_path": f"/m/{NEW}"}, {"title": "x"}]
        assert rr.drop_superseded(rows, cfg) == [{"file_path": f"/m/{NEW}"}, {"title": "x"}]

    def test_drop_superseded_groups_filters_divebar_tracks(self, cfg):
        import divebar
        write_manifest(cfg)
        groups = divebar.group_results([
            {"artist": "This Is Me Smiling", "title": "So Excited to Sleep", "brand_code": "NOMAD",
             "drive_path": f"Nomad Karaoke/MP4-720p/{OLD}"},
            {"artist": "This Is Me Smiling", "title": "So Excited to Sleep", "brand_code": "NOMAD",
             "drive_path": f"Nomad Karaoke/MP4-720p/{NEW}"},
            {"artist": "Other", "title": "Song", "drive_path": "Nomad Karaoke/MP4/NOMAD-0165 - Other.mp4"},
            {"artist": "Kept", "title": "Song", "drive_path": "Community/KEPT-0001 - Kept - Song.mp4"},
        ])
        out = rr.drop_superseded_groups(groups, cfg)
        assert [(g["artist"], [t["drive_path"].rsplit("/", 1)[-1] for t in g["tracks"]]) for g in out] == [
            ("This Is Me Smiling", [NEW]),
            ("Kept", ["KEPT-0001 - Kept - Song.mp4"]),
        ]
        assert rr.drop_superseded_groups(None, cfg) is None

    def test_drop_superseded_is_a_no_op_without_manifest(self, cfg):
        rows = [{"path": OLD}]
        assert rr.drop_superseded(rows, cfg) is rows

    def test_resolve_prefers_the_new_file_when_it_has_arrived(self, cfg):
        write_manifest(cfg)
        old = touch(cfg["_library"], OLD)
        assert rr.resolve(old, cfg) == old  # new master not here yet: keep the old one
        new = touch(cfg["master_sync_dest"], NEW)
        assert rr.resolve(old, cfg) == new
        assert rr.resolve(new, cfg) == new


class FakeStore:
    def __init__(self, entries):
        self.entries = entries

    def get_entries(self):
        return [e for e in self.entries if e["status"].lower() not in ("done", "left")]


class FakeRotation:
    def __init__(self, entries, fail_ids=()):
        self.store = FakeStore(entries)
        self.linked, self.fail_ids = [], set(fail_ids)

    def link_file(self, entry_id, path):
        if entry_id in self.fail_ids:
            raise RuntimeError("db locked")
        self.linked.append((entry_id, path))


class TestRelinkRotation:
    def test_moves_only_waiting_entries(self, cfg):
        write_manifest(cfg)
        old = touch(cfg["_library"], OLD)
        new = touch(cfg["master_sync_dest"], NEW)
        rot = FakeRotation([
            {"id": 1, "status": "Up Next", "file_path": old},
            {"id": 2, "status": "Waiting", "file_path": old},
            {"id": 3, "status": "Now Singing", "file_path": old},
            {"id": 4, "status": "Done", "file_path": old},
            {"id": 5, "status": "Waiting", "file_path": None},
            {"id": 6, "status": "Waiting", "file_path": "/lib/NOMAD-0166 - Other - Song.mp4"},
        ])
        changes = rr.relink_rotation(rot, cfg)
        assert rot.linked == [(1, new), (2, new)]
        assert [c["id"] for c in changes] == [1, 2]

    def test_waits_for_the_new_master(self, cfg):
        write_manifest(cfg)
        rot = FakeRotation([{"id": 1, "status": "Up Next", "file_path": f"/lib/{OLD}"}])
        assert rr.relink_rotation(rot, cfg) == []

    def test_one_failure_does_not_stop_the_rest(self, cfg):
        write_manifest(cfg)
        touch(cfg["master_sync_dest"], NEW)
        rot = FakeRotation([{"id": 1, "status": "Up Next", "file_path": f"/l/{OLD}"},
                            {"id": 2, "status": "Up Next", "file_path": f"/l/{OLD}"}], fail_ids={1})
        assert [c["id"] for c in rr.relink_rotation(rot, cfg)] == [2]


class TestRoutes:
    def test_link_swaps_to_the_remake_and_apply_relinks(self, flask_app, flask_test_client, tmp_path, monkeypatch):
        cfg = flask_app.kj_config
        masters = tmp_path / "masters"
        masters.mkdir()
        cfg["master_sync_dest"] = str(masters)
        cfg["release_replacements_file"] = str(tmp_path / "rr.json")
        write_manifest(cfg)
        old = touch(cfg["download_folder"], OLD)
        new = touch(str(masters), NEW)

        rot = flask_app.rotation
        entry_id = rot.add_entry("Andrew", "This Is Me Smiling - So Excited to Sleep")
        entry_id = entry_id if isinstance(entry_id, int) else rot.store.get_entries()[-1]["id"]
        rot.store.link_file(entry_id, old, None)  # linked before the replacement existed

        resp = flask_test_client.post("/library/replacements/apply")
        assert resp.status_code == 200
        assert [c["new"] for c in resp.get_json()["changes"]] == [new]
        assert rot.store.get_entry(entry_id)["file_path"] == new

        import routes
        gate = types.SimpleNamespace(verdict={"overall_ok": True})
        monkeypatch.setattr(routes, "_playability_gate", lambda path: gate)
        monkeypatch.setattr(routes, "_enqueue_tier2", lambda *a: None)
        rot.store.link_file(entry_id, old, None)
        resp = flask_test_client.post("/rotation/link", json={"id": entry_id, "file_path": old})
        assert resp.status_code == 200, resp.get_json()
        assert rot.store.get_entry(entry_id)["file_path"] == new

        assert flask_test_client.get("/library/replacements").get_json() == {
            "replacements": {"NOMAD-0165": "NOMAD-1986"}}


class TestSyncManifest:
    def _cfg(self, tmp_path):
        return {
            "master_sync_source": "gs://bucket/files/Nomad Karaoke/MP4-720p/",
            "master_sync_dest": str(tmp_path / "NOMAD-720p"),
            "master_sync_enabled": True,
            "master_sync_delete_removed": False,
            "release_replacements_file": str(tmp_path / "rr.json"),
        }

    def _run(self, tmp_path, monkeypatch, cat_result, posts):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if cmd[1:3] == ["storage", "cat"]:
                return cat_result
            os.makedirs(tmp_path / "NOMAD-720p", exist_ok=True)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(sm.subprocess, "run", fake_run)

        class Resp:
            def json(self):
                return {"changes": [{"id": 1}]}

        fake_requests = types.SimpleNamespace(post=lambda url, **kw: posts.append(url) or Resp())
        return sm.run_sync(self._cfg(tmp_path), requests_lib=fake_requests), calls

    def test_downloads_manifest_and_pokes_apply(self, tmp_path, monkeypatch):
        posts = []
        body = json.dumps(MANIFEST)
        out, calls = self._run(tmp_path, monkeypatch,
                               types.SimpleNamespace(returncode=0, stdout=body, stderr=""), posts)
        assert ["gcloud", "storage", "cat",
                "gs://bucket/files/Nomad Karaoke/release-replacements.json"] in calls
        assert (tmp_path / "rr.json").read_text() == body
        assert out["replacements_changed"] is True and out["relinked"] == 1
        assert posts == ["http://127.0.0.1:5001/library/replacements/apply"]

        posts.clear()
        out, _ = self._run(tmp_path, monkeypatch,
                           types.SimpleNamespace(returncode=0, stdout=body, stderr=""), posts)
        assert out["replacements_changed"] is False and posts == []

    @pytest.mark.parametrize("result", [
        types.SimpleNamespace(returncode=1, stdout="", stderr="No URLs matched"),
        types.SimpleNamespace(returncode=0, stdout="<html>", stderr=""),
        types.SimpleNamespace(returncode=0, stdout='{"replacements": "x"}', stderr=""),
    ])
    def test_a_failed_read_keeps_the_previous_copy(self, tmp_path, monkeypatch, result):
        (tmp_path / "rr.json").write_text(json.dumps(MANIFEST))
        posts = []
        out, _ = self._run(tmp_path, monkeypatch, result, posts)
        assert out["error"] is None and out["replacements_changed"] is False
        assert json.loads((tmp_path / "rr.json").read_text()) == MANIFEST

    def test_vocals_view_never_touches_the_manifest(self):
        assert sm._vocals_config_view({"master_sync_source": "gs://b/x/"})["release_replacements_enabled"] is False
