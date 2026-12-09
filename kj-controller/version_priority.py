"""Brand-priority registry, alias resolution, and ranking for karaoke versions.

Used to surface the KJ's in-head version-quality rules in the kj_pick approval
card and the rotation Add/Link search dropdown. Community brands always rank
above commercial; within each tier, priority follows a configurable order.

Design spec: docs/archive/2026-05-22-choose-best-version-design.md
"""

import re

import variant_titles
from typing import Optional, Tuple

# (canonical_code, aliases_including_canonical, display_name)
# Order in these lists is the DEFAULT priority order (top wins).
# Config can re-order via kn_priority_community / kn_priority_commercial.
COMMUNITY_BRANDS = [
    ("CC",     ["CC", "CCK", "CCX", "CC Karaoke", "CC Karaoke X"], "CC Karaoke"),
    ("LC",     ["LC", "LEMMY", "Lemmy Caution"],                   "Lemmy Caution"),
    ("FBK",    ["FBK", "Funbox", "Funbox Karaoke"],                "Funbox Karaoke"),
    ("BELLY",  ["BELLY", "BellySings"],                            "BellySings"),
    ("NOMAD",  ["NOMAD", "Nomad", "Nomad Karaoke"],                "Nomad Karaoke"),
    ("FAKEY",  ["FAKEY", "FakeyOke"],                              "FakeyOke"),
    ("PMK",    ["PMK", "Punk Media Karaoke"],                      "Punk Media Karaoke"),
    ("OBSK",   ["OBSK", "ObsKure", "ObsKure Karaoke"],             "ObsKure Karaoke"),
    # high-frequency unlisted, ranked below KJ-stated brands
    ("SDK",    ["SDK", "SNDL", "SNDL Karaoke"],                    "SNDL Karaoke"),
    ("DBK",    ["DBK", "Deep Bench", "Deep Bench Karaoke"],        "Deep Bench Karaoke"),
]

COMMERCIAL_BRANDS = [
    ("KV",     ["KV", "KVD", "KCD", "Karaoke Version",
                "Karaoke Cloud Digitrax", "Karafun"],              "Karaoke Version"),
    ("SC",     ["SC", "Sound Choice"],                             "Sound Choice"),
    ("SBI",    ["SBI", "SBI Karaoke"],                             "SBI Karaoke"),
    ("SF",     ["SF", "Sunfly"],                                   "Sunfly"),
    ("CB",     ["CB", "CBD", "Chart Buster", "Chartbuster"],       "Chart Buster"),
    ("ZM",     ["ZM", "ZOOM", "Zoom"],                             "Zoom"),
    # high-frequency unlisted
    ("VS",     ["VS", "Vocal Star"],                               "Vocal Star"),
    ("SK",     ["SK", "Sing King"],                                "Sing King"),
    # "ME" / "PY" are the disc-id prefixes of the MR / PT digital-download
    # sets in the local library ("ME-01169", "PY-00234").
    ("MR",     ["MR", "ME", "Mr. Entertainer", "Mr Entertainer"],  "Mr. Entertainer"),
    ("PT",     ["PT", "PY", "Party Tyme"],                         "Party Tyme"),
    ("EK",     ["EK", "EDK", "EdKara", "EDKARA", "Easy Karaoke"],  "Easy Karaoke"),
]

COMMUNITY_DEFAULTS = [c for (c, _, _) in COMMUNITY_BRANDS]
COMMERCIAL_DEFAULTS = [c for (c, _, _) in COMMERCIAL_BRANDS]

# The "KJ-stated" brands: the producers the KJ has explicitly named as reliably
# high quality — everything listed ABOVE the "high-frequency unlisted" boundary
# in each registry list above. This is the SINGLE SOURCE OF TRUTH for "trusted"
# brands, consumed by the rotation Link search to collapse low-quality commercial
# noise. The high-frequency-but-unstated brands (VS/SK/MR/PT/EK; SDK/DBK) sit
# below the boundary and are NOT stated.
# See docs/archive/2026-05-22-choose-best-version-design.md.
COMMUNITY_STATED = frozenset(
    {"CC", "LC", "FBK", "BELLY", "NOMAD", "FAKEY", "PMK", "OBSK"})
