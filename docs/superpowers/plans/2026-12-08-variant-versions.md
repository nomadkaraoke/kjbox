# Variant Versions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Warn the KJ when a linked YouTube video's own title says it's a variant the request didn't ask for (PR 1), and label catalogue variants for singers so the regular version is the default (PR 2).

**Architecture:** One pure module, `kj-controller/variant_titles.py`, classifies titles into variant kinds. PR 1 calls it whenever a file is linked to a rotation entry (single choke point: `RotationManager` before `RotationStore.link_file`) and stores a JSON `version_warning` on the entry, which the KJ UI shows as a ⚠ chip. PR 2 adds additive `variant`/`variant_tags` fields in `version_priority.annotate_versions` and uses them in group ordering and singer badges. No normalisation, grouping key, index or scoring changes.

**Tech Stack:** Python 3 / Flask / SQLite, vanilla JS, pytest.

**Spec:** `docs/superpowers/specs/2026-12-08-variant-versions-design.md`

## Global Constraints

- Never change `text_normalize` output, `_normalize_song_key`/`result_group_key`, `_merge_spelling_variants`, FTS/trigram indexes, `song_identify` scoring, `priority_rank`, `NORMALIZER_VERSION`/`SEARCH_INDEX_VERSION`.
- Warning only: never block, skip or auto-swap a flagged version.
- Variant kinds (exact strings): `parody, short, long, live, acoustic, cover, remix, partial, key, lyrics, superseded`.
- Flag-rate budget on the community catalogue: ≤1% flagged, ≥95% of flags real.
- No real song lyrics in fixtures, tests or commits; titles only.
- Singer-facing strings go through `static-sing/messages/en.json` + all 33 locales (`scripts/translate.py --target all`).
- Flags log at INFO, never ERROR.
- Bump `pyproject.toml` version per PR (read current version from origin/main first).
- Heavy suites on the build host: `scripts/kjbox-test-remote`.

## Review Focus

- A KJ-added entry whose song text is empty or just the singer's free text → no warning, no crash.
- A YouTube file whose `media_library` row is missing or whose `raw_original_name` isn't `id__channel__title` (older downloads, uploads) → no warning.
- The expected song title itself contains a variant word ("Live Forever", "Short People") → no warning.
- Undo/redo of a link → the restored entry carries the `version_warning` it had (snapshot column list).
- Brand/channel word that is also a variant word ("Punk Media Karaoke", "Lone Wolf Karaoke", "Funbox Karaoke, 1993") → never a flag.

---

## PR 1 — KJ warning

### Task 1: `variant_titles` classifier + fixture

**Files:**
- Create: `kj-controller/variant_titles.py`
- Create: `kj-controller/tests/fixtures/variant_titles.jsonl`
- Create: `kj-controller/tests/test_variant_titles.py`
- Create: `kj-controller/scripts/variant_title_eval.py`

**Interfaces:**
- Produces:
  - `VariantTag = namedtuple("VariantTag", "kind phrase")`
  - `KINDS: tuple[str, ...]` (the 11 kinds above, in that order = priority for "primary kind")
  - `fold(text: str | None) -> str` — NFKD, strip combining marks, lowercase, curly→straight quotes, `([+-])\s+(\d)`→`\1\2`, `(karaoke|instrumental) cover`→`karaoke`.
  - `variant_tags(text: str | None, *, segment: str = "all") -> list[VariantTag]` — `segment` is `"all"` or `"qualifiers"` (trailing bracket groups + trailing ` - suffix` only).
  - `contradiction(youtube_title: str, expected_text: str, *, ignore_text: str = "") -> list[VariantTag]`
  - `primary_kind(tags: list[VariantTag]) -> str | None` — first kind in `KINDS` order.
  - `parse_youtube_raw_name(raw: str | None) -> tuple[str, str, str] | None` — `"<id>__<channel>__<title>.<ext>"` → `(video_id, channel, title)`; None if not that shape.

