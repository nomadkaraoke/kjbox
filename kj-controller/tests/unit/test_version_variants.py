"""Variant tags on catalogue versions and search groups (PR 2, Task 5).

Additive fields only: ``variant_tags``/``variant`` per version, ``variant``/
``base_title_key`` per group. priority_rank and group keys must not change.
"""
import copy

import variant_titles
import version_priority
from routes import _group_search_results, _normalize_song_key


def _kn(title, brand="CC", url="https://www.youtube.com/watch?v=aaaaaaaaaaa"):
    return {"source": "kn", "kn": {"song_title": title, "song_artist": "Katy Perry",
                                   "brand_code": brand, "is_community": True,
                                   "youtube_url": url}}


def _local(title, youtube_title=None):
    return {"source": "local", "local": {"title": title, "artist": "Katy Perry",
                                         "filename": f"Katy Perry - {title}.mp4",
                                         "path": f"/x/{title}.mp4",
                                         "youtube_title": youtube_title}}


def _annotate(*versions):
    vs = list(versions)
    version_priority.annotate_versions(vs, {}, shape="kj_pick")
    return vs


def test_kn_simlish_qualifier_is_parody():
    (v,) = _annotate(_kn("Last Friday Night (Simlish Version)"))
    assert v["variant"] == "parody"
    assert v["variant_tags"] == ["parody"]


def test_kn_short_version():
    (v,) = _annotate(_kn("Blue Dawn (Short Version)"))
    assert v["variant"] == "short"


def test_real_title_bracket_is_not_a_variant():
    (v,) = _annotate(_kn("(Don't Fear) The Reaper"))
    assert v["variant"] is None
    assert v["variant_tags"] == []


def test_local_youtube_download_uses_stored_youtube_title():
    (v,) = _annotate(_local(
        "Last Friday Night (T.G.I.F.)",
        youtube_title="Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)"))
    assert v["variant"] == "parody"


def test_local_without_youtube_title():
    (v,) = _annotate(_local("Last Friday Night"))
    assert v["variant"] is None


def test_priority_rank_unchanged_by_variant_fields():
    vs = [_kn("Last Friday Night (Simlish Version)", brand="BLODGE"), _kn("Last Friday Night", brand="CC"),
          _local("Last Friday Night")]
    before = copy.deepcopy(vs)
    version_priority.annotate_versions(before, {}, shape="kj_pick")
    for v in before:
        v.pop("variant", None)
        v.pop("variant_tags", None)
    after = _annotate(*copy.deepcopy(vs))
    assert [v["priority_rank"] for v in after] == [v["priority_rank"] for v in before]


def test_base_title_strips_only_variant_qualifiers():
    assert variant_titles.base_title("Last Friday Night (Short Version)") == "Last Friday Night"
    assert variant_titles.base_title("A Bar Song - Parody") == "A Bar Song"
    assert variant_titles.base_title("Last Friday Night (T.G.I.F.)") == "Last Friday Night (T.G.I.F.)"
    assert variant_titles.base_title("(Don't Fear) The Reaper") == "(Don't Fear) The Reaper"


def _kn_song(title, brand="CC", url="https://www.youtube.com/watch?v=bbbbbbbbbbb"):
    return {"title": title, "artist": "Katy Perry",
            "tracks": [{"brand_code": brand, "brand_name": brand, "youtube_url": url,
                        "is_community": True}]}


def test_group_variant_and_base_title_key():
    groups = _group_search_results([], [
        _kn_song("Last Friday Night"),
        _kn_song("Last Friday Night (Short Version)", url="https://www.youtube.com/watch?v=ccccccccccc"),
    ])
    by_title = {g["title"]: g for g in groups}
    plain = by_title["Last Friday Night"]
    short = by_title["Last Friday Night (Short Version)"]
    assert plain["variant"] is None
    assert short["variant"] == "short"
    assert short["base_title_key"] == plain["base_title_key"] == _normalize_song_key("Katy Perry", "Last Friday Night")


def test_variant_version_sorts_after_regular_in_same_group():
    """A Simlish download linked under the plain song must never be the default."""
    simlish = _local("Last Friday Night",
                     youtube_title="Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)")
    regular = dict(_local("Last Friday Night"))
    regular["local"] = dict(regular["local"], path="/x/regular.mp4", filename="EDKARA-0758 - Katy Perry - Last Friday Night.mp4",
                            disc_id="EDKARA-0758")
    groups = _group_search_results([simlish["local"], regular["local"]], [])
    (g,) = groups
    assert g["versions"][0]["local"]["path"] == "/x/regular.mp4"
    assert g["versions"][-1]["variant"] == "parody"
    assert g["variant"] is None


def test_kj_pick_auto_pick_never_prefers_a_variant():
    """Final review C1: one-tap Request / auto-approve re-rank the snapshot.
    A community-folded Simlish local (rank 1000) must not beat the regular KN
    community track (rank 1006)."""
    from routes import _ranked_version_indices
    regular = _kn("Last Friday Night", brand="BLODGE2")
    simlish = _local("Last Friday Night (T.G.I.F.)",
                     youtube_title="Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)")
    simlish["local"]["is_community"] = True
    order = _ranked_version_indices([regular, simlish], {})
    assert order == [0, 1]


def test_kj_pick_all_variants_keeps_rank_order():
    from routes import _ranked_version_indices
    a = _kn("Song (Short Version)", brand="ZZZ")
    b = _kn("Song (Short Version)", brand="CC")
    order = _ranked_version_indices([a, b], {})
    assert order == [1, 0]   # CC (stated community) ranks first; both variants
