"""Search ordering with variant groups (PR 2, Task 6).

Plain query → the regular song first, each variant directly after it.
A query that asks for the variant ("short", "live", …) keeps today's order.
"""
import variant_titles
from routes import _group_search_results


def _song(artist, title, n_versions=1, seed="a"):
    tracks = [{"brand_code": f"B{i}", "brand_name": f"B{i}", "is_community": True,
               "youtube_url": f"https://www.youtube.com/watch?v={(seed + str(i)) * 11}"[:43]}
              for i in range(n_versions)]
    return {"title": title, "artist": artist, "tracks": tracks}


def _titles(groups):
    return [g["title"] for g in groups]


KP = "Katy Perry"


def test_plain_query_regular_first_variants_follow():
    # The short version has MORE versions, so today's sort would put it first.
    kn = [
        _song(KP, "Last Friday Night (Short Version)", 5, "s"),
        _song(KP, "Last Friday Night (Simlish Version)", 1, "m"),
        _song(KP, "Last Friday Night", 1, "p"),
    ]
    # Partial query: every title is only a prefix match, so today's sort falls
    # through to version count and would lead with the 5-version short cut.
    out = _titles(_group_search_results([], kn, query="last friday"))
    assert out[0] == "Last Friday Night"
    assert set(out[1:3]) == {"Last Friday Night (Short Version)", "Last Friday Night (Simlish Version)"}


def test_query_naming_the_variant_keeps_variant_first():
    kn = [
        _song(KP, "Last Friday Night", 1, "p"),
        _song(KP, "Last Friday Night (Short Version)", 5, "s"),
    ]
    out = _titles(_group_search_results([], kn, query="last friday night short"))
    assert out[0] == "Last Friday Night (Short Version)"


def test_variant_without_regular_sibling_stays_put():
    kn = [
        _song("Black Lodge", "Some Theme (Parody)", 4, "x"),
        _song("Other Artist", "Some Theme Song", 1, "y"),
    ]
    out = _titles(_group_search_results([], kn, query="some th"))
    assert out[0] == "Some Theme (Parody)"


def test_variant_of_other_artist_not_moved_next_to_unrelated_song():
    kn = [
        _song(KP, "Firework", 3, "f"),
        _song("Someone Else", "Firework (Live)", 1, "l"),
    ]
    # Different artist → different base key: the live cut is not a variant of
    # Katy Perry's song, so it keeps its place (more versions → first).
    kn[1] = _song("Someone Else", "Firework (Live)", 5, "l")
    out = _titles(_group_search_results([], kn, query="firew"))
    assert out[0] == "Firework (Live)"


def test_no_variants_order_unchanged():
    kn = [
        _song("Radiohead", "Creep", 4, "r"),
        _song("Stone Temple Pilots", "Creep", 2, "t"),
        _song("TLC", "Creep", 3, "c"),
    ]
    out = _group_search_results([], kn, query="creep")
    assert all(g["variant"] is None for g in out)
    assert _titles(out) == ["Creep"] * 3
    assert [g["artist"] for g in out] == ["Radiohead", "TLC", "Stone Temple Pilots"]


def test_mentions_kind():
    assert variant_titles.mentions_kind("last friday night short", "short")
    assert variant_titles.mentions_kind("creep live", "live")
    assert not variant_titles.mentions_kind("last friday night", "parody")


def test_variant_inserted_once_when_two_regular_groups_share_base():
    groups = [
        {"title": "A", "variant": None, "base_title_key": "k"},
        {"title": "A (Short Version)", "variant": "short", "base_title_key": "k"},
        {"title": "A [HM]", "variant": None, "base_title_key": "k"},
    ]
    from routes import _variants_after_regular
    out = [g["title"] for g in _variants_after_regular(groups, "a")]
    assert out.count("A (Short Version)") == 1
    assert out == ["A", "A (Short Version)", "A [HM]"]


def _foldable_titles(groups):
    return [g["title"] for g in groups if g.get("foldable")]


def test_moved_variants_are_marked_foldable():
    kn = [
        _song(KP, "Last Friday Night (Short Version)", 5, "s"),
        _song(KP, "Last Friday Night", 1, "p"),
    ]
    out = _group_search_results([], kn, query="last friday")
    assert _foldable_titles(out) == ["Last Friday Night (Short Version)"]


def test_variant_named_in_query_is_not_foldable_even_when_after_regular():
    # Final review I2: realistic counts put the regular first anyway; the
    # singer asked for "live", so it must stay a visible row.
    kn = [
        _song("Radiohead", "Creep", 6, "r"),
        _song("Radiohead", "Creep (Live)", 1, "l"),
    ]
    out = _group_search_results([], kn, query="creep live")
    assert _foldable_titles(out) == []


def test_file_quality_tag_does_not_block_matching_regular():
    """CodeRabbit: the regular local 'Creep [HM]' must still be the sibling."""
    def loc(title, n):
        return {"path": f"/m/{title}-{n}.mp4", "filename": f"Radiohead - {title}.mp4",
                "artist": "Radiohead", "title": title, "format": "mp4"}
    locals_ = [loc("Creep [HM]", 1), loc("Creep (Short Version)", 1), loc("Creep (Short Version)", 2)]
    out = _group_search_results(locals_, [], query="cre")
    assert [g["title"] for g in out][0].startswith("Creep [HM]")
    assert out[1].get("foldable") is True


def test_any_variant_tag_named_in_query_keeps_it_unfolded():
    kn = [
        _song("Acoustic Alchemy", "The Beautiful Game", 3, "g"),
        _song("Acoustic Alchemy", "The Beautiful Game (Live Acoustic)", 1, "h"),
    ]
    out = _group_search_results([], kn, query="the beautiful game acoustic")
    assert not any(g.get("foldable") for g in out)
