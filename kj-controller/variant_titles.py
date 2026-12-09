"""Variant-version title classifier.

Pure functions (no Flask / SQLite). Spots titles that describe a *variant* of a
song — parody, short/edited cut, live, cover, remix, part-only, key change,
unsure lyrics, superseded upload — rather than the regular version.

Two uses:
  * ``contradiction(youtube_title, expected_text)`` — the downloaded video's own
    YouTube title says it's a variant the request didn't ask for (KJ warning).
    Words in the expected song text cancel, so "Live Forever" is never "live".
  * ``variant_tags(title, segment="qualifiers")`` — a catalogue title labels
    itself a variant. Only bracket groups (never a leading one, which is part of
    real titles like "(Don't Fear) The Reaper") and a trailing " - suffix" count.

Tags are additive information only: nothing here may feed search/grouping keys,
normalisation or ranking. Contract: tests/fixtures/variant_titles.jsonl, built
from the 2026-12-08 data study (docs/superpowers/specs/2026-12-08-variant-versions-design.md).
"""

import re
import unicodedata
from collections import namedtuple

VariantTag = namedtuple("VariantTag", "kind phrase")

# Priority order: the first kind present is the "primary" one shown to people.
KINDS = ("parody", "short", "long", "live", "acoustic", "cover",
         "remix", "partial", "key", "lyrics", "superseded")

# Separators that start a qualifier inside a longer title.
_SEP = r"(?:^|[\(\[\-|,•:*/])\s*"


def _rx(*alts):
    return re.compile(r"(?<![\w])(?:" + "|".join(alts) + r")(?![\w])")


_RULES = {
    "parody": _rx(r"parody", r"simlish", r"misheard", r"wrong lyrics", r"but it says",
                  r"meme", r"ai generated"),
    "short": _rx(r"short(?:er)?(?: (?:version|edit|ver\.?|cut))?", r"shortened",
                 r"(?:severely )?trimmed", r"edit(?:ed)?", r"abridged", r"tv size"),
    "long": _rx(r"extended(?: version| mix| outro)?", r"long(?:er)? (?:version|ver\.?)",
                r"full version"),
    "live": re.compile(_SEP + r"live(?![\w])"
                       r"|(?<![\w])live (?:version|at|in|from|on|acoustic|arena|lounge|session|recording|tour|\d{4})(?![\w])"
                       r"|(?<![\w])(?:unplugged|en vivo|ao vivo)(?![\w])"),
    "acoustic": _rx(r"acoustic", r"acustico", r"piano version", r"stripped"),
    "remix": _rx(r"remix", r"mix", r"mash-?up", r"medley", r"megamix", r"nightcore",
                 r"sped up", r"slowed(?: \+ reverb)?", r"8[- ]?bit"),
    "partial": _rx(r"for (?:males|females|men|women|male|female)",
                   r"(?:male|female|fem|lead) (?:part|parts|lead|solo|vocal)s?(?: only)?",
                   r"solo (?:male|female)", r"solo version", r"part only",
                   r"sing (?:as|all parts|fem lead|male lead|female lead)",
                   r"(?:some )?vocals left(?: on)?", r"duet-ish"),
    "key": _rx(r"pitch [+-]\d+", r"(?:lower|higher|low|high) key", r"key of [a-g]",
               r"[+-]\d+ (?:semitones?|keys?)", r"dropped \d+[- ]semitones?"),
    "lyrics": _rx(r"unsure (?:of )?lyrics", r"(?:inaccurate|questionable|outdated|alt|alternate) lyrics",
                  r"lyrics may be wrong"),
    "superseded": _rx(r"update available", r"find the reupload", r"old version",
                      r"outdated(?! lyrics)", r"unlisted"),
}

# A plain "(Duet)"/"(Duet Version)" labels a catalogue version, and cancels on
# the expected side, but a YouTube title calling a duet a duet is not news.
_DUET = _rx(r"duet(?: version)?")

# "<X> cover": a style cover always counts; a named-artist cover only when the
# expected song credits that artist (otherwise KN already credits the coverer).
_COVER_RE = re.compile(r"((?:[\w'.&]+ ){0,3}[\w'.&]+) cover(?![\w])")
_STYLE_OF_RE = re.compile(r"(?<![\w])in the style of(?![\w])|(?<![\w])style cover(?![\w])")
_STYLE_VERSION_RE = re.compile(
    r"(?<![\w])(?:rock|metal|punk|reggae|bluegrass|jazz|country|norteno|banda|mariachi|"
    r"cumbia|ska|swing|orchestral|lofi|lo-fi|funk|synthwave) (?:version|arrangement)(?![\w])")