COMMERCIAL_STATED = frozenset({"KV", "SC", "SBI", "SF", "CB", "ZM"})


def is_stated_brand(canonical, classification) -> bool:
    """True if ``canonical`` is a KJ-stated (reliably-high-quality) brand for its
    tier. Unknown brands (``canonical is None``) and the "unknown" classification
    are never stated.
    """
    if not canonical:
        return False
    if classification == "community":
        return canonical in COMMUNITY_STATED
    if classification == "commercial":
        return canonical in COMMERCIAL_STATED
    return False


# Module-level alias lookup table, built once on import.
# Maps alias.upper() -> (canonical, classification).
_ALIAS_TO_CANONICAL: dict = {}

for _canonical, _aliases, _display in COMMUNITY_BRANDS:
    for _alias in _aliases:
        _ALIAS_TO_CANONICAL[_alias.upper().strip()] = (_canonical, "community")

for _canonical, _aliases, _display in COMMERCIAL_BRANDS:
    for _alias in _aliases:
        _ALIAS_TO_CANONICAL[_alias.upper().strip()] = (_canonical, "commercial")


# Brand code -> human display name (for UI labels only; does NOT affect ranking).
# Seeded from the priority registry above, plus the highest-frequency community
# brands that aren't in the ranking lists (harvested from KaraokeNerds). This
# reproduces the human names the old live scrape showed now that our own catalog
# stores only the brand code. Unknown codes fall back to the code.
_EXTRA_DISPLAY_NAMES = {
    "IKV": "Imperfekt Karaoke",
    "ZP": "Zipper Karaoke",
    "JL311": "Rock Solid Karaoke",
    "CAR": "Caritas",
    "MKU": "Mobile Karaoke Unit",
    "VONAGAM": "Vonagam Karaoke",
    "GR": "ggnzla RECORDS",
    "HALJAM": "Hal Jam",
    "REEKIES": "Reekies Karaoke",
    "DJS": "DJ Sauly Karaoke",
}
_CODE_TO_DISPLAY = {c: d for (c, _a, d) in COMMUNITY_BRANDS + COMMERCIAL_BRANDS}
_CODE_TO_DISPLAY.update(_EXTRA_DISPLAY_NAMES)


def display_name_for(code):
    """Human display name for a brand code; the code itself if unknown."""
    if not code:
        return ""
    return _CODE_TO_DISPLAY.get(code.upper().strip(), code)


# Regex for extracting alpha-prefix brand code from a local disc_id.
# Stops at the first non-letter character so "KVD-22524" -> "KVD",
# "SC2411-08" -> "SC", "LEMMY-001" -> "LEMMY".
_DISC_ID_PREFIX_RE = re.compile(r'^([A-Z]+)')

# Regex for the YouTube-download filename pattern:
# VIDEOID__BrandName__Artist - Title.ext
# (Allows brand_name to contain spaces, punctuation, anything except __.)
_YT_FILENAME_RE = re.compile(r'^[^_]+__([^_]+?)__')


def _lookup_alias(raw):
    if not raw:
        return None
    key = raw.upper().strip()
    return _ALIAS_TO_CANONICAL.get(key)


def resolve_brand(
    *,
    disc_id: Optional[str] = None,
    filename: Optional[str] = None,
    brand_code: Optional[str] = None,
    brand_name: Optional[str] = None,
    is_community: Optional[bool] = None,
) -> Tuple[Optional[str], str]:
    """Resolve any of the available identifiers to (canonical_code, classification).

    Resolution order (first hit wins):
        1. brand_code  -> alias lookup
        2. brand_name  -> alias lookup
        3. disc_id     -> extract alpha prefix, alias lookup
        4. filename    -> match YT-download pattern, alias lookup on middle segment

    classification is one of: "community", "commercial", "unknown".

    is_community (when not None) overrides the classification — a community
    track tagged with a commercial brand_code still classifies as community.
    """
    # Precedence: brand_code wins outright if given (even unrecognized — KN
    # giving us a specific code we don't know is more reliable than guessing
    # via brand_name, which can collide on partial matches). Then brand_name.
    # Local-file paths (disc_id / filename) only consulted when neither
    # KN field is present, but DO fall through between themselves.
    hit = None
    if brand_code:
        hit = _lookup_alias(brand_code)
    elif brand_name:
        hit = _lookup_alias(brand_name)
    else:
        if disc_id:
            m = _DISC_ID_PREFIX_RE.match(disc_id.strip())
            if m:
                hit = _lookup_alias(m.group(1))
        if hit is None and filename:
            m = _YT_FILENAME_RE.match(filename.strip())
            if m:
                hit = _lookup_alias(m.group(1))

    if hit is None:
        if is_community is True:
            return (None, "community")
        if is_community is False:
            # KN said "not community" but we don't know the brand — treat
            # as unrecognized commercial so it still ranks in the commercial
            # tier (above pure-unknown).
            return (None, "commercial")
        return (None, "unknown")

    canonical, cls = hit
    if is_community is True:
        return (canonical, "community")
    if is_community is False and cls == "community":
        # An explicit non-community flag on a community-classified brand
        # would be self-contradictory; respect it and re-tag as commercial.
        return (canonical, "commercial")
    return (canonical, cls)