- [ ] **Step 1: Build the fixture.** ~300 JSONL rows `{"youtube_title":…, "expected":"<artist> - <title>", "ignore":"<brand> <channel>", "want":[kinds]}` plus `{"qualifier_title":…, "want":[kinds]}` rows. Source: the data-study dump (`/private/tmp/claude-502/s/228204060913/scratchpad/yt_all.jsonl` + `variants.py` prototype) — every flagged kind, ~60 random unflagged rows (`want: []`), KN-labelled rows for `qualifier_title`. Hand-check every row. Must include these traps with `want: []`: "(Don't Fear) The Reaper", "Live Forever", "Live and Let Die", "Short People", "Long Story Short", "Short Skirt/Long Jacket", "Remix to Ignition", "Cover Me", "Edit the Sad Parts", "T.S.O.L. - Code Blue (Funbox Karaoke, 1981)", "… (Karaoke Cover)", "… (With Backing Vocals)", expected "Stella Lefty - Cynic (Pitch - 5)" vs YT "Stella Lefty - Cynic (pitch -5) (Karaoke)", "Placebo - Running Up That Hill [Karaoke] [Kate Bush Cover]" with expected "Placebo - Running Up That Hill". And these with kinds: the Simlish title (`parody`), "(karaoke, unsure of lyrics)" (`lyrics`), "(Karaoke, trimmed)" (`short`), "(MTV Unplugged 1991)" (`live`), "(in the style of Slipknot)" (`cover`), "[for females]" (`partial`), "(UPDATE AVAILABLE)"/"*OLD VERSION*" (`superseded`), "pitch +4" (`key`), "Slowed + Reverb" (`remix`), "Ten Second Songs - Forgot About Dre (nu metal cover)" (`cover`); qualifier rows "Last Friday Night (Simlish Version)" (`parody`), "Blue Dawn (Short Version)" (`short`), "A Bar Song - Parody" (`parody`), "(Don't Fear) The Reaper" (`[]`).

- [ ] **Step 2: Write failing tests** in `test_variant_titles.py`: `test_fixture_contradictions` (parametrised over youtube rows: `{t.kind for t in contradiction(yt, expected, ignore_text=ignore)} == set(want)`), `test_fixture_qualifiers` (`variant_tags(title, segment="qualifiers")` kinds == want), `test_fold_pitch_spacing`, `test_main_title_never_counts_for_qualifiers` ("Live Forever (Karaoke)" → []), `test_named_artist_cover_suppressed_unless_expected_artist` ("Kate Bush Cover" with expected "Placebo - …" → []; with expected "Kate Bush - Running Up That Hill" → [cover]), `test_parse_youtube_raw_name` (`"nfQpjCO9dbY__Black Lodge Karaoke__Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4).mp4"` → `("nfQpjCO9dbY","Black Lodge Karaoke","Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4)")`; `"EDKARA-0758 - Katy Perry - Last Friday Night.mp4"` → None), `test_primary_kind_order`.

- [ ] **Step 3: Run** `cd kj-controller && pytest tests/test_variant_titles.py -q` → FAIL (module missing).

- [ ] **Step 4: Implement `variant_titles.py`** starting from the prototype lexicon (data study), minus plain "duet" and language tags. Cover rule: `<X> cover` counts only when X is a style word (rock, metal, nu metal, punk, reggae, bluegrass, jazz, country, norteño, banda, mariachi, ska, swing, piano, acoustic, orchestral, lofi, funk, synthwave, ai, vocal) or X's words all appear in `expected_text`; "in the style of" always counts. `contradiction`: kinds present in `fold(youtube_title)` and absent from `fold(expected_text)`, dropping phrases that occur in `fold(ignore_text)`.

- [ ] **Step 5: Run tests** → PASS.

- [ ] **Step 6: Write `scripts/variant_title_eval.py`** — `python scripts/variant_title_eval.py <yt_all.jsonl>` prints total, flagged count/rate, per-kind counts, 5 random examples per kind. Run it on the dump: expected flag rate ≤1% (prototype: 0.62%).

- [ ] **Step 7: Commit** `feat(variants): title classifier + fixture + eval script`.

### Task 2: `version_warning` on rotation entries

**Files:**
- Modify: `kj-controller/rotation_store.py` (column lists ~L88-110 and ~L267-274, `link_file` ~L790, `unlink_file`, snapshot/restore list ~L1494)
- Modify: `kj-controller/rotation.py` (`link_file` ~L186, `complete_download` ~L217; new `_version_warning_for`)
- Test: `kj-controller/tests/test_rotation_version_warning.py`

**Interfaces:**
- Consumes: Task 1 `contradiction`, `primary_kind`, `parse_youtube_raw_name`.
- Produces:
  - Column `rotation_entries.version_warning TEXT DEFAULT NULL` (+ `rotation_archive`), JSON `{"kind": str, "kinds": [str], "phrases": [str], "youtube_title": str, "channel": str, "video_id": str}`.
  - `RotationStore.link_file(entry_id, file_path, duration=None, version_warning=None)` — always writes `version_warning` (None clears).
  - `RotationStore.unlink_file` clears `version_warning`.
  - `RotationManager._version_warning_for(file_path: str, expected_text: str) -> str | None` (JSON string).
  - Entries returned by `get_rotation()`/API include `version_warning` (raw JSON string; UI parses).

