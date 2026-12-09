"""Tests for variant_titles — the variant-version title classifier.

The fixture (tests/fixtures/variant_titles.jsonl) is the contract: real
KaraokeNerds/YouTube title pairs from the 2026-12-08 data study (hand-checked)
plus hand-written traps. Titles only, no lyrics.
"""
import json
import os

import pytest

import variant_titles as vt

_FIXTURE = os.path.join(os.path.dirname(__file__), "..", "fixtures", "variant_titles.jsonl")


def _rows():
    with open(_FIXTURE, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


_YT_ROWS = [r for r in _rows() if "youtube_title" in r]
_Q_ROWS = [r for r in _rows() if "qualifier_title" in r]


@pytest.mark.parametrize("row", _YT_ROWS, ids=lambda r: r["youtube_title"][:60])
def test_fixture_contradictions(row):
    tags = vt.contradiction(row["youtube_title"], row["expected"], ignore_text=row["ignore"])
    assert {t.kind for t in tags} == set(row["want"])


@pytest.mark.parametrize("row", _Q_ROWS, ids=lambda r: r["qualifier_title"][:60])
def test_fixture_qualifiers(row):
    tags = vt.variant_tags(row["qualifier_title"], segment="qualifiers")
    assert {t.kind for t in tags} == set(row["want"])


def test_fixture_covers_every_kind():
    seen = {k for r in _rows() for k in r["want"]}
    assert seen == set(vt.KINDS)


def test_fold_pitch_spacing():
    assert "pitch -5" in vt.fold("Cynic (Pitch - 5)")
    assert "pitch +4" in vt.fold("Maybe This Time (pitch + 4)")


def test_fold_accents_and_quotes():
    assert vt.fold("Acústico Don’t") == "acustico don't"


def test_main_title_never_counts_for_qualifiers():
    assert vt.variant_tags("Live Forever (Karaoke)", segment="qualifiers") == []
    assert vt.variant_tags("Short People", segment="qualifiers") == []


def test_named_artist_cover_suppressed_unless_expected_artist():
    yt = "Placebo - Running Up That Hill [Karaoke] [Kate Bush Cover]"
    assert vt.contradiction(yt, "Placebo - Running Up That Hill") == []
    assert [t.kind for t in vt.contradiction(yt, "Kate Bush - Running Up That Hill")] == ["cover"]


def test_style_cover_always_counts():
    tags = vt.contradiction("Leo Moracchioli - Ghostbusters (metal cover)",
                            "Leo Moracchioli - Ghostbusters")
    assert [t.kind for t in tags] == ["cover"]


def test_ignore_text_drops_brand_words():
    assert vt.contradiction("Song - Thing - Punk Media Karaoke", "Song - Thing",
                            ignore_text="Punk Media Karaoke") == []


def test_none_and_empty_inputs():
    assert vt.variant_tags(None) == []
    assert vt.contradiction("", "") == []
    assert vt.contradiction(None, None) == []


def test_parse_youtube_raw_name():
    raw = ("nfQpjCO9dbY__Black Lodge Karaoke__Katy Perry - Last Friday Night "
           "(VR Karaoke Simlish version from Sims 4).mp4")
    assert vt.parse_youtube_raw_name(raw) == (
        "nfQpjCO9dbY", "Black Lodge Karaoke",
        "Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)")
    assert vt.parse_youtube_raw_name("EDKARA-0758 - Katy Perry - Last Friday Night.mp4") is None
    assert vt.parse_youtube_raw_name(None) is None
    assert vt.parse_youtube_raw_name("") is None


def test_primary_kind_order():
    tags = [vt.VariantTag("live", "live"), vt.VariantTag("parody", "simlish")]
    assert vt.primary_kind(tags) == "parody"
    assert vt.primary_kind([]) is None


def test_kinds_are_the_spec_list():
    assert vt.KINDS == ("parody", "short", "long", "live", "acoustic", "cover",
                        "remix", "partial", "key", "lyrics", "superseded")


# --- Final-review fixes (2026-12-08) -----------------------------------------
# Production reads the download name, where utils.sanitize_filename_part turned
# | : / * ? " < > into "_" — the classifier must still see those separators.

@pytest.mark.parametrize("stored, kind", [
    ("SIMLISH_ Last Friday Night - Katy Perry karaoke", "parody"),
    ("Last Friday Night (Karaoke) _ Live", "live"),
    ("Last Friday Night (Karaoke) _Shortened_", "short"),
    ("Last Friday Night Short_Edit", "short"),
])
def test_sanitized_titles_still_classified(stored, kind):
    tags = vt.contradiction(stored, "Katy Perry - Last Friday Night")
    assert kind in {t.kind for t in tags}


def test_in_the_style_of_same_artist_is_not_a_cover():
    yt = "Toxic in the Style of Britney Spears karaoke video with lyrics (no lead vocal)"
    assert vt.contradiction(yt, "Britney Spears - Toxic") == []


def test_in_the_style_of_other_artist_is_a_cover():
    yt = "Anthony Vincent - Get Low (In the Style of Slipknot) (Custom Karaoke Video)"
    assert [t.kind for t in vt.contradiction(yt, "Anthony Vincent - Get Low")] == ["cover"]


@pytest.mark.parametrize("yt", [
    "Some Song (Lead Vocal Removed)",
    "Some Song - Karaoke (no lead vocals)",
    "Some Song (without lead vocal)",
])
def test_lead_vocal_boilerplate_is_not_partial(yt):
    assert vt.contradiction(yt, "Some Band - Some Song") == []


@pytest.mark.parametrize("yt, typed", [
    ("Oasis - Live Forever (Karaoke Version)", "Oasis Live Forever"),
    ("Wings - Live and Let Die (Karaoke)", "Paul McCartney Live and Let Die"),
    ("Randy Newman - Short People (Karaoke)", "short people randy newman"),
])
def test_free_text_expected_cancels(yt, typed):
    assert vt.contradiction(yt, typed) == []


def test_channel_ignore_matches_whole_words_only():
    # "olive" contains "live" — a real (Live) label must still flag.
    tags = vt.contradiction("Artist - Song (Live)", "Artist - Song", ignore_text="Olive Karaoke")
    assert [t.kind for t in tags] == ["live"]
    assert vt.contradiction("Artist - Song - Live Karaoke Hits", "Artist - Song",
                            ignore_text="Live Karaoke Hits") == []