def canonical_brand_for_match(*, brand_code=None, brand_name=None,
                              disc_id=None, filename=None):
    """Return a stable uppercase brand key for cross-source matching.

    Used to cross-reference the same brand across local catalog, Karaoke Nerds
    and the Divebar GCS mirror, where the same brand can show up under codes of
    differing granularity (KN ``FBK`` vs mirror ``FBK204``) or only via the
    brand display name.

    Resolution: the registry canonical when ``resolve_brand`` recognises any
    identifier; otherwise the alpha prefix of ``brand_code``/``disc_id`` (so
    ``FBK204`` and ``KFN-1234`` fold to ``FBK``/``KFN``); otherwise the
    upper-cased brand name. Empty string when nothing usable is supplied.

    Unlike ``resolve_brand``, this never returns ``None`` — callers use it as a
    dict key, so a deterministic string (possibly empty) is required.
    """
    canonical, _ = resolve_brand(brand_code=brand_code, brand_name=brand_name,
                                 disc_id=disc_id, filename=filename)
    if canonical:
        return canonical
    # resolve_brand short-circuits on an unrecognized brand_code and never
    # consults the name. The brand name is more reliable than a code prefix
    # (e.g. mirror code "XYZ1" + name "Funbox Karaoke" should fold to FBK, not
    # "XYZ"), so try a name-only resolve before the alpha-prefix fallback.
    if brand_name:
        canon_name, _ = resolve_brand(brand_name=brand_name)
        if canon_name:
            return canon_name
    for raw in (brand_code, disc_id):
        m = _DISC_ID_PREFIX_RE.match((raw or "").upper().strip())
        if m:
            prefix = m.group(1)
            canon2, _ = resolve_brand(brand_code=prefix)
            return canon2 or prefix
    return (brand_name or "").strip().upper()


# --- Ranking ---
# Rank tier constants. See design spec § Section 1 Ranking.
TIER_COMMUNITY_BASE        = 0
TIER_COMMUNITY_UNKNOWN     = 1000
TIER_COMMERCIAL_BASE       = 2000
TIER_COMMERCIAL_UNKNOWN    = 3000
TIER_TOTAL_UNKNOWN         = 4000

SOURCE_TIEBREAKER_LOCAL    = 0
SOURCE_TIEBREAKER_DIVEBAR  = 1
SOURCE_TIEBREAKER_YOUTUBE  = 2

# Within one brand + source, a video file (MP4 etc.) beats a CD+G zip: the KJ
# almost always picks the MP4 when both exist (smoother, certainly for NOMAD's
# own releases). Packed under the source tiebreaker as source*3 + format, so
# the whole offset stays < 10 (the per-brand spacing) and a local CD+G still
# beats a not-yet-downloaded MP4 of the same brand.
FORMAT_TIEBREAKER_VIDEO    = 0
FORMAT_TIEBREAKER_CDG      = 1
_SOURCE_STRIDE             = 3

_CDG_FORMATS = {"cdg", "cdg+mp3", "zip", "mp3+g", "mp3g"}
_CDG_EXTENSIONS = (".zip", ".cdg")


def _priority_list(cfg, key, default):
    """Read a priority list from config; fall back to default if missing/empty."""
    value = (cfg or {}).get(key)
    if not value:
        return default
    return [str(c).upper().strip() for c in value if str(c).strip()]