- [ ] **Step 1: Failing tests:** `test_link_youtube_parody_sets_warning` (fake `media.media_library.get_by_path` → row `{"source":"youtube","raw_original_name":"nfQpjCO9dbY__Black Lodge Karaoke__Katy Perry - Last Friday Night (VR Karaoke Simlish version from Sims 4).mp4"}`; entry song "Last Friday Night - Katy Perry"; after `link_file`, `json.loads(entry["version_warning"])["kind"] == "parody"` and `youtube_title` matches); `test_link_regular_youtube_no_warning`; `test_link_non_youtube_no_warning` (source "local"); `test_missing_media_row_no_warning`; `test_empty_song_text_no_warning`; `test_relink_clears_warning`; `test_unlink_clears_warning`; `test_complete_download_uses_song_text_before_title_backfill` (entry with empty song_artist → no warning, and song_artist still backfilled); `test_undo_restores_version_warning`; `test_set_playability_warning_leaves_version_warning` (tier-2 must not touch it); `test_migration_adds_column` (open a DB created with the old schema).

- [ ] **Step 2: Run** `pytest tests/test_rotation_version_warning.py -q` → FAIL.

- [ ] **Step 3: Implement.** Store: add the column everywhere the column lists live (migration tuples, CREATE TABLE, snapshot/restore and archive copy lists). Manager: in `link_file` and `complete_download`, read the entry's `song_artist` *before* any title backfill, compute `self._version_warning_for(file_path, song_text)` (looks up `self.media.media_library.get_by_path`, requires `source == "youtube"` and a parseable raw name; ignore_text = channel), pass it to `store.link_file`, and `log_message(f"Version warning: entry {id} — YouTube calls it '{title}' ({kind})")` at INFO when set. Any exception in the lookup → None (never break a link).

- [ ] **Step 4: Run tests** → PASS; also `pytest tests -q -k "rotation"` → no regressions.

- [ ] **Step 5: Commit** `feat(rotation): version_warning when a linked YouTube video's title says it's a variant`.

### Task 3: KJ ⚠ chip + "Pick another version"

