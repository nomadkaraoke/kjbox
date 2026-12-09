# Variant versions: KJ warning + clear singer labels — design

Date: 2026-12-08 · Repo: kjbox (`kj-controller/`) · Status: draft for Andrew's approval (builder-checked)

## 1. Why

On 2026-11-19 Tim & Nate requested "Katy Perry – Last Friday Night" from their phones. It was auto-approved with
the top-ranked version: a KaraokeNerds (KN) community YouTube upload (brand BLODGE, `nfQpjCO9dbY`) that KN listed
as plain "Katy Perry – Last Friday Night". The video was actually *"Katy Perry - Last Friday Night (VR Karaoke Simlish
version from Sims 4)"*. They sang a Simlish parody on stage. Nothing warned the KJ: we read the YouTube title at
download time but never compared it with what we expected, and the post-download tidy-up renamed the file to
`Katy Perry - Last Friday Night (T.G.I.F.) [yt-nfQpjCO9dbY].mp4`, which dropped the only clue.

Andrew's framing (2026-11-20):
- The root problem here is KN data quality (he reported the track; KN has since renamed it "Last Friday Night
  (Simlish Version)"). No brand ranking change fixes it: any brand can upload a parody or alternate version.
- Variants are **wanted**: short versions (Nomad published a set, so have other community brands) let a KJ keep a
  7-minute song from emptying the room; parodies, covers, live and so on are legitimate choices. They must stay
  available, but be **clearly labelled and hard to choose by accident** for a singer who just wants the regular
  song.
- When KN is wrong there's little we can do except notice: store the full YouTube title, check it against what we
  expected, look for variant indicators, and **only use that as a warning for the KJ to review**.
- Be careful and thorough: don't regress fuzzy search, title matching or grouping. Tests matter.

## 2. Goals, non-goals, anti-goals

Goals
- G1. When a downloaded YouTube video's own title says it's a variant the request didn't ask for, the KJ sees a
  clear ⚠ on that rotation row, with the real YouTube title, before the song plays.
- G2. Versions whose catalogue title marks them as variants (Short version, Parody, Live, Cover, Remix…) carry an
  explicit variant label everywhere singers and the KJ see them.
- G3. A singer searching for a song without asking for a variant gets the regular version first; variants are one
  deliberate tap away, never the default.

Non-goals
- No brand-ranking change (explicitly rejected).
- No automatic skipping or swapping of a flagged YouTube version (warning only, per Andrew).
- No pre-fetching YouTube titles for the whole catalogue in production (possible follow-up; see §9).
- No change to KN data itself (Andrew reports bad rows to KN by hand).

Anti-goals (failure even if it "works")
- Any change to `text_normalize` output, search/grouping keys, FTS indexes, `song_identify` scoring, or the
  persisted play-stats `song_key`.
- A variant becoming harder to find for someone who searches for it ("last friday night short", "creep cover").
- Warnings so noisy the KJ learns to ignore them (target: ≤1% of community downloads flagged, ≥95% of flags real).
- Labelling a real song title as a variant: "(Don't Fear) The Reaper", "Live Forever", "Short People",
  "Long Story Short", "Remix to Ignition".

## 3. Data study (2026-12-08)

Source: our KN community mirror (`catalog_mirror.db`, 65,068 rows with a YouTube id, 161 brands), titles fetched
for every video via YouTube Data API `videos.list` (1,302 calls). Scripts and raw output are in the session
scratchpad; the labelled fixture for tests is extracted from it (§7).

- 64,789 videos live, 279 deleted/private (0.4%).
- **KN-labelled variants** (variant marker in KN's own title, prototype lexicon): live 647, remix/mix/mashup/medley
  419, acoustic 340, partial-vocals/duet-version 337, cover 319, short/edit 219, long/extended 85, key change 57,
  parody 48, superseded 7 → about 2,500 rows (≈4%). KN puts most markers in brackets, but not all
  ("A Bar Song - Parody", "Ugly(edit)").
- **YouTube contradicts KN** (variant marker in the YouTube title, absent from KN artist+title, after removing
  brand/channel words): 401 videos (0.62%). A random sample of 60 was ~all real: unsure/inaccurate lyrics (70, one
  brand), "OLD VERSION"/"UPDATE AVAILABLE"/"find the reupload" (54), trimmed/edited/radio edit/short version (41),
  live/unplugged (41), remixes/medleys/sped up/slowed (34), "for females"/"male part only" (part of 97), covers in
  another style ("in the style of Slipknot", "Bluegrass Led Zeppelin Cover"), pitch-shifted ("pitch +4"), parody,
  meme, AI-generated.
- Noise found and handled in the prototype: "karaoke cover"/"instrumental cover" (boilerplate), "pitch - 5" vs
  "pitch -5" (spacing), plain "duet" (the normal two-person song, dropped), language/romaji tags (informational
  only, dropped from warnings).
- Cover nuance: "<Original Artist> cover" where KN credits the *covering* artist ("Placebo – Running Up That Hill
  [Kate Bush Cover]") is not misleading. It *is* misleading when KN credits the original artist, or when the cover
  is a style ("metal cover", "in the style of").

## 4. Approaches considered

1. **KJ warning only** — compare the downloaded video's YouTube title with the expected song; ⚠ on the rotation
   row. Minimal regression risk; catches it at download time; does nothing for singers.
2. **(Chosen) 1 + labelled variants for singers, as two PRs** — PR 1 is approach 1. PR 2 tags each catalogue
   version with a variant type from its own title, as an additive field only (no key/normalisation changes),
   shows a badge, and keeps variants out of the default pick for plain searches.
3. **2 + nightly YouTube titles for the whole community catalogue** — catches unlabelled variants at search time.
   Most preventive but needs new production plumbing (API credentials on the box or a gen/kn-data-sync job).
   Deferred until PR 1's warnings show how often it matters.

Andrew picked approach 2 (2026-11-20). Brand ranking change rejected.

## 5. Shared piece: `variant_titles.py`

A pure module (no Flask/SQLite), Python only (the singer UI receives computed fields, so no JS twin).

- `variant_tags(text, *, segment="qualifiers") -> list[VariantTag]` — `VariantTag(kind, phrase)`. Kinds:
  `parody, short, long, live, acoustic, cover, remix, partial, key, lyrics, superseded`.
  - `segment="qualifiers"` (catalogue titles, PR 2): only look inside bracketed groups `(...)`/`[...]` and in a
    trailing ` - suffix`. The main title never counts, so "Live Forever", "Short People", "Long Story Short" are
    safe by construction.
  - `segment="all"` (YouTube titles, PR 1): the whole string; safety comes from the contradiction rule below.
- `contradiction(youtube_title, expected_artist, expected_title, *, ignore=(brand, channel)) -> list[VariantTag]`
  — tags present in the YouTube title whose kind is absent from expected artist+title. A word that appears in the
  expected title cancels ("Live Forever" vs "Live Forever (Karaoke)" → nothing). Brand/channel words are ignored
  ("Punk Media Karaoke"). Cover rule from §3.
- Lexicon starts from the prototype in the data study, with folding (accents, case, curly quotes, `+ 5`→`+5`) and
  word-boundary matching. Boilerplate never counts: karaoke, instrumental, lyrics, version, karaoke version,
  karaoke cover, with/without backing vocals, HD, years, catalogue numbers.
- Real titles vs variants (PR 2), *my call after the builder check*: only **trailing** qualifiers count — the
  last bracketed groups at the end of the title and a trailing ` - suffix` — and only when they match the lexicon.
  Real-title brackets are almost always leading or mid-title and rarely contain lexicon words ("(Don't Fear) The
  Reaper", "Good Riddance (Time Of Your Life)", "Separate Ways (Worlds Apart)", "Stay (I Missed You)"). No
  `song_id.db` lookup: it is built partly from KN and Spotify, so it contains the variant titles themselves
  ("Creep (Acoustic)", "Last Friday Night (Simlish Version)") and an exact-match exemption would cancel most labels;
  it is also nearly empty in dev/tests. The fixture traps are the contract; during implementation, scan the KN
  mirror for trailing lexicon matches and hand-check a sample before shipping.

## 6. PR 1 — KJ warning on downloaded YouTube versions

Behaviour
- Whenever a YouTube-sourced file gets linked to a rotation entry, compute the check. That covers fresh downloads
  (`routes._download_worker`) **and** reuse of a file already on disk (`approve_sing_request` and the rotation
  download route skip the download via `_existing_media_for`; manual `link_file`). Without the reuse paths the
  actual Simlish file, already on NomadPC, would never be flagged again. Compute
  `contradiction(youtube_title, expected_artist, expected_title, ignore=(brand, channel))`.
  - Expected song: for a singer request, the request's song artist/title (`sing_requests.song_artist/
    song_title`, which come from the KN row); for a KJ-added entry, the entry's song text. If there's no expected
    song, skip.
  - `youtube_title`/`channel`: from `media.download_video`'s phase-1 `extract_info` for fresh downloads, and from
    the stored `media_library` columns (below) for reused files. The backfill is therefore required, not optional.
- If tags come back, stamp a new rotation-entry field **`version_warning`** (TEXT, JSON:
  `{kinds, phrases, youtube_title, channel, video_id}`). It must be a new column: `playability_warning` is
  overwritten by the tier-2 render check. Clear it whenever the entry's file changes (relink, Try Another, cross-
  source fallback) and recompute if the new file is also a YouTube download.
- Log one INFO line per flag (not ERROR; this is KJ information, not an alert).
- Store `youtube_title` and `youtube_channel` explicitly on the `media_library` row (new nullable columns,
  written for new YouTube downloads; backfill from `raw_original_name` for existing rows), so the original title
  survives the tidy-up rename for anything else that wants it.

KJ UI (`static/app.js`, `templates/index.html`, `style.css`)
- Rotation row: a ⚠ chip next to the existing playability ⚠, labelled by the first kind ("Parody?",
  "Shortened?", "Lyrics unsure", "Old upload", "Live", "Cover", "Remix", "Part only", "Key changed"). Tap/hover
  shows the full YouTube title and channel, a one-line "YouTube calls this video: …", and a **Pick another
  version** button that opens that entry's existing re-link search pre-filled with the song (it already lists KN,
  Divebar and local versions with brand badges). *My call after the builder check*: today's Try Another only works
  on the playing song and only searches the local library, so it is the wrong tool for a waiting row. Same chip
  on the Now Playing card when the playing entry has one.
- No change to singer-facing pages in PR 1.

Not doing in PR 1: blocking, auto-swapping, or flagging non-YouTube files (local/Divebar have no second title to
compare).

## 7. PR 2 — labelled variants for singers and the KJ

Tagging
- In `version_priority.annotate_versions` (all shapes) add two fields per version: `variant_tags` (list of kinds)
  and `variant` (the primary kind or null), from that version's own title (KN `song_title`; local `title`/
  `filename`; Divebar title) with `segment="qualifiers"`. For a local file that is a YouTube download, also use
  its stored YouTube title against its own artist/title (the §5 contradiction rule), since the tidied filename may
  have dropped the clue. `priority_rank` is untouched.
- Group-level `variant` = the variant kind shared by the group's versions (groups are already split by bracketed
  qualifier, decision D4 in routes.py), else null.

Singer search (`routes._group_search_results`, `_group_relevance`, `static-sing/sing.js`)
- Badge on every variant group row and version row: "✂️ Short version", "🎭 Parody", "🎤 Live", "🎸 Cover",
  "🔀 Remix", "🪕 Acoustic", "⏱ Extended", "👥 Part only", "🎚 Key changed", "📝 Lyrics may be off",
  "♻️ Older upload". All strings via `messages/en.json` + all 33 locales (`scripts/translate.py`).
- Hard to choose by accident: when the singer's query doesn't contain the variant's word, a variant group sorts
  directly after the regular group of the same artist + base title (base title = title with qualifiers removed,
  computed locally in this sort only, never as a grouping/persisted key) instead of competing on version count,
  and shows folded under it ("Also: ✂️ Short version · 🎤 Live") rather than as its own full row. When the query
  does contain the word ("short", "live", "cover", "parody"…), today's order is kept.
- When no regular version of that song exists, the variant row shows normally, with its badge.
- Server vs client, *my call*: the server only **adds** fields (`variant`, `variant_tags` on versions and groups;
  `base_title_key` on groups so the client can fold). Group order changes are server-side (`_group_relevance`).
  Folding is drawn by `sing.js`; the response shape stays a flat list. Tapping a folded "✂️ Short version" item
  expands that variant's own row in place; Request on that row is then one tap, as today. The Sent note names the
  variant.
- Mobile app, *my call*: `/sing/api/v1/search` forwards to the same search, so the new fields go into the OpenAPI
  contract with strict tests in this PR. The app's own badge/fold UI is a nomad-mobile follow-up (added to
  BACKLOG.md), not in this PR; the app keeps working unchanged because the fields are additive.

KJ side
- Same badge on the kj_pick approval card and the rotation Add/Link search results.

Explicitly unchanged: `text_normalize`, `_normalize_song_key`/`result_group_key`, `_merge_spelling_variants`,
FTS/trigram indexes, `song_identify` scoring, `priority_rank`, `NORMALIZER_VERSION`/`SEARCH_INDEX_VERSION`.

## 8. Testing

- **Classifier fixture** `kj-controller/tests/fixtures/variant_titles.jsonl` (~300 rows from the data study:
  every flagged kind, KN-labelled examples, plus hand-written traps). Each row: input title(s), expected tags.
  Traps must include "(Don't Fear) The Reaper", "Live Forever", "Live and Let Die", "Short People",
  "Long Story Short", "Short Skirt/Long Jacket", "Remix to Ignition", "Cover Me", "Edit the Sad Parts", Funbox's
  "(Funbox Karaoke, 1993)", "karaoke cover", "pitch - 5", "with backing vocals". Titles only; no lyrics.
- Unit tests for `variant_titles` (fold, segment, contradiction, cover rule, exemption).
- PR 1: worker tests (flag stamped / not stamped / cleared on relink / KJ-added entry / no expected song),
  migration test for the new columns, rotation API returns `version_warning`, a Playwright/DOM check of the chip.
- PR 1 also: the reuse paths (approve with an already-downloaded file, rotation download route, `link_file`)
  stamp the warning from stored titles; the backfill migration fills `youtube_title` from `raw_original_name`.
- PR 2: `annotate_versions` fields; v1 OpenAPI contract + strict harness updated for the new fields; `_group_relevance` ordering cases (plain query → regular first; "short" query
  → variant first; no regular version → variant shown); a regression check that every existing search/grouping
  test and `scripts/song_id_eval.py` results are unchanged; i18n completeness.
- Offline eval script `kj-controller/scripts/variant_title_eval.py` re-runnable against a fresh titles dump:
  reports flag rate and per-kind counts so the lexicon can be tuned later without guessing.
- Heavy suites run on the build host (`scripts/kjbox-test-remote`), not Andrew's Mac.

## 9. Rollout and follow-ups

- PR 1 first (backend + KJ UI, version bump), then PR 2. Both deploy via the normal auto-deploy; restarts don't
  interrupt playback.
- After a few shows, check the log for flags and false alarms.
- Follow-ups, not in scope: approach 3 (catalogue-wide YouTube titles, nightly) if PR 1 shows frequent misses;
  a KJ "mark as parody/variant" action stored in `version_notes`; deleted-video cleanup (0.4% of community
  videos are gone).

## 10. Left to the builder

- Exact lexicon regexes (start from the prototype; the fixture is the contract).
- Chip/badge styling within the existing KJ and singer design language.
- Where precisely the expected song comes from for each download path, as long as §6's rules hold.