def _source_tiebreaker(version):
    """Map a version dict (either kj_pick or rotation_search shape) to a
    source tiebreaker offset.
    """
    src = version.get("source")
    if src == "local":
        return SOURCE_TIEBREAKER_LOCAL
    if src == "divebar":
        return SOURCE_TIEBREAKER_DIVEBAR
    if src == "kn":
        kn = version.get("kn") or {}
        if (kn.get("divebar") or {}).get("file_id"):
            return SOURCE_TIEBREAKER_DIVEBAR
        return SOURCE_TIEBREAKER_YOUTUBE
    # rotation_search local-row shape (raw {path, disc_id, ...}): treat as local
    if version.get("path") and not version.get("source"):
        return SOURCE_TIEBREAKER_LOCAL
    # rotation_search kn-track shape (raw {brand_code, youtube_url, ...}):
    # divebar if cross-ref present, else youtube
    if (version.get("divebar") or {}).get("file_id"):
        return SOURCE_TIEBREAKER_DIVEBAR
    if version.get("youtube_url"):
        return SOURCE_TIEBREAKER_YOUTUBE
    return SOURCE_TIEBREAKER_YOUTUBE


def _format_tiebreaker(version):
    """FORMAT_TIEBREAKER_CDG for CD+G versions, else FORMAT_TIEBREAKER_VIDEO.

    Reads an explicit ``format`` (catalog rows: "cdg+mp3"; Divebar rows: "zip"/
    "cdg"/"mp4") and falls back to the file extension. Anything unrecognised —
    including every YouTube track — counts as video, so only a positively
    identified CD+G is demoted.
    """
    local = version.get("local") if version.get("source") == "local" else None
    src = local if isinstance(local, dict) else version
    fmt = (src.get("format") or "").lower().strip()
    if fmt in _CDG_FORMATS:
        return FORMAT_TIEBREAKER_CDG
    if not fmt or fmt == "unknown":
        name = (src.get("filename") or src.get("path") or "").lower()
        if name.endswith(_CDG_EXTENSIONS):
            return FORMAT_TIEBREAKER_CDG
    return FORMAT_TIEBREAKER_VIDEO


def _extract_brand_inputs(version):
    """Pull brand-resolution inputs from any of the supported version shapes."""
    src = version.get("source")
    if src == "local":
        local = version.get("local") or {}
        inputs = {"disc_id": local.get("disc_id"),
                  "filename": local.get("filename")}
        # Set when search matched this file to a community brand's release
        # (routes._fold_community_into_local) — rank it as community.
        if local.get("is_community") is True:
            inputs["is_community"] = True
        return inputs
    if src == "kn":
        kn = version.get("kn") or {}
        return {"brand_code": kn.get("brand_code"),
                "brand_name": kn.get("brand_name"),
                "is_community": kn.get("is_community")}
    if src == "divebar":
        return {"brand_code": version.get("brand_code"),
                "brand_name": version.get("brand_name"),
                "is_community": version.get("is_community")}
    # rotation_search shapes have no "source" key — use field presence.
    if version.get("path") or version.get("disc_id"):
        inputs = {"disc_id": version.get("disc_id"),
                  "filename": version.get("filename")}
        if version.get("is_community") is True:
            inputs["is_community"] = True
        return inputs
    return {"brand_code": version.get("brand_code"),
            "brand_name": version.get("brand_name"),
            "is_community": version.get("is_community")}


def rank_version(version, cfg) -> int:
    """Return a sortable integer rank for a version. Lower = better.

    See design spec § Section 1 Ranking for the tier layout.
    """
    inputs = _extract_brand_inputs(version)
    canonical, classification = resolve_brand(**inputs)
    tiebreaker = (_source_tiebreaker(version) * _SOURCE_STRIDE
                  + _format_tiebreaker(version))

    if classification == "community":
        if canonical is None:
            return TIER_COMMUNITY_UNKNOWN + tiebreaker
        priority_list = _priority_list(cfg, "kn_priority_community",
                                       COMMUNITY_DEFAULTS)
        try:
            idx = priority_list.index(canonical)
            return TIER_COMMUNITY_BASE + (idx * 10) + tiebreaker
        except ValueError:
            return TIER_COMMUNITY_UNKNOWN + tiebreaker

    if classification == "commercial":
        if canonical is None:
            return TIER_COMMERCIAL_UNKNOWN + tiebreaker
        priority_list = _priority_list(cfg, "kn_priority_commercial",
                                       COMMERCIAL_DEFAULTS)
        try:
            idx = priority_list.index(canonical)
            return TIER_COMMERCIAL_BASE + (idx * 10) + tiebreaker
        except ValueError:
            return TIER_COMMERCIAL_UNKNOWN + tiebreaker

    return TIER_TOTAL_UNKNOWN + tiebreaker