**Files:**
- Modify: `kj-controller/static/app.js` (rotation row render ~L7194; Now Playing card render)
- Modify: `kj-controller/static/style.css`
- Test: `kj-controller/tests/test_app_js_version_warning.py` (or the repo's existing JS/DOM test style — check `docs/TESTING.md`)

**Interfaces:**
- Consumes: entry `version_warning` JSON string from Task 2; existing `openLinkSearch(entryId, songText)`.
- Produces: `versionWarningLabel(kind: string) -> string`, `showVersionWarning(entry)`.

- [ ] **Step 1: Failing test(s)** per the repo's frontend test convention: a rotation entry with `version_warning` renders an element `.rotation-version-warning` whose text is `⚠ Parody?` for kind parody; clicking it shows a panel containing the YouTube title, the channel and a button "Pick another version" that calls `openLinkSearch(entry.id, entry.song_artist)`; an entry without it renders no chip; malformed JSON renders no chip.

- [ ] **Step 2: Run** → FAIL.

- [ ] **Step 3: Implement.** Labels (exact copy): parody "Parody?", short "Shortened?", long "Extended", live "Live", acoustic "Acoustic", cover "Cover", remix "Remix", partial "Part only", key "Key changed", lyrics "Lyrics unsure", superseded "Old upload". Panel text: `YouTube calls this video: "<youtube_title>" (<channel>)`, then the button. Chip sits after the playability ⚠ and uses a distinct amber style. Same chip on the Now Playing card when the playing entry has one.

- [ ] **Step 4: Run** → PASS. Manually verify in the local stack (`scripts/local-stack.sh`, port 8040) with a seeded entry: screenshot the row and the open panel.

- [ ] **Step 5: Commit** `feat(kj): ⚠ variant chip on rotation rows with Pick another version`.

### Task 4: Ship PR 1

- [ ] Bump `pyproject.toml` (minor), add `docs/CHANGELOG.md` entry, note the field in `docs/ARCHITECTURE.md` rotation schema.
- [ ] Full suite on build host: `scripts/kjbox-test-remote` → all pass.
- [ ] `/coderabbit` (local review), `/pr`, merge, wait for auto-deploy, check `journalctl -u kj-controller` for a clean restart; verify on prod by linking the existing `nfQpjCO9dbY` file to a test entry via the API and seeing `version_warning` (then remove the entry).

---

## PR 2 — labelled variants for singers and the KJ

### Task 5: `variant` / `variant_tags` on versions and groups

**Files:**
- Modify: `kj-controller/version_priority.py` (`annotate_versions`)
- Modify: `kj-controller/routes.py` (`_group_search_results` group fields)
- Test: `kj-controller/tests/test_version_variants.py`

**Interfaces:**
- Consumes: Task 1 `variant_tags(segment="qualifiers")`, `contradiction`, `primary_kind`, `parse_youtube_raw_name`.
- Produces: per version `variant_tags: list[str]`, `variant: str | None`; per group `variant: str | None` (shared by all its versions, else None) and `base_title_key: str` (= `_normalize_song_key(artist, title_with_trailing_qualifiers_removed)`, computed for ordering/folding only, never persisted or used as a group key).

- [ ] **Step 1: Failing tests:** KN version "Last Friday Night (Simlish Version)" → `variant == "parody"`; "Blue Dawn (Short Version)" → `short`; "(Don't Fear) The Reaper" → None; local YouTube download whose stored raw name says Simlish but tidied title "Last Friday Night (T.G.I.F.)" → `parody`; `priority_rank` identical before/after for a fixed set of versions; group of two "(Short Version)" versions → group `variant == "short"`, `base_title_key` equals the plain song's group key.

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS, plus `pytest tests -q -k "search or group or version_priority or sing"` unchanged.

- [ ] **Step 5: Commit** `feat(search): tag catalogue variants (additive fields only)`.

### Task 6: Ordering — regular version first for plain queries

**Files:**
- Modify: `kj-controller/routes.py` (`_group_relevance` ~L331, sort ~L567)
- Test: `kj-controller/tests/test_variant_ordering.py`

**Interfaces:**
- Consumes: Task 5 group `variant`, `base_title_key`.
- Produces: ordering rule only.

- [ ] **Step 1: Failing tests:** query "last friday night" over groups [plain, "(Short Version)", "(Simlish Version)"] → plain first, each variant directly after the plain group with the same `base_title_key`; query "last friday night short" → today's order (short first); variant with no plain sibling → stays where today's sort puts it; a snapshot test over 10 representative existing queries asserting order is unchanged when no variant groups are present.

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** as a post-sort pass: when the query contains none of the variant's phrases, move each variant group to just after its non-variant sibling (same `base_title_key`), keeping relative order. **Step 4: Run** → PASS, plus `python scripts/song_id_eval.py` output identical to main.

- [ ] **Step 5: Commit** `feat(search): variants follow the regular version for plain searches`.

### Task 7: Singer + KJ badges, fold, v1 contract

**Files:**
- Modify: `kj-controller/static-sing/sing.js` (`renderSearch` ~L2158 group/version rows), `static-sing/sing.css`, `static-sing/messages/*.json`
- Modify: `kj-controller/static/app.js` (kj_pick card + rotation Add/Link search rows)
- Modify: `kj-controller/docs/api/singer-v1.openapi.json`, `tests/integration/v1_contract.py` fixtures
- Test: existing sing.js test harness + `tests/integration` v1 contract tests

**Interfaces:**
- Consumes: Task 5 fields.
- Produces: i18n keys `versions.variant.<kind>` (11 kinds), `search.alsoVariants`.

- [ ] **Step 1: Failing tests:** badge text per kind (en: parody "🎭 Parody", short "✂️ Short version", long "⏱ Extended", live "🎤 Live", acoustic "🪕 Acoustic", cover "🎸 Cover", remix "🔀 Remix", partial "👥 Part only", key "🎚 Key changed", lyrics "📝 Lyrics may be off", superseded "♻️ Older upload"); for a plain query a variant group directly after its sibling renders folded as "Also: ✂️ Short version" under the sibling, tapping expands its own row; v1 `/search` response validates against the updated contract with the new fields; KJ search rows show the same badge.

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement**, then `python scripts/translate.py --messages-dir ./static-sing/messages --target all`. **Step 4: Run** → PASS; local-stack screenshots of a plain and a "short" query on a phone viewport.

- [ ] **Step 5: Commit** `feat(sing): variant badges + folded variants; v1 contract fields`.

### Task 8: Ship PR 2

- [ ] Scan the KN mirror on NomadPC with `variant_tags(segment="qualifiers")` (read-only script), hand-check 50 random tagged titles; fix lexicon if any real-title false positive, add it to the fixture.
- [ ] Version bump, CHANGELOG, `docs/SONG-IDENTIFICATION.md` note (variants are tags, not identity), BACKLOG.md item for nomad-mobile badge/fold.
- [ ] Full suite on build host, `/coderabbit`, `/pr`, merge, verify prod search for "last friday night" via `ssh nomadpctunnel 'curl -s localhost/…'`.