_COVER_STYLES = {"rock", "metal", "punk", "reggae", "bluegrass", "jazz", "country",
                 "norteno", "banda", "mariachi", "cumbia", "ska", "swing", "orchestral",
                 "lofi", "funk", "synthwave", "ai", "vocal", "style"}
_COVER_FILLER = {"a", "an", "the", "of"}

_BRACKET_RE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_YT_RAW_RE = re.compile(r"^([\w-]{11})__(.*?)__(.+?)(?:\.[A-Za-z0-9]{2,4})?$")


def fold(text):
    """Lowercase, accent-free, straight quotes; normalises "pitch - 5" and drops
    boilerplate "karaoke cover"/"instrumental cover"."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("’", "'").replace("‘", "'")
    s = re.sub(r"([+-])\s+(\d)", r"\1\2", s)
    s = re.sub(r"(?<![\w])(?:karaoke|instrumental) cover(?![\w])", "karaoke", s)
    return s


def _cover_tags(text, expected_folded=None):
    """Cover phrases in folded ``text``. ``expected_folded`` None = catalogue
    mode (any cover label counts)."""
    out = []
    for m in _STYLE_OF_RE.finditer(text):
        out.append(m.group(0))
    for m in _STYLE_VERSION_RE.finditer(text):
        out.append(m.group(0))
    for m in _COVER_RE.finditer(text):
        words = [w for w in m.group(1).split() if w not in _COVER_FILLER]
        if not words:
            continue
        if expected_folded is None or words[-1] in _COVER_STYLES:
            out.append(m.group(0))
            continue
        exp_words = set(re.findall(r"[\w'.&]+", expected_folded))
        if all(w in exp_words for w in words):
            out.append(m.group(0))
    return out


def _tags_in(text, *, duet=False, expected_folded=None):
    tags = []
    for kind in KINDS:
        if kind == "cover":
            tags += [VariantTag("cover", p) for p in _cover_tags(text, expected_folded)]
            continue
        for m in _RULES[kind].finditer(text):
            tags.append(VariantTag(kind, m.group(0).strip(" ([-|,:*/•")))
        if kind == "partial" and duet:
            tags += [VariantTag("partial", m.group(0)) for m in _DUET.finditer(text)]
    return tags


def _qualifier_segments(title):
    s = title.strip()
    segs = [m.group(1) for m in _BRACKET_RE.finditer(s) if m.start() > 0]
    base = _BRACKET_RE.sub(" ", s)
    if " - " in base:
        segs.append(base.rsplit(" - ", 1)[1])
    return segs


def variant_tags(text, *, segment="all"):
    """Variant tags in ``text``. ``segment="qualifiers"`` reads only bracket
    groups (not a leading one) and a trailing " - suffix"."""
    if not text:
        return []
    if segment == "qualifiers":
        tags = []
        for seg in _qualifier_segments(text):
            tags += _tags_in(fold(seg), duet=True)
        return tags
    return _tags_in(fold(text), duet=True)


def contradiction(youtube_title, expected_text, *, ignore_text=""):
    """Tags the YouTube title has whose kind the expected song text lacks.
    Phrases that occur in ``ignore_text`` (brand, channel) never count."""
    yt = fold(youtube_title)
    if not yt:
        return []
    exp = fold(expected_text)
    ign = fold(ignore_text)
    expected_kinds = {t.kind for t in _tags_in(exp, duet=True)}
    out = []
    for t in _tags_in(yt, expected_folded=exp):
        if t.kind in expected_kinds:
            continue
        if ign and t.phrase and t.phrase in ign:
            continue
        out.append(t)
    return out


def primary_kind(tags):
    kinds = {t.kind for t in tags or ()}
    return next((k for k in KINDS if k in kinds), None)


def parse_youtube_raw_name(raw):
    """``"<id>__<channel>__<title>.<ext>"`` (the pre-rename download name kept in
    media_library.raw_original_name) → ``(video_id, channel, title)``, else None."""
    if not raw:
        return None
    m = _YT_RAW_RE.match(raw.strip())
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3)