def annotate_versions(versions, cfg, *, shape="kj_pick"):
    """Mutate each version dict in `versions` to add four fields:
        priority_rank: int          (lower = better)
        priority_brand: str | None  (canonical code)
        priority_class: str         ("community" | "commercial" | "unknown")
        priority_stated: bool       (KJ-stated reliably-high-quality brand)

    shape controls how brand inputs are extracted:
        "kj_pick"                - versions in kj_pick snapshot format
                                   ({source: "local"|"kn", ...})
        "rotation_search_local"  - raw local-result dicts (path, disc_id, ...)
        "rotation_search_kn"     - raw KN track dicts
                                   (brand_code, brand_name, youtube_url,
                                    is_community, divebar?)
        "rotation_search_divebar"- raw Divebar GCS-mirror row dicts
                                   (source: "divebar", brand_code, brand_name,
                                    file_id, ...)
    """
    if not versions:
        return versions
    for v in versions:
        if shape == "rotation_search_local":
            inputs = {"disc_id": v.get("disc_id"),
                      "filename": v.get("filename")}
            if v.get("is_community") is True:
                inputs["is_community"] = True
        elif shape in ("rotation_search_kn", "rotation_search_divebar"):
            inputs = {"brand_code": v.get("brand_code"),
                      "brand_name": v.get("brand_name"),
                      "is_community": v.get("is_community")}
        else:
            inputs = _extract_brand_inputs(v)
        canonical, classification = resolve_brand(**inputs)
        v["priority_brand"] = canonical
        v["priority_class"] = classification
        v["priority_rank"] = rank_version(v, cfg)
        v["priority_stated"] = is_stated_brand(canonical, classification)
        # Human-readable brand name for singer-facing UIs ("Karaoke Version"
        # instead of "KV"). Falls back through the raw inputs when the brand
        # isn't in the registry, and stays "" when nothing is known.
        v["priority_display"] = (
            display_name_for(canonical)
            or (inputs.get("brand_name") or "")
            or display_name_for(inputs.get("brand_code"))
        )
        _annotate_variant(v, shape)
    return versions


def _variant_inputs(version, shape):
    """(title, artist, youtube_title) a version's variant label is read from.
    Raw KN tracks (rotation_search_kn) carry no title: their label comes from
    the song row instead."""
    if shape == "rotation_search_local":
        return version.get("title"), version.get("artist"), version.get("youtube_title")
    if shape in ("rotation_search_kn",):
        return None, None, None
    if shape == "rotation_search_divebar":
        return version.get("title"), version.get("artist"), None
    src = version.get("source")
    if src == "local":
        local = version.get("local") or {}
        return local.get("title"), local.get("artist"), local.get("youtube_title")
    if src == "kn":
        kn = version.get("kn") or {}
        return kn.get("song_title"), kn.get("song_artist"), None
    return version.get("title"), version.get("artist"), None


def _annotate_variant(version, shape):
    """Additive ``variant_tags`` (kinds, priority order) and ``variant`` (the
    primary kind or None). A catalogue title's own qualifier ("(Short
    Version)") counts; a local YouTube download also counts its original
    YouTube title, which the tidy-up rename may have dropped. Never feeds
    ranking or grouping."""
    title, artist, youtube_title = _variant_inputs(version, shape)
    kinds = {t.kind for t in variant_titles.variant_tags(title, segment="qualifiers")}
    if youtube_title:
        expected = f"{artist or ''} - {title or ''}"
        kinds |= {t.kind for t in variant_titles.contradiction(youtube_title, expected)}
    version["variant_tags"] = [k for k in variant_titles.KINDS if k in kinds]
    version["variant"] = version["variant_tags"][0] if version["variant_tags"] else None
