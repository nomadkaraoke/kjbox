# KJ Controller — Changelog

Dated entries, newest first. Each entry notes any required deploy steps.

---

## 2026-12-03 - Preview: cloud loose .cdg plays with its paired MP3 (v0.152.6)

**Deploy:** `.py` + frontend → auto-deploy restarts kj-controller (playback continues); refresh the KJ page.

- Previewing a Divebar mirror row that is a loose `.cdg` (brands like Sandell/SDK store graphics and audio as two separate files) showed "Graphics-only .cdg — no audio track", even though queueing that version already paired the MP3. Preview now pairs it the same way (`divebar.find_sibling_audio`, mirror-first search), fetches the MP3 into the same preview-cache dir and plays CDG + audio. The KJ UI sends `artist`/`song_title`/`brand_code` with divebar preview descriptors; without them the server splits the "Artist - Title" display title. Seen live 12-03 on SDK Katy Perry - Hot N Cold.

---

## 2026-11-19 - KJ UI: collapsible side panel (v0.152.0)

**Deploy:** frontend + version bump → auto-deploy restarts kj-controller (playback continues); refresh the KJ page.

- A small ›/‹ button on the column divider hides the right column (Screen Preview, Requests, searches) so the left column uses the full width; click again to bring it back at the saved split. State persists in `localStorage` (`kj-col2-collapsed`); desktop only (the mobile single-column layout ignores it). Tests in `tests/e2e/test_kj_column_resizer.py::TestColumnToggle`.

---

## 2026-10-15 - Search finds featured artists + titles after "feat." (v0.131.1)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues). `NORMALIZER_VERSION` 2 → 3: the KN/Divebar mirror is unusable (search falls back to the Cloud Function — correct, just slower) until `sudo systemctl start nomad-catalog-sync` rebuilds it (also rebuilds `song_id.db`; content unchanged). Reindex the SSD catalog: `cd /opt/nomad/kjbox/kj-controller && ./venv/bin/python scripts/reindex_catalog.py`.

- Seen live: Rotation "Link song" for "hayley stay the night" missed NOMAD-1567 "Zedd feat. Hayley Williams of Paramore - Stay the Night" (the Divebar panel found it) and the SSD's KPARTY-354 "Zedd Ft Hayley Williams". The feat-clause strip runs to end of string, and index text is `artist + " " + title`, so those rows indexed as just `zedd` (~8.8k mirror rows: 606 Divebar, 955 KN community, 7,250 KN full). Stripping the featured artist also made the name itself unsearchable, so the mirror found less than the Cloud Function it replaced.
- `text_normalize` now has two flavours: `normalize` (search: drops only the feat word, keeps names — matches the Cloud Function) for every index/query/fuzzy/JS path, and `identity_normalize` (old clause strip) for `group_key` (persisted play-stats `song_key`, unchanged), `media_library`, `naming.song_match`, `song_identify` and the dedup script.

---

## 2026-10-08 - Song for a friend + rename guard (v0.128.0)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues).

- Singer UI: "🎤 song for a friend" path (search, My songs, edit-name form) submits under the friend's name with `for_friend: true`. `/sing/submit` skips the device-alias override and photo consent for it. A self-rename to a different first name with songs queued asks first. Root cause and details in `docs/CHANGELOG.md`.

---

## 2026-09-29 - Song identification: ListenBrainz freshness + spelling variants (v0.124.0)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues). The builder's `SCHEMA_VERSION` is now 3 and `nomad-catalog-sync` rebuilds `song_id.db` when it changes, so the next daily sync (12:15 UTC) rebuilds even for an unchanged export; to do it now: `sudo systemctl start nomad-catalog-sync` (~9 min for song-id, ~4.4 GB RAM peak). The ListenBrainz-based export itself comes from karaoke-gen's `kn-data-sync` (deployed separately); the device picks it up on the same sync.

- **Fresh popularity (karaoke-gen export):** songs are now also scored and included from ListenBrainz listening (karaoke-decide's `lb-refresh`, fortnightly), so 2025–26 releases and brand-new artists are found and rank properly: Olivia Dean "Man I Need", Tame Impala "Dracula" (title-only now beats older same-title songs), Geese, Ninajirachi, CORTIS. Index 5.43M → 5.77M songs (929 MB). See `docs/SONG-IDENTIFICATION.md` D5a/D12/§8.
- **Spelling variants are one song:** the builder folds the same artist's title spellings ("Breaking Dishes" = "Breakin' Dishes", "Get Your Freak On" = "Get Ur Freak On", "walking" = "walkin'"), showing the spelling with a karaoke version. The matcher treats a dropped g as a near-exact match.
- **Mistyped half-typed words:** "my tears richo" → Taylor Swift "my tears ricochet" (2 edits into the word now counts, weakly), and when a phrase with a mistyped last word finds nothing it is retried without it ("She used to be mi e" → Sara Bareilles "She Used to Be Mine").
- **Eval (NomadPC, same export):** labelled real + freshness queries 72% → 80% auto-identified, wrong auto-applies 2 → 0; frozen held-out set unchanged (84%, wrong 8 → 7); p95 ~250–290 ms. 26 new `"source": "freshness"` cases in `tests/fixtures/song_id_eval.jsonl`.

---

## 2026-09-28 - Song card shows before slow karaoke search (v0.123.3)

**Deploy:** frontend + version bump; auto-deploy restarts kj-controller (cache-bust).

- Seen live: "the stokes max picu" took 10+ s to show anything, because identification (~100 ms on the NomadPC) waited for the typed-text karaoke search, which live-queries several catalogues and is slow for typos. The "🎵 The song you mean" card now appears as soon as identification lands, and the identified song's own karaoke search starts right away. The typed-text results are reconciled when they arrive, keeping the singer's toggle and any rows already fetched. The card now sits above the "Searching…" indicator.

---

## 2026-09-28 - Don't cache transient Gemini misses (v0.123.2)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues).

- Seen live: "Describe it" → "that song from titanic" got nothing because Vertex took 15 s, so gen's 12 s model timeout returned `reason: "unavailable"`. kjbox cached that miss in memory until the next restart. Transient verdicts are no longer cached; gen already skipped caching them.

---

## 2026-09-28 - Song identification: merge MusicBrainz misspelled duplicates (v0.123.1)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues). No index rebuild needed.

- Seen live after v0.123.0: "the stokes max picu" came back as "Which song do you mean?" instead of confident, because MusicBrainz also has "The Strokes — Machu **Piccu**". The same artist with a ≥ 92%-similar title now counts as the same song. Titles whose numbers differ ("Hayloft" vs "Hayloft II") stay distinct.
- Labelled real queries: auto-identified 68% → 73%, no new wrong answers.

---

## 2026-09-28 - Singer song identification: "the song you mean" + search log (v0.123.0)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues). **New on-device index `song_id.db` (~0.9 GB):** `nomad-catalog-sync` downloads gen's daily export (`gs://nomadkaraoke-kn-data/song-id/latest.json`, needs karaoke-gen's kn-data-sync export deployed) and builds it (~7 min, ~4 GB RAM peak on the N97). Until it exists, identification quietly returns nothing and search behaves as before. Run once after deploy: `sudo systemctl start nomad-catalog-sync`. Gemini "Describe it" fallback needs karaoke-gen ≥ v0.245.1.

Design, data sources, decisions and results: `docs/SONG-IDENTIFICATION.md`.
- **Two separate questions:** *which real song does the singer mean* (new, on-device) vs *is there a karaoke version* (existing search). The identified song gets its own **"🎵 The song you mean"** card, a **"Which song do you mean?"** list for close calls, or gen's small **"Tidied to … · keep what I typed"** line for formatting-only fixes. Karaoke rows for the identified song sit under **"Karaoke versions of X"**. Nothing is shown when the karaoke rows already show that song.
- **On-device matcher** (`song_identify.py`) over about 5.4M songs:
  - MusicBrainz (refreshed weekly), the Spotify snapshot and KaraokeNerds
  - handles typos, title-only queries, artist fragments in any order, sound-alike mangling ("the stokes max picu" → Machu Picchu)
  - about 35 ms typical on the Mac
- **Gemini fallback** only when the matcher has nothing and karaoke search is empty, or via the new **"Can't remember the name? Describe it"** link ("that song from Titanic").
- **Generate on demand** is pre-filled from the identified song; edited fields are never overwritten.
- **Persistent search log** (`search_log.py` → `search_log.db`): searches, identifications, Gemini answers and every singer choice (kept/undid a tidy, "not it?", which candidate, which version, make-it with/without edits). Review with `scripts/search_log_report.py --days 7`.
- 9 new singer strings in all locales.

---

## 2026-09-27 - Search normalizer: "ft" only as a whole word (v0.122.1)

**Deploy:** `.py` change, so auto-deploy restarts kj-controller (playback continues). **`NORMALIZER_VERSION` 1 → 2, so the on-device indexes must be rebuilt:**
1. `ssh nomadpc 'cd /opt/nomad/kjbox/kj-controller && sudo -u nomad ./venv/bin/python scripts/reindex_catalog.py'`: HyperMule SSD index. Until this runs, the startup log warns the index is stale and SSD search uses stale tokens.
2. `ssh nomadpc 'sudo systemctl start nomad-catalog-sync'`: rebuilds the KN/Divebar mirror now. Otherwise the mirror is unusable until the next daily sync, and search falls back to the Cloud Function (slower).

- **Bug:** the feat./ft. stripping regex had no word boundary, so any "ft" inside a word cut off the rest of the string, in both indexes and queries:
  - "Soft Cell" → "so"
  - "Left Outside Alone" → "le"
  - "Hayloft II" → "haylo"
  - "Taylor Swift ft. Drake" → "taylor swi"

  Search mostly "worked" because the index and the query were broken the same way, but it collapsed distinct songs together and hurt fuzzy matching. Fixed in `text_normalize.py` and its JS mirror `static/text_normalize.js`, which must stay in step (parity test).
- `sync_catalogs.py` now rebuilds the mirror after a normalizer bump even when the downloaded sources are unchanged. Previously the "sources unchanged" skip could leave an unusable mirror indefinitely.
- Found while building the song-identification matcher (`docs/SONG-IDENTIFICATION.md`).

---

## 2026-09-26 - Make-it quick version (v0.122.0)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues). Needs karaoke-gen ≥ v0.244.0 (gen renders the quick version); with an older gen nothing changes. New optional config key `make_quick_version_enabled` (default `true`).

- Singer make-it jobs now get a rough **scrolling-lyrics draft** within a few minutes (made by gen right after the audio downloads). GenPoller polls every 10 s while one is on its way, downloads it into the library with a `QUICK` label, and sends the singer a "⚡ Quick version ready" push.
- My songs offers **▶ Preview quick version** / **⚡ Sing it now**. Sing it now links the draft and moves the entry from Being Made to Waiting. If the full NOMAD version lands before they're up, it replaces the draft automatically (never while they're singing or after).
- KJ rotation: `⚡ QUICK READY` badge (click to link the draft) and `⚡ QUICK` on a linked draft.
- The make-it confirm screen says a quick version usually arrives within a few minutes. 8 new singer strings, translated into all locales.

---

## 2026-09-26 - Cache-bust bump (v0.120.1)

**Deploy:** needs a `systemctl restart kj-controller` (no `.py` change) so `?v=0.120.1` reaches browsers.

- The notice-editor layout fix (#249) and the water wording (#250) were merged with "0.119.x" bumps. Those were no-ops because #247 had already moved `pyproject.toml` to 0.120.0, so `app.js?v=` / `sing.js?v=` / `en.json?v=` stayed `0.120.0` and browsers kept their cached copies. **Always bump from the version currently on `main`.**

---

## 2026-09-26 - Water notice wording (shipped under v0.120.0; cache-busted in v0.120.1)

**Deploy:** singer copy (33 locale files) + KJ `app.js` default text. No `.py` change, so phones pick up the new text after the next kj-controller restart (the `?v=` cache-bust) or a hard refresh.

- Andrew: the pre-built water notice now reads "💧 Free water and ice available near the bar." (was "Free water for singers at the bar."), retranslated into all locales.

---

## 2026-09-26 - Fix KJ notice editor layout (shipped under v0.120.0; cache-busted in v0.120.1)

**Deploy:** KJ frontend CSS only (`style.css`), so there's no kj-controller restart. Hard-refresh the KJ page, or it takes effect on the next restart.

- The global `input[type="text"] { width: 100% }` out-ranked `.sing-footer-notice-icon`: each notice's emoji box filled the row, and the wording box and ↑/↓ were pushed off-screen. The fix uses row-qualified selectors, and a new e2e test asserts the row layout.

---

## 2026-09-26 - KN panel "Sort:" dropdown (v0.120.0)

**Deploy:** KJ frontend (`index.html`, `app.js`, `style.css`) + a docstring-only `routes.py`
change so auto-deploy restarts kj-controller (playback survives) and `app.js?v=0.120.0`
cache-busts. No migration.

- Andrew: "not sure how these results are sorted currently, seems inconsistent". The server
  order is `_group_relevance`: title-equals-query first (why "Rihanna — Camille" topped a
  "rihanna" search) → in library → version count **capped at 12** → catalog order. That's
  unchanged and is now the "Best match" option.
- New "Sort:" select beside **Prefs** in the Search Karaoke Nerds header: Best match / Most
  versions / Most in library / Song title (A–Z) / Artist (A–Z). It re-sorts the last result set
  client-side (no re-search). Ties keep the best-match order (stable sort). The choice persists in
  `localStorage['kj-kn-sort']`. Sized from the `--hdr-btn-*` tokens.
- Test: `tests/e2e/test_frontend.py::TestKnSortDropdown`.

---

## 2026-09-26 - Singer UI batch: Contact us, editable notices, search auto-correct, community folding (v0.119.0)

**Deploy:** backend (`routes.py`, `sing.py`, `sing_store.py`, `gen_client.py`, `version_priority.py`) + KJ frontend (`app.js`, `index.html`, `style.css`) + singer frontend (`sing.js`, `sing.css`, `sing.html`, 33 locale files). Auto-deploy restarts kj-controller; playback survives. Search auto-correct needs karaoke-gen v0.241.0 (`/api/kjbox/catalog/resolve`). Until then it is silently off. No migration: `notice_defs` and `social.phone` are new keys in the existing footer blob.

- **Why:** Andrew's feedback after testing v0.118.
- **Footer:** "Follow us" (socials, left) and "Contact us" (email plus a new phone button that offers 💬 Text / 📞 Call, right). Phone is set in the same KJ panel. House rules now sit directly under the rotation card.
- **Editable notices:** KJs can re-word or re-icon the pre-built notices (blank = the translated default), add their own with their own emoji, reorder, and delete. The custom "note from your host" stays separate.
- **Song cards:** collapsed multi-version songs show the best version's row (Best, Community/Commercial pill, format, availability) with a prominent ▶ Preview.
- **Searching:** a colourful bouncing-notes animation instead of plain grey "Searching…".
- **Search auto-correct:**
  - An empty search asks gen to split and fix the query, then shows the corrected results with "Corrected to … — you typed …. Undo".
  - "Did you mean…?" appears for ambiguous queries.
  - Example: "the strokes max picu" → The Strokes — Machu Picchu.
- **Community folding:**
  - KN community YouTube releases we already hold on the SSD under the same brand code now fold into the library file. It ranks as that community release and is never re-downloaded.
  - Example: KARAR "The Adults Are Talking" == `KARAR-093`.
  - Guards: the song must match exactly, there must be one candidate, and it must be video-to-video. Commercial tracks are never folded.

---

## 2026-09-26 - "Notification / Social media settings" (v0.118.1)

**Deploy:** singer frontend only (`sing.js`, 33 locale files). No `.py` change, so auto-deploy does not restart kj-controller; `sing.js?v=0.118.1` cache-busts from the next restart.

- Andrew: the collapsed preference toggles were too big to sit compactly side by side.
  "… preferences" → "… settings", and the ▾ is joined to the last word with a non-breaking
  space so it never wraps onto a line of its own.

---

## 2026-09-26 - Make-it feedback: gen-style audio pick, clearer phases, "Tap here" review link, collapsible preferences (v0.118.0)

**Deploy:** backend (`gen_client.py`, `gen_poller.py`, `sing.py`, `sing_make.py`) + KJ frontend
(`app.js`) + singer frontend (`make.js`, `sing.js`, `sing.css`, 33 locale files) → auto-deploy
restarts kj-controller (playback survives). Needs karaoke-gen with `POST /api/kjbox/jobs/{id}/review-link`
+ `state_data.review_started_by` (the "Tap here" link 404s → "use the link in your email" until
then). No migration.

- **Why:** Andrew's first on-phone test of the v0.117.0 make-it flow.
- **Wording:** "We'll make it for you" → "Generate on demand" everywhere (it's the system, and
  the singer may have to help). Confirm screen: "Our system will make a karaoke video of this song.
  Your rotation entry is kept at the bottom until it's ready to sing — typically ~30 minutes" and
  "We'll also email you the finished video file and YouTube link (email)"; the "You searched" and
  "Audio: …" lines are gone for make-its.
- **Audio pick mirrors gen's Choose Audio step:** hero card with the in-torrent Filename, Release,
  format + availability badge, bracketed release metadata and gen's confidence summary; other
  options grouped by coloured category with counts, filename matches sorted first, "Wrong track?" /
  "Title match" badges, "+N more", gen's helper text.
- **My songs phases:** "held off the rotation until it's ready" → "needs lyrics sync review. **Tap
  here** to review it yourself, or {host} will" → "{host} has already started the lyrics sync
  review. **Tap here**…" (when the KJ opened it first) → "lyrics review completed, rendering, ~10
  minutes". `{host}` = the configured KJ name, else "the host". New gen statuses `in_review` /
  `host_review` (KJ badge: IN REVIEW). New route `POST /sing/make/review-link/<request_id>`.
- **Preferences:** My songs' "When you're up" and photo-consent blocks became "Notification
  preferences" / "Social media preferences" boxes: open until set up (a notification method on /
  a yes-no answer), then collapsed to one-line toggles, side by side when both are collapsed.

---

## 2026-09-25 - KJ existing-singer picker + phone self-serve for KJ-added songs + clearer reorder (v0.115.0)

**Deploy:** backend (`sing.py`, `sing_store.py`, `routes.py`) + KJ frontend (`app.js`,
`style.css`) + singer frontend (`sing.js`, `sing.css`, 33 locale files) → **requires
`systemctl restart kj-controller`** (deploy between songs). No migration.

- **Why:** Ashlee A couldn't move "Sabrina Carpenter - buy me presents" earlier from her
  phone because it wasn't in her My songs at all. The KJ had typed it in the KJ UI (rotation entry
  #1239 had no `sing_requests` row). My songs only listed requests whose id + edit_token that
  phone had saved in localStorage, so KJ-added songs and duets a partner submitted from their
  own phone never showed. Separately, some singers didn't work out how to use the drag-to-reorder
  view.
- **KJ existing-singer picker:** the add form's and inline edit's singer field suggests tonight's
  singers as you type, from `GET /rotation/singers/known` → `[{name, on_phone}]`. 📱 marks
  singers who have submitted from a phone. Picking one uses their exact spelling, which is what
  links a KJ-added song to their phone. Only a sure match (the exact name, or the first name of
  exactly one singer) is pre-highlighted for Tab/Enter; otherwise ↓ picks, and Esc or keep
  typing adds a new singer as typed. The known-singers list now includes singers who have already
  sung (`include_done`), as its docstring always claimed.
- **Phone identity is server-side:** `GET /sing/my-requests` takes the phone's `device_id`. The
  server derives who that device is from its own records: every name the device has submitted
  under since the night started (`SingStore.device_singer_names`), plus its rename alias. Queued
  rotation entries naming one of those names (`singers_json` members, or a KJ-typed "A & B" split
  on `&`/`+`; case/accent-folded) that the phone's own requests don't link to come back as extra
  items. Each has a synthetic request view (`id: null`) plus `entry_id`, `added_by_host` and
  `added_by` (the partner who requested it). The phone shows "Added by the host" / "Added by
  {name}". `POST /sing/requests/reorder` accepts `{entry_id}` items, checked against the same
  device identity. A name claimed by the phone is never trusted, so another phone typing
  "Ashlee A" sees and can move nothing.
- **Scope:** these songs can be **reordered** only, never cancelled or changed (those still need the
  edit_token). A reorder only shuffles the singer's songs among the slots they already hold. A
  singer who has never submitted from their phone tonight has no device identity, so KJ-added
  songs won't appear for them until they do. Once they submit under the same name it links
  automatically. If they used a different spelling ("Ash"), **Merge singers** (Ash → Ashlee A)
  links the phone: `persist_rename` aliases the device and rewrites its requests to the target
  name, which is what the identity lookup reads.
- **Merge modal suggests the likely duplicate:** options are ranked by name similarity to the
  singer being merged (`singerNameSimilarity`: same folded name > same first name "Ashlee" ↔
  "Ashlee R" > prefix "Ash" ↔ "Ashlee R" > first-name typo "Ashley" ↔ "Ashlee"). Likely matches
  get a "likely match" badge and sort first; ties fall back to the existing device-first, then
  name order. Enter in the search box picks the top option, so a typical merge needs no typing.
- **Reorder UX:** there's now an explicit instruction line ("press and hold the ⠿ … drag … or tap
  ▲ / ▼ … then tap Save new order"). Each row has ▲/▼ buttons and a position number, the drag
  handle is bigger, and an auto-approved reorder says "✓ New order saved." instead of "the host
  will confirm it".

## 2026-09-24 - SSD-disconnect banner: detect a wedged external drive and alert the KJ (v0.114.0)

**Deploy:** backend (`external_media_monitor.py`, `app.py`, `routes.py`) + frontend (`index.html`,
`style.css`, `app.js`) → **requires `systemctl restart kj-controller`** (deploy between songs). No
migration.

- **Why:** the 4TB USB SSD's ASMedia bridge hung again on 2026-09-24 (see
  docs/TROUBLESHOOTING.md, "4TB USB SSD Drops Offline" — recurrence note), and the only symptom
  was a generic `POST /play` → 400 "Invalid or inaccessible file path" that the KJ had to notice
  and report manually. There was no in-app signal telling them the drive itself needed a physical
  replug.
- **What:** `external_media_monitor.py` polls `external_media_mount` every 5s with a plain
  `os.listdir()` (never smartctl/NVMe passthrough — that's what hung the bridge in the first
  place) and, after two consecutive failures, surfaces `external_media_alert` on `/status`. The
  frontend renders it as a sticky, pulsing red banner at the very top of the KJ UI: "SSD
  disconnected — unplug and replug it now!". It clears itself automatically once the health check
  passes again — no operator dismiss, since it reflects a live condition rather than a one-off
  event.
- **Tests:** `test_external_media_monitor.py` (probe/threshold/recovery logic) +
  `test_routes_external_media_alert.py` (`/status` wiring).

---

## 2026-09-22 - Catalog-mirror miss-latency fix (v0.105.1)

**Deploy:** backend (`catalog_mirror.py`) → **requires `systemctl restart kj-controller`** (deploy between songs). No migration.

- **Why:** live-verifying v0.105.0 on NomadPC showed exact searches at 0.25s but up to **4.2s** when a query had no match in one of the big sources — each missing source paid a LIKE full-scan of the 413k-row table plus up to 1000 Python-side rapidfuzz scores.
- **What:** removed the mirror's LIKE stage (unlike the external catalog, norm_text and the FTS index hold the SAME normalized text, so LIKE only duplicated the trigram ladder's substring recall at full-scan cost) and capped trigram fuzzy candidates at 250 (bm25-ranked, so the true match sits near the top). Local benchmark vs the real 413k-row mirror: worst case 4.2s → 0.26–0.63s; exact queries unchanged.

---

## 2026-09-22 - Local catalog mirror: KN + Divebar searches run on-box (v0.105.0)

**Deploy:** backend (`catalog_mirror.py`, `routes.py`, `divebar.py`, `karaoke_nerds.py`, `app.py`, `config.py`, `scripts/sync_catalogs.py`) → **requires `systemctl restart kj-controller`** (deploy between songs). **One-time device setup:** install `systemd/nomad-catalog-sync.{service,timer}` (`sudo cp` to `/etc/systemd/system/` + `sudo systemctl enable --now nomad-catalog-sync.timer`), then run the sync once. No migration.

- **Why:** even with v0.104.0's parallelization + cache, an uncached rotation/singer search still paid ~1.8s of BigQuery latency via two Cloud Function calls — and any search needed working venue Wi-Fi. All three remote catalogs are small enough to hold locally.
- **What:** `catalog_mirror.py` mirrors KaraokeNerds community (~63k), KaraokeNerds full (~300k), and the Divebar Drive index (~200k) into ONE local SQLite DB (`catalog_mirror.db`), searched with the box's existing shared engine (text_normalize + FTS5 `unicode61 remove_diacritics` + trigram candidates + `fuzzy_match` full-coverage gate — identical semantics to the external-catalog and media-index searches). Search methods return the exact remote API shapes, so `unified_search`, the KN panel, and loose-CDG sibling pairing are drop-in consumers.
- **Sync:** `scripts/sync_catalogs.py` (daily timer + 10min-after-boot) downloads the Divebar export (public bucket, plain HTTPS) and the KN exports (private bucket, via the master-sync SA key), hash-skips unchanged sources, rebuilds to `<db>.new` and atomically replaces (never writes into a live SQLite), then POSTs `/catalog-mirror/reload`.
- **Freshness gate:** searches serve locally only when the mirror is <8 days old (`catalog_mirror_max_age_days`) and normalizer-current; otherwise every path falls back to the Cloud Function exactly as before (`catalog_mirror_enabled` is the kill switch). Mirror errors also fall through — search can never get worse because the mirror is broken.
- **Visibility:** `/system/stats` gains a `catalog_mirror` block (usable, age, per-source counts); `/catalog-mirror/reload` reopens the DB after a sync swap.
- **Tests:** 23 new (build atomicity, shape parity with the remote APIs, accent/word-order/typo semantics, freshness gating + fallbacks, sibling pairing via mirror, sync hash-skip/poke/failure paths) + a route test proving a fresh mirror serves `/rotation/search` with zero CF calls.

---

## 2026-09-20 - Rotation/singer search ~2x faster: parallel Cloud Function calls + result cache (v0.104.0)

**Deploy:** backend (`routes.py`, `divebar.py`) → **requires `systemctl restart kj-controller`** (backend change; deploy between songs). No migration.

- **Why:** every debounced keystroke in the KJ link search AND the public singer UI ran `unified_search`, whose two Divebar Cloud Function calls (`kn_search` + `search`, each a ~1.5s BigQuery job) executed **serially** — ~3.0s of a measured 3.2–3.4s total, with no caching at any layer. A busy show with several singers typing produced a steady stream of duplicate BigQuery jobs, each paying full latency.
- **Parallel CF calls:** `unified_search` now submits `karaoke_nerds.search` and `divebar.search` to a 2-thread pool so the search pays for the slower call, not the sum (~3.2s → ~1.8s uncached). Error isolation is unchanged: either call failing still degrades exactly as before (`karaoke_nerds_timeout` flag / empty mirror rows).
- **5-minute result cache:** `divebar.py` gained an in-process TTL cache (capped at 256 entries) over the three CF search actions (`search`, `kn_search`, `kn_community_search`), keyed by action + case/whitespace-folded query + limit. Incremental typing, KJ/singer overlap, repeat searches, and the loose-CDG sibling re-search on approval now hit the cache (~instant) instead of BigQuery. Only successful responses are cached — an error/timeout never pins an empty result — and cache hits return deep copies so callers' in-place annotations (`in_library`, `track['divebar']`, version ranking) can't leak across requests.
- **Tests:** 8 cache unit tests (hit/case-fold/limit-isolation/copy-isolation/error-not-cached/TTL-expiry/action-isolation/bounded-eviction) + a barrier-based concurrency test proving the two CF calls overlap, + a both-CFs-down degradation test. Full suite green.

---

## 2026-09-18 - Loose-CDG approval no longer fails on accented artist names (v0.101.1)

**Deploy:** backend (`divebar.py`) → **requires `systemctl restart kj-controller`** (backend change; deploy between songs). No migration.

- **Why:** approving a singer request for a Sandell loose-CDG track ("Feliz Navidad — Jose Feliciano") failed with *"This CDG has no audio track available in the mirror — pick another version"* even though the sibling `.mp3` exists in the mirror. The request stores the KaraokeNerds-normalized artist **"Jose Feliciano"** (no accent) while the Divebar index has **"José Feliciano"**; `find_sibling_audio` re-searches with `"{artist} {title}"` and the divebar-lookup service matches by plain substring, so the query returned zero rows and pairing failed closed.
- **What changed:** `find_sibling_audio` now walks a query ladder — `"{artist} {title}"` → title-only → artist-only — and pairs from the first search that surfaces the cdg row *and* its brand+basename sibling. The match criteria themselves (same brand, same filename stem, audio format) never loosen, so wrong-audio pairing remains impossible; only the search query gets progressively broader. Also covers the case where the first query surfaces the cdg but the mp3 falls outside the result limit.
- **Tests:** 4 new unit tests (title-only fallback on accent mismatch reproducing the incident, artist-only last resort, sibling-truncated retry, blank/duplicate query skipping); existing sibling tests unchanged and green.

---

## 2026-09-15 - Local file search tolerates typos, matching the community catalog (v0.101.0)

**Deploy:** backend (`routes.py`, `catalog.py`, new `fuzzy_match.py`) → **requires `systemctl restart kj-controller`** (backend change; deploy between songs). No migration.

- **Why:** searching the song-link picker for a correctly-spelled title ("books from boxes") found the already-downloaded local file (`downloads/NOMAD-720p`) and offered **Link**, but a typo ("books from **boxs**") only surfaced the Karaoke Nerds / Divebar **community** release (offering **Download** — a needless re-download of a track we already hold). The KN/Divebar catalog search matches server-side and is typo-tolerant; the local media-index search was exact-substring only, so a typo dropped the local file entirely.
- **What changed:** the downloaded-media (`media.index`) branch of `unified_search` now runs a second, **typo-tolerant fuzzy pass** for any file that misses the exact-substring test. It reuses the exact precision gates the external-catalog fuzzy fallback already uses (rapidfuzz `WRatio` ≥ 80, plus ≥ 50% of the query's significant (len ≥ 4) tokens must appear verbatim — near-exact 95 for all-short queries), so "books from boxs" now Links the local file while unrelated queries stay out.
- **Single source of truth:** the scoring gates moved into a new shared `fuzzy_match` module used by **both** `catalog._fuzzy_search` and the media-index pass, so the local library and the community catalog tolerate typos identically. Fuzzy local hits are ranked best-first (real-word overlap, then score) and capped (`LOCAL_FUZZY_LIMIT = 10`) so a loose query can't flood the picker; exact matches are uncapped and always rank first. The live "Try Another" (`local_only`) fast path inherits the same tolerance.
- **Tests:** 6 `fuzzy_match` unit tests (typo-with-overlap passes, unrelated/short-typo rejected, empty inputs, precomputed `q_sig` parity, significant-token filtering) + 5 integration tests on `unified_search` (typo surfaces the downloaded file, exact still matches, unrelated stays out, cap enforced, `local_only` inherits it). Full suite green.

---

## 2026-08-28 - Bump singers/entries up or down in Auto Order (v0.99.0)

**Deploy:** backend (`rotation_store.py`, `rotation.py`, `auto_order.py`, `routes.py`) + frontend (`static/app.js`, `static/style.css`) → **requires `systemctl restart kj-controller`** (backend change; deploy between songs). Additive SQLite migration runs on boot (new `rotation_entries.priority_bias` column, default `0`) — no manual step.

- **Why:** the KJ had no way to tell Auto Order "put this person higher/lower than fairness alone would." The `paid ♥` flag is a display badge only — it was never read by the weave. KJs need to bump a hyped-up regular up, or gently push a repeat-hogger down, and have it *stick* every time Auto Order re-runs.
- **What changed:** a new per-entry **`priority_bias`** (tri-state: bump up `+1` / normal `0` / bump down `-1`). Auto Order (`auto_order.py`) reads it as a strong scoring term (`w_priority_bias = 8000`) that dominates every soft factor (fairness, wait, overdue, new-singer, stickiness, spacing-preference) but stays far below the back-to-back veto — so a bump can **never** force the same singer to sing twice in a row, and it never overrides the sacred locked head (rows 1–3) or the "being made" bottom-pin.
- **Auto-applies:** setting a bump immediately re-runs Auto Order (via the shared `_auto_order_response`) so the queue visibly re-weaves. The bias set + re-weave collapse into a **single Undo** (`reorder_by_ids(..., checkpoint=False)` under one pre-bump checkpoint).
- **UI:** a ⬆/⬇ badge next to the paid heart on any bumped row; a **Bump Up / Normal / Bump Down** section in the rotation entry "…" menu; and a **Priority** control in the per-singer actions that biases *all* of a singer's entries at once.
- **Endpoints:** `POST /rotation/set-priority {id, bias}` and `POST /rotation/singer/priority {name, bias}` (bias ∈ {-1, 0, 1}); both return the standard re-weave payload.
- **Tests:** 7 store unit tests (set/clamp/singer-scope/`singers_json` member/restore round-trip), 5 auto-order unit tests (bump up lifts, bump down sinks, veto still wins, being-made pin holds, view parsing), and 10 route integration tests (persist + re-weave, single-undo, bias validation incl. boolean rejection, 404/503, singer-scope).

---

## 2026-08-28 - Merging singers unifies their identity so self-rename doesn't re-split (v0.98.0)

**Deploy:** backend (`sing.py`, `sing_store.py`, `routes.py`) → **requires `systemctl restart kj-controller`** (backend change; deploy between songs). Additive SQLite migration runs on boot (new `singer_aliases.origin` column, defaults `'self'`) — no manual step.

- **Why:** a singer submitted from two browser sessions (two stable `device_id`s) under two typed variants — "Jasmine" and "Jasmine!". The KJ merged them into one displayed singer, which correctly unified the *rotation entries* but not the *identity*: when she then renamed herself on her phone, `/sing/rename` only rewrote the songs THAT one device owned (per-request `edit_token`), so the other session's song stayed under the old name and she **re-split** into two singers, only one renamed. A KJ merge is a deliberate assertion that these are one person — a later rename has to carry the whole group.
- **What changed — aliases now carry provenance:** `singer_aliases` gains an `origin` column — `'kj'` when a KJ rename/merge established the identity vs `'self'` for a singer's own `/sing/rename`. `'kj'` is *sticky* (a later self-rename never downgrades it). Only `'kj'` aliases mark a **canonical identity**, so a singer self-renaming their own song can never gain the power to rename a coincidental same-name walk-in.
- **What changed — merge marks a canonical identity:** `POST /rotation/singer/merge` already aliased the *source* devices onto the target (`persist_rename`); it now also calls `SingStore.mark_identity(target)`, tagging the target's own devices `'kj'` so the *keep* side is recognised as the same established identity too.
- **What changed — self-rename escalates for an established identity:** `/sing/rename` now decides per old-name. If `SingStore.is_canonical_identity(old)` (a KJ `'kj'` alias exists) **and** a night marker is available to scope the request rewrite, the rename carries the **whole rotation name-group** (`rename_singer`), migrates **every** device aliased to the old name (`remap_aliases`), and rewrites tonight's requests (`persist_rename`). Otherwise it *fails closed* to the edit_token-owned scope exactly as before — so two coincidental same-name walk-ins can never rename each other, and a missing night marker never clobbers prior nights' history.
- **New `SingStore` helpers:** `is_canonical_identity(name)` (a `'kj'` alias → this name?), `remap_aliases(old, new)` (re-point a whole identity group's device aliases), `mark_identity(name, night_started)` (tag tonight's devices under a name `'kj'`). `set_alias` gains an `origin` arg. All case-insensitive, best-effort, no-ops on blank input.
- **Migration safety:** pre-upgrade alias rows can't be told apart, so they default to `'self'` — the safe choice (they behave exactly as before and never sweep up a same-name singer). A merge done after the upgrade writes fresh `'kj'` aliases, so the fix applies going forward.
- **Tests:** 8 new unit tests (`test_sing_store.py` — the three helpers + `'kj'`-only identity + sticky-origin, incl. same-name/blank no-ops and device-less skips) + 4 new integration tests (`test_sing_rename.py::TestMergedIdentitySelfRename` — merge→self-rename renames the whole group, migrates all device aliases, the no-merge control that stays scoped, and a double-self-rename-through-a-shared-name that must not hijack the other singer). Full unit + integration suite green.

---

## 2026-08-27 - Persistent singer rename — self-service + KJ-side both stick (v0.97.0)

**Deploy:** backend (`sing.py`, `sing_store.py`, `rotation.py`, `rotation_store.py`, `routes.py`) + frontend (`static-sing/sing.js`, `sing.css`) → **requires `systemctl restart kj-controller`** (backend change; deploy between songs). Additive SQLite migration runs on boot (new `sing_requests.device_id` column + `singer_aliases` table) — no manual step.

- **Why:** a singer's name is free text they type once and their phone re-sends on every submission, so renaming them (from the KJ console *or* by the singer themselves) was lost the next time they added a song — they'd re-appear under the old name. Real case: "The only Lyle at karaoke" wanted to just be "Lyle". The old singer-UI "switch" link wiped their identity (and phone) and started fresh, which isn't a rename.
- **What changed — mechanism:** the singer SPA now generates a stable opaque `device_id` (crypto-random, kept in `localStorage`) and sends it with every `/sing/submit`; it's stored on a new `sing_requests.device_id` column. A new `singer_aliases` table maps `device_id → canonical_name`, consulted at submit time to override the typed name. Aliases persist across nights on purpose (a regular keeps their chosen name — `device_id` is stable per browser, so there's no cross-night id-reuse hazard).
- **Singer self-service:** an **"edit name"** affordance on the landing, search, and done screens opens the identity form pre-filled; saving calls `POST /sing/rename`, which rewrites the rotation entries + requests the device proves it owns (per-request `edit_token`, so nobody can rename someone else's songs) and records the alias. Their songs stay theirs — no re-split. The landing **"switch"** link (different person, same phone) now also `POST /sing/forget`s the alias so the previous singer's corrected name doesn't leak onto the new person.
- **KJ-side:** the existing **Rename** and **Merge** singer actions now also persist. After rewriting the entries they call `SingStore.persist_rename(old, new)`, which aliases every device that submitted under the old name tonight and rewrites those requests' `singer_name` (so the 📱 session-provenance matching keeps working). Future submissions from that phone resolve to the new name automatically. Best-effort — an alias-write failure never fails the rename.
- **Tests:** 10 new unit tests (`test_sing_store.py` — alias CRUD, `device_id` storage, `persist_rename` scoping/provenance) + a new `test_sing_rename.py` integration suite (16 tests: submit override, self-rename rewrites entry/request/alias, future-submission resolution, edit_token ownership enforcement, `/sing/forget`, KJ rename + merge persistence).

---

## 2026-08-27 - Auto Order keeps "Being Made" tracks pinned at the bottom (v0.96.0)

**Deploy:** backend (`auto_order.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs).

- **Why:** a track still being generated ("Being Made (!)") isn't playable yet, so it shouldn't be woven up the queue by the fair reorder — it just gets in the way. The KJ wants every making track parked at the very bottom until the video is ready, at which point they flip its status back to Waiting by hand.
- **Behaviour:** the "Reorder" button (and the auto-reorder-on-new-entry path) now pulls all entries whose status contains "being made" to the very bottom of the queue, in their existing relative order, and holds them out of the fair weave entirely. Everything else is ordered normally above them. The pin overrides even the sacred rows 1–3 lock (a making track at the top still sinks). Each pinned row's rationale reads `held at bottom (being made)`.
- **How:** pure-algorithm change in `auto_order.py`. `EntryView` gains a `being_made` flag (derived in `build_entry_views` from the entry status); `compute_auto_order` splits those entries off before the greedy weave (extracted into `_weave()`) and appends them at the tail. Top-five bump detection now uses woven position (not the stale original index) so a duplicate that shifts into row 4/5 when a making entry is pinned out is still bumped. No frontend change — the UI already renders by queue position.
- **Tests:** 6 new unit tests in `tests/unit/test_auto_order.py` (pin mid-queue, sink a making entry from the locked head, reason/moved flag, all-making preserves order, `build_entry_views` status parsing, top-five-bump regression).

---

## 2026-08-27 - Remove 4TB SSD smartctl temp polling — it hung the drive mid-show (v0.95.0)

**Deploy:** backend (`routes.py`) + frontend (`app.js`, `style.css`, `templates/index.html`) → **requires `systemctl restart kj-controller`** (deploy between songs via the Update button; mpv playback survives the restart).

- **Why:** during a live show (2026-08-27, ~21:03), the 4TB SanDisk Extreme Pro dropped to "medium not present" / 0 capacity 11 minutes after waking from sleep mode, killing local-media playback (`POST /play` → 400 "Invalid or inaccessible file path"). Software resets (UAS unbind/rebind, xHCI PCI reset) couldn't recover it — only a physical unplug/replug did. The trigger: v0.94.0's SSD temperature polling ran `sudo smartctl -j -x -d sntasmedia /dev/sda` every ~20s while the Stats panel was open; NVMe admin passthrough via the drive's internal ASMedia bridge is known to hang that firmware, and this was the polling's first sustained run (it shipped 5 minutes before the device entered a 5-day sleep).
- **What changed:** removed `_find_usb_ssd_device` / `_read_usb_ssd_temp` and the `ssd_temp_c` / `ssd_warning_time_min` / `ssd_critical_time_min` fields from `GET /system/stats`; removed the "4TB SSD" graph row and lifetime over-temp note from the Stats panel. The ambient (ACPI) temperature graph stays — it never touches the drive.
- **Do not reintroduce** smartctl/NVMe-passthrough polling against this drive. If drive temperature monitoring is ever wanted again, it needs a bridge-safe approach verified against this exact bridge off-show.
- **Tests:** `test_routes_system_stats.py` rewritten — ambient coverage kept, plus a regression guard that the `ssd_*` fields and helpers stay gone.
- Full incident writeup: [docs/TROUBLESHOOTING.md § 4TB USB SSD drops offline](../../docs/TROUBLESHOOTING.md#4tb-usb-ssd-drops-offline-medium-not-present--0-capacity).

---

## 2026-08-21 - Singer-cancelled rows auto-remove (no Dismiss click) (v0.93.0)

**Deploy:** frontend only (`static/app.js`, `static/style.css`) → **no service restart** (takes effect on next browser refresh; version bump busts the `app.js?v=` cache).

- **Why:** when a singer cancels/removes their own track it dropped into the rotation as a struck-through `CANCELLED` row that lingered until the KJ clicked **Dismiss** — an extra chore mid-show. The KJ shouldn't have to acknowledge a cancellation; the entry can just go.
- **Behaviour:** a singer-cancelled row now shows a subtle red pulse for a few seconds (so the KJ sees who bailed), then plays a short fade/collapse and removes itself server-side (`POST /rotation/delete`). No manual Dismiss button anymore. There's still a grace window — the KJ can catch it and Restore via the "…" menu → **Waiting**.
- **How:** frontend-only. Each cancelled row arms a one-shot ~4s countdown on first render (`maybeAutoRemoveCancelled`), independent of the up-to-10s rotation poll, so removal is prompt and deterministic. The countdown is cancelled if the KJ restores the row first; the delete self-heals via the next poll if the network blips. Rows now carry `data-entry-id` so the async handler can re-find the live node after a poll re-render, and the leave animation holds off re-renders mid-fade.
- **Tests:** `test_rotation_e2e.py::TestCancelledEntry` updated — asserts the distinct CANCELLED render with **no** Dismiss button, then waits for the row to auto-remove.

---

## 2026-08-14 - Faster master sync: "Sync Masters" button + 60s timer (v0.92.0)

**Deploy:** backend (`routes.py`, `scripts/sync_masters.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). Also frontend (`app.js`, `templates/index.html`). **Timer change needs a manual device step** (auto-deploy does NOT re-copy systemd units): `sudo cp deploy/nomad-master-sync.timer /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl restart nomad-master-sync.timer`.

- **Why:** after finishing a track on gen.nomadkaraoke.com, the 720p master could take up to ~5 minutes to appear in the KJ's link/search results — long enough to panic mid-show. The file was arriving correctly; the wait was the master-sync cadence, with no way to force it and no feedback.
- **60s timer:** `nomad-master-sync.timer` now polls every 60s (was 5min), cutting worst-case passive latency from ~5min to ~1min. The run stays cheap (additive `gcloud storage rsync`, `Nice=10` + idle IO, no-op when nothing changed); the flock serialises overlapping ticks.
- **"Sync Masters" button:** new button in the Media panel (next to *Rescan Media*) triggers an immediate pull on demand. `POST /master-sync/run` runs the rsync in-process (no sudo) on a background thread; the button polls `GET /master-sync/status` and reports how many new tracks landed, then refreshes the library so they're instantly searchable/linkable.
- **Safety:** the manual run reuses the timer's flock (`/tmp/nomad-master-sync.lock`) so a click and the timer can never overlap (returns `busy` if the timer is mid-run). Because the kj-controller service lacks the Cloud SDK on `PATH`, the in-app call resolves an absolute gcloud path (`master_sync_gcloud_bin` config override → `/opt/nomad/google-cloud-sdk/bin/gcloud` → bare `gcloud`).
- **Tests:** `test_routes_master_sync.py` (run/status/busy/exception) and new `test_sync_masters.py` cases for `resolve_gcloud_bin` + `run_master_sync_now`.
- Full runbook: [docs/MASTER-SYNC.md](../../docs/MASTER-SYNC.md).

---

## 2026-08-13 - Singer session provenance + smarter Merge (v0.91.0)

**Deploy:** backend (`sing_store.py`, `sing.py`, `routes.py`, new `ua_parse.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). Also frontend (`app.js`, `style.css`). **DB migration:** additive `sing_requests.user_agent` column (auto-applied on boot; safe to roll back — the column is simply ignored).

- **Why:** the "two Chailas" incident — the KJ Singers list showed the same person twice because one entry was her own self-registered singer ("Chaila R", from her phone) and the other was a **duet-partner label** ("Chaila") that another singer typed into their own submission. Nothing in the UI distinguished a real device session from a duet label or a KJ-hand-added entry, and Merge didn't say which singer was kept.
- **Device capture:** every singer-UI `/submit` and `/change` now records the submitting device's `User-Agent` on `sing_requests`. A small heuristic parser (`ua_parse.py`) turns it into a friendly "iPhone · Safari · iOS 17.4" summary (Android UAs also expose the model, e.g. SM-S911B).
- **Provenance on the Singers list:** each singer now carries a `session` block classifying them as `singer_ui` (own device — gets a 📱 icon), `duet_partner` (credited in someone else's request), or `kj_added` (typed in by the KJ). Only real device sessions show the 📱 icon; clicking it opens a **device-details popup** (parsed device, phone on file, first submitted, song count, sources, raw User-Agent).
- **Merge redesign:** the inline dropdown is now a **modal** with a searchable/scrollable singer list (real-device sessions sorted first, each showing device/sung/queued badges). Selecting a partner opens a **confirm step** that spells out exactly which name is KEPT vs REMOVED, the combined sung/queued totals, and a note that a phone-linked keeper inherits the other's history. When you'd merge a phone-linked singer *away* into a non-linked one, it warns and offers **Swap** — defaulting the keeper to the device-linked singer (the KJ's stated preference).

## 2026-07-17 - Auto Order — fair automatic rotation reordering (v0.90.0)

**Deploy:** backend (`routes.py`, `rotation.py`, `rotation_store.py`, `sing_store.py`, `sing.py`, new `auto_order.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). Also frontend (`app.js`, `index.html`). No DB migration (reuses the `rotation_meta` key/value table).

- New **"Reorder"** button in the Rotation header and a new opt-in **"Auto Order the rotation"** toggle in the Requests settings modal (default off). Reorders the queue to imitate how Andrew does it by hand — new singers move up, fewer-sung singers ahead of heavy repeat singers, never the same singer twice in a row (spread out bursts), and long waits avoided — so a stand-in KJ never has to reorder manually.
- **Hard rules:** rows 1-3 are never moved; rows 4-5 are frozen too unless that same singer already sits in rows 1-3 (then the duplicate is bumped out of the top five); each singer's own songs keep their submission order.
- The pure algorithm lives in `auto_order.py` (scored greedy weave; fairness + wait use *projected* values that account for a singer's earlier queued songs and real linked-file durations, and *reset* each time a singer sings). Validated against 20 real archived nights across 3 review rounds (14/14 scenarios approved). Full design + rationale + tuning guide: `docs/archive/2026-07-16-auto-order-rotation-plan.md`.
- New route `POST /rotation/auto-order` (on-demand). When the toggle is on, `maybe_auto_reorder` re-runs Auto Order after every new entry (request approval / auto-approve / KJ manual add) — best-effort, never blocks the add. New config field `auto_reorder` on `GET/POST /rotation/requests/config`. Applying is a single undo step (`RotationStore.reorder_by_ids` preserves interleaved Done rows' slots) and a no-op when the queue is already in order.

## 2026-07-17 - Auto-fallback for failed singer-submission downloads (v0.89.0)

**Deploy:** backend change (`routes.py`, `media.py`, `push_dispatcher.py`, new `sing_resolve.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). No DB migration; new queue-item fields are in-memory only and ignored on rollback.

- When an approved singer submission's YouTube download fails because the video is **unavailable** (private/deleted/blocked — the 2026-07-09 "Say My Name" private-video incident), the download worker now automatically advances to the next-best candidate version of the same song instead of dead-ending at a red ❌ the KJ had to fix by hand. Only a request with **no** playable candidate left surfaces the terminal failure (and now pushes the singer an honest "we couldn't find a playable version — your KJ has been notified").
- **No false rejections.** Transient failures (timeouts, HTTP 429, the `bgutil` PO-token helper being down, network blips — and any unrecognised error) retry the *same* candidate a bounded number of times before advancing, so a flaky network never discards a good video. Classification lives in a pure, exhaustively unit-tested `sing_resolve` module.
- On a successful fallback the request is rebound to the version that actually downloaded (so `/my-requests` shows the right one) and the singer gets a "we queued an alternate version" push.
- Mechanics: `media.download_video` records its failure reason on `media._last_error`; the single-threaded `_download_worker` classifies it and walks a ranked candidate list attached to the queue item (bounded to 3 candidates). The `versions[]` snapshot is preserved through `kj_pick` binding so multi-version songs — the common case — have alternates to try. YouTube-type fallback only in v1; cross-source (local/Divebar) fallback is a follow-up.

## 2026-07-17 - Disable all mpv audio processing (pitch + vocals guide) by default (v0.87.0)

**Deploy:** backend change (`mpv_manager.py`, `routes.py`, `config.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). No DB migration. Frontend hides the affected controls automatically on the next status/renderer poll (no cache-bust needed beyond the version bump).

- Added a single master switch, config `audio_processing_enabled` (**default `false`**), that gates **all** mpv audio-graph manipulation: the rubberband **pitch shift** *and* the **original-vocals guide mix**. When off, mpv is launched **without** the `--af=@rb:rubberband` filter and the guide is never attached, so the only thing that can play is the **raw selected audio track** — no mixing or pitch is even possible.
- Why: the original-vocals guide feature had two live playback bugs — (1) the guide occasionally played *instead of* the instrumental, and (2) when the "Original Vocals" slider was raised the guide was out of sync. Both trace to a race in `play()`: `_apply_vocals_mix()` runs before the master's embedded audio track is demuxed (`instrumental=None` in the logs), so the mix is skipped, `audio-add … auto` leaves the guide as the only selected track, and a later slider-raise engages the idle guide mid-song (desynced). The **guide data itself is correctly aligned** (verified to ~1 ms by cross-correlation) — this is purely a playback-path bug. Disabling the feature for now removes the risk while it's reworked.
- Frontend: no code change — the pitch controls hide when `renderer.supports_pitch` is false and the Original Vocals slider hides when `has_vocals_track` is false; both now track the flag (`supports_pitch` mirrors it; `has_vocals_track` requires it).
- **Re-enable** by setting `"audio_processing_enabled": true` in `config.json` and restarting kj-controller. The pitch/mix code is retained (and unit-tested for both on and off states) so it comes straight back — but the race above should be fixed before relying on the guide mix in a live show.

## 2026-07-16 - CDG progress readout no longer overshoots its total (v0.85.1)

**Deploy:** backend change (`mpv_manager.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). No DB or frontend change.

- Fixed the playback readout showing elapsed time *past* the total for CDG+MP3 songs (e.g. "3:53 / 3:21" on Portishead — Sour Times). For a CDG zip, mpv plays the `.cdg` graphics as the main file and attaches the `.mp3` as an external audio track. mpv's `duration` reflects the **graphics** stream, which often ends before the audio (a lyric-free outro), so `time-pos` (which follows the audio clock) overshot the reported total. The song always played correctly to the end — this was purely a display artifact.
- `get_status` now reports the **audio** length for CDG songs: on play, the attached `.mp3`'s duration is probed off the hot path (ffprobe via `probe_media_info`, in a daemon thread) and cached, then preferred over mpv's graphics `duration` when longer. Normal single-file playback is unchanged (no external audio → mpv's `duration` is used as before). Falls back to mpv's value if the probe fails or hasn't resolved yet.
- Hardened against edge cases: audio state is committed only after the track attaches, a `_song_gen` generation counter + `_audio_state_lock` reject a stale probe from a prior song, state is cleared on every termination path (stop/shutdown/EOF), and rehydrated + re-probed on reconnect after a controller restart mid-song.

## 2026-07-16 - Auto-text the next singer (v0.85.0)

_(Version note: this feature merged (#193) sharing 0.84.0 with the rotation-ticker release (#192, bumped to 0.84.0 by the #194 dedup). Re-versioned to 0.85.0 so each release has a unique `APP_VERSION` and the frontend cache-busts correctly.)_

**Deploy:** backend change (`routes.py`, `sing_store.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy in a maintenance window). Also frontend (`app.js`, `index.html`). No DB migration (reuses the `rotation_meta` key/value table).

- New opt-in toggle in the **Requests settings** modal: **"Auto-text the next singer"** (default off). Automates the KJ's manual habit of texting the up-next singer once the current song is safely underway.
- Behaviour: when the KJ presses **play on the top rotation entry (slot 1)**, a 20s timer is armed. If that same song is **still playing** when the timer fires, the "you're up next" SMS is auto-sent to the **slot-2** singer — but only if they have a mobile number on file and haven't already been texted for that entry. If the KJ stops the slot-1 song early (e.g. a no-show singer), nothing is sent, so no misleading text goes out.
- New route `POST /rotation/sms/auto-send` resolves the up-next singer, renders the default SMS template server-side, and re-validates the slot relationship + active playback server-side (target must be current slot 2, the played entry must still be slot 1 and its file still loaded/on screen) plus every eligibility guard (enabled, has-phone, not-already-sent, not-opted-out) as defence-in-depth. Manual `POST /rotation/sms/send` and the new auto-send now share a `_perform_sms_send` helper.
- New config field `auto_sms_next` on `GET/POST /rotation/requests/config`.

## 2026-07-16 - Auto-approve covers everything + "Try Another" version swap (v0.83.0)

**Deploy:** backend change (`sing.py`, `routes.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy between songs). Also frontend (`app.js`, `style.css`, `templates/index.html`) which takes effect on browser refresh.

- **Auto-approve now actually approves everything a guest KJ would want.** Previously it silently skipped multi-version (`kj_pick`) requests and never touched reorders, so an away-KJ still had to hand-approve most of the queue.
  - **Multi-version requests:** auto-approve now binds the request to a playable version automatically — walking the candidate snapshot best-first (the same order the admin picker marks ⭐ BEST) and taking the first that resolves. Even a song with no "good"/branded version still auto-binds to *something* playable; it only stays pending if literally nothing in the snapshot resolves.
  - **Reorders:** a singer's self-service reorder now applies immediately under auto-approve (it only shuffles that singer's own songs within slots they already hold, so there's nothing to vet).
- **New "Try Another" button** in Playback Controls (next to Pause/Restart/Stop). When a singer says the version that just started is a bad one, the KJ taps it to swap to a different **local** version of the same song instantly. Alternates come from a fast local-only search (`GET /playback/alternates`, new `local_only` path on `unified_search` — no ~8s Karaoke Nerds scrape); picking one relinks the rotation entry (playability-gated) then hot-swaps playback (mpv `loadfile replace`). Online-only versions still go through the 🔗 Link button.

## 2026-07-16 - Singer UI: your songs survive a refresh (v0.82.0)

**Deploy:** frontend-only (`static-sing/sing.js`, `static-sing/sing.css`, `templates/sing.html`) → auto-deploy pulls on the next browser refresh; **no service restart** and no playback interruption.

- A singer who refreshes their phone no longer loses sight of their submitted songs. The request ids + edit tokens were already persisted in `localStorage`; the app just never restored to them on reload. Now, on boot, if the device has songs for tonight, the singer lands straight on their **"Your songs tonight"** list (with the existing cancel / change / reorder controls).
- Added an always-visible **"🎤 My songs (N)" bar** on every other screen (landing, search, confirm) showing status at a glance (🎤 You're up! / 🎤 You're next / `#4 · ~10–15 min` / Waiting for KJ…). One tap opens the list. Hidden on the done screen (which is the list) and when the device owns no songs.
- **Stale-night pruning:** the event token is reused across nights and `localStorage` isn't cleared, so `/my-requests` night-scopes old ids out server-side; the client now prunes any id the server no longer returns so the count never shows phantom songs from a previous night. A fresh night cleanly shows the normal landing screen.
## 2026-07-09 - Singer self-service: change song + reorder your own (v0.79.0)

**Deploy:** backend change (`sing.py`, `sing_store.py`, `routes.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — maintenance window). Also frontend (`sing.js`, `app.js`, CSS). Additive DB migration (`sing_requests.supersedes_request_id`) — safe on existing DBs. Builds on the v0.78.0 `edit_token` ownership.

- Singers can **change the song** of their own request from the "your songs tonight" screen. A not-yet-approved request updates in place (stays pending). A request already in the rotation creates a *change* the KJ approves — on approval the new song takes over the original's queue slot (and downloads if needed) and the original is removed.
- Singers with 2+ queued songs can **reorder their own songs** (Up/Down). This becomes a *reorder* the KJ approves; it only moves that singer's songs within the slots they already occupy — it never jumps other singers.
- Both route through the existing KJ requests panel: a change shows as "✎ Change …", a reorder as "↕ Reorder — <singer>'s songs", each with the normal Approve/Reject.

## 2026-07-09 - Singer self-service: cancel your own song (v0.78.0)

**Deploy:** backend change (`sing.py`, `sing_store.py`) → **requires `systemctl restart kj-controller`** (interrupts playback — deploy in a maintenance window). Also frontend (`sing.js`, `app.js`, CSS). Additive DB migration (`sing_requests.edit_token`) — safe on existing DBs.

- Singers can cancel their own request from their phone ("your songs tonight" screen). A per-request secret (`edit_token`, minted at submit and stored on the device) proves ownership, so a singer can only cancel their own songs.
- A not-yet-approved request cancels instantly. A request already in the rotation is **soft-cancelled**: it stays visible to the KJ marked "Cancelled by singer" (struck-through + CANCELLED badge) with a **Dismiss** button to remove it, or set it back to **Waiting** to restore.
- Edit-song and reorder-your-own are coming in a follow-up; cancel ships first.

## 2026-07-08 - Singer UI: reliable song search + hardened confirm (v0.76.0)

**Deploy:** frontend-only (`static-sing/sing.js`, `static-sing/sing.css`) → auto-deploy pulls on the next browser refresh; **no service restart** and no playback interruption.

- Fixes the likely cause of "this isn't the song I picked": the singer search
  now discards a slow earlier query's response so it can't overwrite a newer
  one (ports the KJ link-search generation guard + latest-owner rule; debounce
  raised 300 → 700ms to match the shared live-scraping backend).
- The "Searching…" hint shows the instant you type, before the debounce fires.
- Freshly-rendered result/version buttons are briefly inert (~300ms) so a tap
  aimed at the previous layout can't select a row that just appeared.
- Confirm screen redesigned for mis-tap safety: song title/artist dominant, an
  explicit source line, a "you searched" breadcrumb, and clear "Yes — send to
  the KJ" / "← Pick a different song" actions.
- Version list marks the Best version and KJ-trusted brands, and collapses
  noisy commercial downloads behind a toggle when a good option is available.

## 2026-07-06 - Stop keeping yt-dlp thumbnail litter next to downloads (v0.72.3)

**Deploy:** backend change (`media.py`) → requires `systemctl restart kj-controller`.

- YouTube downloads no longer fetch or keep a `.webp` thumbnail. `download_video`
  had `writethumbnail: True` and the post-download step moved the thumbnail next
  to the mp4 — but nothing in the app uses it, so every download left a stray
  image beside the video.
- The download tidy step (`relocate_download_sidecars`) now **deletes** image
  sidecars (`.webp/.jpg/.jpeg/.png/.gif`) and only moves non-image sidecars
  (e.g. `.info.json`) next to the final video — defense-in-depth in case a
  thumbnail is ever written anyway.
- Existing stray `.webp` files under `downloads/youtube/` were removed on-device.

## 2026-07-06 - Match downloaded YouTube songs to their Karaoke Nerds row again (v0.72.2)

**Deploy:** backend change (`media.py` `list_items`) → requires
`systemctl restart kj-controller`. No frontend edit — both search surfaces read the
repaired field from `/media`, so they fix on the next browser refresh after restart.

**Bug:** In rotation-entry linking (and the standalone Karaoke Nerds panel), an
already-downloaded YouTube song no longer matched its Karaoke Nerds row. It surfaced
a redundant **"From YouTube — unverified"** row for the local file *and* offered a
pointless **"DL & Link"** re-download on the matching community row (e.g. Bastille –
Pompeii `yt-3QhmiCHjRHE`, downloaded, still offered as a fresh YouTube download).

**Root cause:** The frontend keys its Karaoke-Nerds→local dedup/match on each media
item's `youtube_id`. `list_items()` only set `youtube_id` from the **legacy**
`{11id}__{channel}__{title}` filename parser. Since the v0.54.1 canonical-slug rename,
downloads are named `Artist - Title [yt-<vid>].ext` and carry their id in the
canonical `media_id` (`yt-<vid>`) — the legacy parser no longer matches, so
`youtube_id` was **null on every current download** (verified on-device: 1003 `yt-`
downloads, 0 with `youtube_id`). The dedup map was therefore empty for all of them.
This is the community-download twin of the NOMAD-master case fixed in v0.71.0 (#169).

**Fix:** `list_items()` now derives `youtube_id` from the canonical `media_id` (the
11-char id after the `yt-` prefix) whenever the legacy parse didn't already set it.
One source-of-truth change repairs both the KJ linking modal and the standalone KN
panel. Verified against live `/media`: all 1003 downloads gain the correct id, zero
edge cases. 3 new unit tests (canonical-slug derivation, legacy-parse precedence,
non-YouTube ids untouched); full suite green.

## 2026-07-06 - Tech-details modal follow-ups: real folder path, full filepath, CDG zips (v0.72.1)

**Deploy:** backend change (`mediainfo.py` CDG/zip handling) → requires
`systemctl restart kj-controller`. Frontend changes take effect on browser refresh.

Follow-ups to v0.72.0 from device testing:
- **Folder line now shows each file's actual containing directory** (dirname of the
  file path) instead of the media-root. Two copies of the same song in different
  subdirs (e.g. `youtube/` vs `NOMAD-720p/`) were both showing `/opt/nomad/downloads`;
  now they're distinguishable.
- **Technical-details modal shows the full file path** under the title, so you can tell
  which copy of a song you're inspecting.
- **CDG+MP3 zips and bare `.cdg` files are now described** instead of showing
  "ffprobe failed": a zip is reported as `CDG + MP3 (zip)` with the extracted audio
  track's codec/duration; a bare `.cdg` as graphics-only. The modal only shows Video/
  Audio rows that actually exist (no more "Video: none").

## 2026-07-06 - Fade cleanup, tech-details modal, catalog row unify, upload organizing (v0.72.0)

**Deploy:** backend change (new `/media/info` route + `MediaIndex.import_upload`) →
requires `systemctl restart kj-controller`. Frontend changes take effect on browser refresh.

**Playback + Library UX:**
- Removed the custom-duration fade entry box + big **Fade** button from Playback Controls —
  the presets (3/6/10/20s) are enough.
- Click a **format pill** (the now-playing `MP4` pill, or a Library/Catalog row's pill) to
  open a **technical-details modal**: container, video codec + resolution + fps, audio codec
  + sample rate + channels, overall bitrate, duration, file size. Backed by a new
  `POST /media/info` ffprobe probe (`mediainfo.py`), path-validated for both internal media
  folders and the external catalog mount.
- **Catalog (4TB SSD) results now render identically to internal-storage rows** — same
  clickable name (copies), format pill, Preview + Play buttons — via the shared
  `createMediaItemLi` renderer. No Edit/Delete for catalog rows (they have no
  media_id/is_download). Deleted the bespoke inline catalog rendering. A folder/path line is
  now shown under every row (internal + catalog).

**Upload flow fix (loose-file bug):**
- Browser `POST /upload` was saving files **loose in the download-folder root** with a
  sanitized name and no `[up-<id>]` token — unlike every other ingestion path. It now routes
  through the identity pipeline (`MediaIndex.import_upload` → `_finalize_download_identity`),
  landing the file in `downloads/upload/<Artist - Title [up-<hash>]>` with a media_library
  row. Content-addressed → idempotent (identical bytes resolve to the same identity instead
  of piling up timestamped duplicates).
- **Cleanup note:** one pre-existing loose file
  (`downloads/Drop Nineteens - Angel (Final Karaoke Lossy 4k).mp4`) predates the fix and is
  still loose; relocating it is a one-off (its media_library row already has id
  `up-0b58c1be0330`).

## 2026-07-06 - Recognise NOMAD masters; stop suggesting YouTube for them (v0.71.0)

**Deploy:** backend change → requires `systemctl restart kj-controller`.

**Why:** a song we already hold in the deliberate NOMAD master mirror
(`downloads/NOMAD-720p/`, e.g. `NOMAD-1272 - Maximo Park - By the Monument.mp4`)
was shown in rotation search under **"From YouTube — unverified"**, and
KaraokeNerds independently offered a **YouTube "DL & Link"** download for the
exact release we play locally. Root cause: `unified_search` discarded the
master's `disc_id` when it took the clean media_library artist/title, so brand
resolution never saw the `NOMAD-####` prefix → `priority_class="unknown"` →
routed to the YouTube-unverified bucket. And nothing cross-referenced KN NOMAD
tracks against the local masters.

**What:**
- **Recognise the master** — `unified_search` now preserves the parsed
  `disc_id` for master-source rows, so `resolve_brand` sees `NOMAD-####` →
  `('NOMAD', 'community')`. The master leads as **Best — NOMAD (community)**
  with a **Play/Link** button (local file, no download). Gated on
  `source == master` so non-master curated rows can't gain a false brand from a
  hyphenated title.
- **Suppress the redundant KN row** — new `_suppress_mastered_kn_tracks` drops a
  KN track whose canonical brand is NOMAD when a local master already covers the
  same (normalized artist, title). Other brands on the same song (commercial /
  other community) are left as genuine alternatives. Runs before both the KJ
  (flat) and singer (grouped) branches, so both search surfaces are fixed.

Scope: NOMAD masters only. +8 tests (helper unit tests + route integration).

---

## 2026-07-05 - Crash detection also works after a reconnect (v0.68.1)

**Deploy:** backend change → requires `systemctl restart kj-controller`.

**Why:** v0.68.0 detected engine death via the Popen exit code (`process.poll()`),
but when kj-controller restarts while mpv/VLC *survives* (they're spawned with
`start_new_session`), the coordinator **reconnects** to the existing process and has
no Popen handle — so `process.poll()` couldn't see a later crash. Verified live: after
a deploy, an AV1 crash was **not** auto-recovered. **What:** when there's no Popen
handle (reconnected), `_notify_if_dead` falls back to a **debounced liveness probe**
(mpv IPC `idle-active` / VLC HTTP status; 2 consecutive failures required, so a
transient blip during a restart isn't mistaken for a crash). The spawned path is
unchanged. +5 unit tests.

## 2026-07-05 - Video-player crash detection, auto-recovery & operator notification (v0.68.0)

**Deploy:** backend change → requires `systemctl restart kj-controller` to take
effect. Frontend (banner/CSS) applies on browser refresh.

**Why:** An AV1 video reliably SIGSEGVs the mpv engine (in libavcodec 6.1.1). Until
now mpv just became a zombie and *every* subsequent song failed to load until the KJ
manually hit Fix — the real cause of the 2026-07-02 on-stage failure. ~25% of recent
downloads are AV1. (Fixing AV1 at the source — upgrading mpv/ffmpeg/dav1d — is separate
Track B device work; see `docs/archive/2026-07-05-mpv-av1-crash-findings.md`.)

**What (engine-agnostic — mpv *and* vlc):**
- **Detection:** each engine fires a new `on_engine_died` callback, once, only when
  `process.poll()` confirms the process actually exited **and** it isn't an intentional
  shutdown — so a normal song-end or a transient IPC/HTTP blip never trips it. Runs at the
  top of the monitor loop, so a death-while-idle is caught too.
- **Auto-recovery:** the coordinator restarts the dead engine (reusing
  `restart_instances()`), on a thread, with a **restart-loop guard**: ≥3 crashes of the
  *same* song within 60s stops auto-restarting and escalates instead of thrashing.
- **Operator notification:** `/status` gains `player_alert` + `player_health_events`;
  `POST /player-crash/ack` dismisses. The KJ UI shows an amber, acknowledge-driven banner
  (distinct from the red audio-error one) with **Retry song / Switch engine / Dismiss**,
  plus one System-log line per crash for history.

**Files:** `mpv_manager.py`, `vlc.py`, `playback.py`, `routes.py`, `templates/index.html`,
`static/app.js`, `static/style.css`, `pyproject.toml`. 24 new unit tests.

## 2026-07-03 - SMS status pill in-button + details modal (v0.67.0)

**Why:** The delivery marker added in v0.65.0 sat *after* the SMS button as a
separate span ("✓ delivered 2:16 AM"), which widened sent rows and knocked the
action-button columns out of alignment.

**What:** The status now lives *inside* the SMS button so it stays a fixed,
minimal width and every row's buttons line up:
- Not sent → `✉ SMS` (pulses if the singer is up-next). Sent → `✓ 13:07`
  (delivered, green) / `✗ 13:07` (failed, red) / `• 13:07` (pending, amber),
  24-hour time. Fixed `min-width` sized to the widest state with `tabular-nums`
  so times never jitter; the separate marker span is gone.
- Clicking a **sent** button opens a details modal: recipient, the **exact
  message body**, send time, delivery status, an up-front failure reason when it
  bounced, and an expandable **Technical info** section (Telnyx message ID, raw
  status, error, ISO timestamp, sending device). A **Resend** button hands off to
  the normal compose/send panel. A not-yet-sent button still opens compose
  directly.
- New backend endpoint `POST /rotation/sms/detail` returns the last send's full
  detail for a row (keyed on the globally-unique rotation_entry_id).

**Deploy:** frontend + the new `routes.py` endpoint. The compact button/modal are
frontend — visible on next browser load once `static/…?v=` busts (version read at
startup → new query param after a restart, or a hard refresh). The details modal
needs the `/rotation/sms/detail` endpoint, which requires the next service
**restart** to exist; until then the button still renders and clicking a sent one
shows a graceful "could not load" until the restart. `kj-autodeploy.service` is
inactive → manual `git pull` on the device; do the restart **between shows**.

---

## 2026-07-03 - Split singer count/wait into two happiness-coloured pills (v0.66.2)

**Why:** The rotation row packed two facts into one pill (`×4 · 33m`, or a bare
`NEW` badge) whose colour meant "KJ, prioritise this singer" — 0-sung was green,
5+ was red. That's backwards from how a KJ actually reads the room: the colour
you want at a glance is *how happy is this singer likely feeling*. And new
singers showed only `NEW` with no wait time, even though they've been waiting
since their first song was entered — exactly the person you don't want to lose
track of.

**What:**
- Two separate compact pills per row: (1) **sing count** `×N`, always shown
  including `×0` (the `NEW` badge is retired); (2) **wait time**.
- Colours now consistently mean **green = happy / red = unhappy** from the
  singer's perspective:
  - Count: `<2` red · `2–4` yellow · `≥5` green.
  - Wait: `≤20m` green · `21–45m` yellow · `>45m` or unknown (`∞`) red.
- **New singers now get a wait pill too**, measured from when their first song
  entered the rotation — `rotation_store.get_first_entered_times()` (earliest
  `created_at` per singer). `routes._add_last_sang` → `_add_wait_pills` sets
  `last_sang_minutes` (tooltip wording) plus `wait_minutes`
  (= last-sang, else first-entered; group entries surface the longest wait).
- The Song Stats section's Sung pill uses the same convention so a given count
  reads identically everywhere.
- Tests: store unit (`TestGetFirstEnteredTimes`), route integration
  (`wait_minutes`), and an e2e tier regression (`TestSingerHappinessPills`)
  that renders every colour band in a real browser.

**Deploy:** touches `routes.py` + `rotation_store.py`, so a service **restart**
is required for the new `wait_minutes` field. `kj-autodeploy.service` is
currently inactive → deploy is a manual `git pull` on the device; **do the
restart between shows, never mid-song.** Until restart the frontend degrades
(old combined pill served from the old `app.js`).

**Note:** this flips the established rotation-row colour meaning (green used to
say "give this singer a turn"). Intentional, per the happiness framing above.

---

## 2026-07-03 - Fix false "audio device issue" banner in mpv mode (v0.66.1)

**Deploy:** backend change → requires `systemctl restart kj-controller` to take
effect (interrupts active playback — restart between songs).

**Why:** During a live show the mpv backend raised the red *"Audio device issue
detected"* banner on song after song while audio was actually playing fine — the
journal showed zero ALSA errors, flagged songs played to completion, and the same
files played instantly under VLC. The KJ had to fall back to the VLC backend
mid-show. Two bugs conspired, neither an actual audio fault:

1. **`_send_ipc` could return `None` spuriously.** mpv broadcasts async event lines
   (playback-restart, property changes, …) on *every* client connection, interleaved
   with command replies. The old code read only until the *first* newline, so an
   event arriving before the reply was returned instead — and
   `_get_property("time-pos")` then saw `None`. Worst right as a video starts (peak
   event chatter), i.e. exactly when the progress check runs.
2. **The progress check took a single 3-second sample.** A cold 4K file (freshly
   downloaded YouTube mp4) can sit at `time-pos == 0` for a few seconds while it
   starts, so one sample misread a slow start as a stalled/silent player and set the
   banner. Clicking **Fix** restarted mpv — interrupting playback that was actually
   fine — and the fresh instance could false-positive again, producing the on-stage
   loop.

**What:**
- **`_send_ipc` tags each command with a unique `request_id` and reads whole lines
  until the reply with that id arrives**, skipping async events (bounded by the 5s
  socket timeout).
- **`_verify_playback_progress` (extracted from the nested `verify()`) polls instead
  of single-sampling**: succeeds the instant `time-pos` advances, flags only if still
  stuck after `PLAYBACK_VERIFY_TIMEOUT` (10s). Genuine stalls are still caught.
- Banner wording softened to *"Playback may not be progressing…"* — accurate for what
  the check measures.

**Files:** `mpv_manager.py`, `templates/index.html`, `pyproject.toml`. Tests: 6 new
unit tests in `tests/unit/test_mpv_karaoke_player.py`.

## 2026-07-03 - Playback Controls: volumes stacked left, Seek long on the right (v0.66.0)

**Why:** The Playback Controls sliders had drifted into a confusing layout: Seek
sat in the left column with Karaoke Volume beside it and Filler Volume below.
Root cause — #154's `.fade-controls` auto-placed into column 2 of the
`.playback-controls` `auto 1fr` grid (next to the button group), displacing Seek
into the sliders' first cell. `TestPlaybackControlsUnified` had been red on `main`
because of this (no pytest CI to catch it).

**What:** Wrapped the three sliders in `.pc-sliders` — a dedicated 2-column grid
isolated from the button/fade rows above:
- **Left column** (`.pc-volumes`): Karaoke Volume over Filler Volume, stacked at
  equal width.
- **Right column**: Seek, the long bar, vertically centred against the volume
  stack.
- Each `.pc-slider-row` keeps the label-in-col-1 / slider-in-col-2 pairing.
- Scoped to ≥769px; below that everything stacks full-width as before.
- `TestPlaybackControlsUnified` rewritten to assert the new split layout (passes
  in both simple and advanced modes).

**Deploy:** frontend-only (HTML + CSS). Appears on next browser load once
`static/…?v=` busts (version read at startup → new query param after a restart,
or a hard refresh). `kj-autodeploy.service` is inactive → manual `git pull` on
the device; no restart strictly required for CSS/HTML, but the `?v=` bump only
updates after a restart (else hard-refresh the KJ browser).

---

## 2026-07-03 - SMS delivery status on rotation rows + up-next nudge (v0.65.0)

**Why:** A live-show SMS outage (the sending number was never linked to the
approved 10DLC campaign → every send hard-rejected with carrier error `40010`)
went unnoticed for ~2 weeks because the rotation row showed an optimistic
"sent 11:39 PM" marker whenever an SMS was *accepted* by Telnyx (HTTP-2xx =
queued). The real outcome arrives later via the Telnyx delivery-receipt (DLR)
webhook, which writes `delivered` / `delivery_failed` to `sms_log.status` — but
the frontend only styled the send-time `failed` string, never the DLR
`delivery_failed`, so carrier rejections rendered as a plain neutral "sent".

**What:**
- `routes.py` (`_add_sms_status`): add `last_error` to each row's `sms` block so
  the failure tooltip can explain *why* (e.g. `40010 Not 10DLC registered`,
  opted-out, carrier reject). Docstring updated for the DLR statuses.
- `static/app.js`: `smsDeliveryState()` collapses the raw status into
  delivered / failed / pending (the failure set now includes the DLR statuses).
  Marker renders ✓ delivered (green) / ✗ failed (red) / ⋯ sent (amber); the SMS
  button becomes a red **Retry** on failure.
- Up-next nudge: when the up-next singer has a phone but no SMS has been sent
  yet, the SMS button pulses (subtle brand-pink glow; respects
  `prefers-reduced-motion`).
- Tests: `/rotation` surfaces `last_status` + `last_error` for delivered and
  `delivery_failed` DLRs.

**Deploy:** frontend + a tiny additive `routes.py` field. The ✓/✗/⋯ colours are
frontend — they appear on the next browser load once `app.js?v=` busts (version
read at startup → new query param after a restart, or a hard refresh). The
`last_error` tooltip text needs the next service **restart** to take effect.
`kj-autodeploy.service` is currently inactive → deploy is a manual `git pull` on
the device; **do the restart between shows, never mid-song.**

---

## 2026-07-03 - Version renumber: 0.64.2 (avoid collision with concurrent #154)

**Why:** PR #155 (the source-id token fix below) and PR #154 (fade-out controls on
one compact line — CSS only, no changelog entry) both merged as `v0.64.1` from
concurrent branches. Renumber HEAD to `0.64.2` so the deployed version is unique and
strictly later. No code change — version string only. The `v0.64.1` label now refers
to the #154 CSS tweak; the token fix ships as `0.64.2`.

---

## 2026-07-03 - Fix: source-id token leaking into rotation song names (v0.64.2, was v0.64.1)

**Why:** During a live show, some rotation entries displayed the raw media-id slug
token in the song name, e.g. `Vienna [yt-I8wu3lLbB0k] - Billy Joel` and
`Sabrina Carpenter - Go Go Juice [yt-q0rHs_xFuSk]`. Root cause: the P1–P4
download-naming rename (v0.54.1) renamed downloaded files to the canonical slug
`Artist - Title [media_id].ext`, but `unified_search()` still derived a search
result's artist/title by calling `parse_karaoke_filename()` on the raw on-disk
filename. That parser splits on ` - ` and never strips the trailing `[media_id]`
token, so the token stuck to the **title**. The polluted title then flowed into
both the singer-facing pick (`_format_song_text` → `Title - Artist`) and the
KJ-side add/link (`Artist - Title`), which is why the same bug appeared in two
orderings. Pre-rename YouTube files (`VIDEOID__…`) never hit this, and SSD-library
results (pre-parsed via external catalog) were unaffected. Note the `media_library`
rows themselves were always clean — this was purely a display-build defect.

**What:**
- `unified_search()` downloaded-media branch now prefers the clean, curated
  `media_library` identity (looked up by path) for a file's artist/title. The scan
  already resolves the real artist/title into `media_library`, so search reuses it.
- When no `media_library` row exists, it falls back to
  `parse_karaoke_filename(naming.strip_media_id_token(filename))` so the token is
  stripped before the deterministic parse. The `display_name` fallback is likewise
  token-stripped.
- Fixes the source that feeds both the singer `/sing/search` and KJ
  `/rotation/search` result sets, so no polluted names reach either consumer.

**Deploy:** Backend change (`routes.py`) — requires a `kj-controller` restart to take
effect. Safe to deploy between singers / after the show. Existing polluted rotation
rows (`song_artist` free-text) are display-only and can be corrected in-app or left to
age out; this fix prevents new ones.

---

## 2026-07-02 - Reliable Fade Out on both engines + selectable durations (v0.64.0)

**Why:** The Fade Out button was "only sometimes clickable." It was enabled only when
`/status.state` was exactly `playing`/`paused`, but that live state flickers to
`stopped`: on the VLC renderer, VLC's HTTP status reports `stopped` transiently for ~5s
after each play/seek (the end-of-song monitor guards this, but `get_status()` — read by
the button — did not), and a status HTTP blip (`_send` timeout → `None`) also reads as
`stopped`. mpv is steadier but not immune. Separately, the fade length was hardcoded to
3s; the KJ wants to choose it per song.

**What:**
- **Availability (renderer-agnostic):** Fade / Restart / Stop now gate on whether a song
  is *loaded* (`current_playing_path`, a stable signal set on play and cleared only by a
  real stop/fadeout or the guarded monitor) instead of the flaky live state.
- **VLC state steadied at the source:** `VlcKaraokePlayer.get_status()` now mirrors the
  monitor's 5s post-play/seek guard and treats an HTTP blip while a song is loaded as
  last-known `playing`, so its reported state matches mpv's reliability (also stops the
  now-playing pill flickering "Stopped").
- **Selectable durations:** preset buttons 3 / 6 / 10 / 20s + a custom 1–60s field.
  `POST /control` accepts an optional `duration_s` (default 3.0, clamped `[0.5, 60]`),
  forwarded through the polymorphic `coordinator.fadeout` to both engines. A shared
  `fade_steps()` (`karaoke_player.py`) scales the volume ramp with duration so long fades
  are smooth on both renderers. The frontend's post-fade reset now scales with the chosen
  length (was a fixed 3.5s) so buttons don't re-enable mid-fade.

**Deploy:** Backend change (`routes.py`, `vlc.py`, `mpv_manager.py`, `karaoke_player.py`)
→ requires `sudo systemctl restart kj-controller` (interrupts active playback). Ship
**off-show**. (The frontend gating half alone is a no-restart change, but this ships as
one unit.)

---

## 2026-06-30 - Pair a loose CDG with its sibling MP3 at download (v0.48.0)

**Why:** v0.46.0 (#124) *blocks* a silent bare `.cdg`, but for brands that store a
CDG's graphics and audio as two separate Drive files (e.g. Sandell Karaoke), the
divebar index exposes them as independent track rows — so clicking the `cdg` row
downloads a graphics-only file that is then rejected, leaving the song unobtainable.
~2,665 such loose CDG+MP3 pairs are mirrored in GCS.

**What:**
- When a divebar track's `format` is `cdg`, resolve its sibling audio via the divebar
  API (`divebar.find_sibling_audio` — re-search the song, match the same brand and the
  same `drive_path` basename with the extension swapped), download **both** the `.cdg`
  and the `.mp3`, and package them into a single `divebar__*.zip`
  (`media.download_cdg_pair`). The zip passes the existing `cdg_zip` gate and plays
  exactly like any other CDG — no `/play` changes needed.
- A shared resolver (`routes._resolve_divebar_spec`) centralises the single-vs-paired
  decision across all three divebar enqueue sites (`/divebar/download`,
  `/rotation/download-and-link`, `approve_sing_request`); the download worker dispatches
  `pair` items to `download_cdg_pair`. If no sibling audio exists in the mirror, the
  request **fails fast** (422 / clear error) and no file is created.

**Deploy:** Backend change → requires `sudo systemctl restart kj-controller` (interrupts
active playback). Autodeploy is OFF — pull + restart manually, off-show.

---

## 2026-06-30 - Block silent bare .cdg + show file type/extension (v0.46.0)

**Why:** A bare `.cdg` (graphics-only, e.g. `divebar__SDK - ABBA - Dancing Queen.cdg`)
is a first-class indexed media type, so it showed in Available Songs and was
link/play-eligible — but playing it on the main screen is **silent** (embarrassing
mid-show). The old gate even allowed it (ffmpeg's `cdgraphics` demuxer presents a
`.cdg` as a video stream, so the verdict's video-only check passed), and `/play`
didn't gate at all. The UI also showed no file type/extension, so a KJ couldn't tell
a `cdg-zip` from a bare `.cdg` from an `.mp4` before clicking.

**What:**
- `classify_kind` now returns `cdg_bare` for a standalone `.cdg`. A bare `.cdg` is
  playable/linkable **only** when a same-stem audio file sits beside it (`X.cdg` +
  `X.mp3` — `playability.sibling_cdg_audio`). The playability verdict folds `cdg_bare`
  into the `cdg_zip` branch, so `/rotation/link` **and** downloads reject an audioless
  `.cdg` automatically. `/play` gains the matching guard (400 + clear message; when a
  sibling exists, mpv plays the `.cdg`+sibling, VLC plays the sibling and auto-finds
  the `.cdg`).
- Available Songs rows now show a `kind · .ext` badge (`cdg-zip · .zip`, `mp4 · .mp4`,
  …) via `utils.media_type_label`; a no-audio `.cdg` gets a red "no audio" tag, is
  dimmed, and its click no longer attempts a silent play.
- The preview modal header shows the file type + extension; a bare `.cdg` with a
  sibling previews as CDG, without one shows "Graphics-only .cdg — no audio track."

**Deploy steps:** Backend change → requires a service restart (interrupts active
playback); deploy off-show: `git pull` + `sudo systemctl restart kj-controller`, then
hard-refresh the KJ browser. No new dependencies.

---

## 2026-06-30 - Playability checker made deterministic (v0.45.0)

**Why:** A manual review of 166 files flagged by the full-library playability sweep
found **~90% were false positives** (88% of flagged video, 91% of flagged CD+G). Whole
commercial discs were flagged 100% yet played fine. The checker's verdict leaned on
signals that are environment-fragile rather than deterministic, so it could not be
trusted as a delete list — and because the CD+G verdict also feeds the live
link/upload/download gates, the box was false-rejecting playable commercial CD+G discs.

**Root causes (all fixed):**
- **Render frame-capture was a hard gate.** Headless-Xvfb pixel-proof is too
  environment-sensitive (51 video false positives). Now a **diagnostic only** — it never
  gates `overall_ok`; per-renderer "playable" flags are still recorded for the VLC-vs-mpv
  matrix.
- **`ffmpeg -xerror`** aborted on the *recoverable* cdgraphics `tile is out of range`
  warning, failing valid discs (~57 CD+G false positives). Removed; decode `ok` now means
  ffmpeg ran to completion (rc == 0). Recoverable warnings are recorded, never gate.
- **180 s decode timeout** was too short under the `nice -n19 ionice -c3` throttle for long
  files (15 false positives). Deep-decode timeout now scales with duration.
- **CD+G audio detection was `.mp3`-only**, missing `.m4a`/`.wav`/etc. (7 false positives).
  Now accepts all common audio formats.
- **Fragile unzip** crashed on a single corrupt member (`zlib Error -3`) where the good
  `.cdg`/`.mp3` extract fine (6 false positives). Now falls back to system `unzip`, which
  skips the bad member.

**Also:**
- **mpv CD+G render fixed.** The mpv diagnostic now attaches the companion audio
  (`--audio-file=`, mirroring production `loadfile` + `audio-add`) so mpv has a timeline to
  seek into — the earlier "mpv can't render CD+G" finding was a test artifact of handing it
  a bare, timeline-less `.cdg`.
- **Download gate quarantines, never deletes.** A rejected download (and its sidecars) is
  moved to a `_playability_quarantine/` subdir (skipped by `scan()`) instead of being
  deleted — an automated verdict can be wrong, so it must never irreversibly destroy a file.
  Link/upload still hard-block (recoverable 422).
- **Batch is decode-only by default** (fast, no Xvfb). The VLC-vs-mpv render matrix is now
  opt-in via `--render-matrix`. The report's "unplayable" list keys on the deterministic
  verdict.

Validated against the 166-file review set: the fixed checker flags only the genuinely-broken
files (truncated downloads, no-audio/no-stream, corrupt zips) and passes the rest.

**Deploy:** backend change — requires `git pull` + `sudo systemctl restart kj-controller`
(interrupts playback; do off-show). The pending full-library batch should be re-run with the
fixed, decode-only checker.

---

## 2026-06-30 - In-browser file preview playback (v0.44.0)

**Why:** When several versions of a song surface in the rotation "Link song"
search (local downloads, KaraokeNerds/YouTube, divebar GCS mirror), there was no
way to audition them before linking — the only way to hear/see a file was to play
it on the device's HDMI/PA, impossible mid-show.

**What:** A `▶` preview button on every link-search row and Available Songs row
opens a modal that plays the file **in the browser** (small video render + audio,
with seek), without ever touching the primary player or device A/V output — safe to
use while a singer is performing. Delivery is chosen per file:

- H.264/AAC mp4 + webm (local or GCS) → HTTP byte-range to `<video>` (zero CPU).
- CDG zips → inner `.mp3` + `.cdg` rendered in a `<canvas>` synced to `<audio>`
  (zero CPU, perfect seek) via the new dependency-free `static/cdg.js`.
- audio → byte-range `<audio>`.
- mkv/avi/odd-codec mp4 → ffmpeg→HLS transcode (≈480p, niced, single-job),
  **cached on disk** so any file transcodes at most once, ever.
- YouTube candidates → IFrame embed; divebar GCS files → fetched once into the
  cache then handled like a local file.

New modules: `preview.py` (`PreviewService` + `parse_range`), `preview_cache.py`,
`preview_transcode.py`; frontend `static/preview.js`, `static/cdg.js`,
`static/vendor/hls.min.js`. New routes under `/preview/*`. New config:
`preview_cache_dir`, `preview_cache_max_bytes` (8 GiB LRU), `preview_transcode_height`,
`preview_transcode_preset`.

**Deploy steps:** Backend change → requires a service restart (interrupts active
playback); deploy off-show: `git pull` + `sudo systemctl restart kj-controller`.
Frontend assets are served versioned (`?v={{ app_version }}`); hard-refresh the KJ
browser if it had the old page cached. Requires `ffmpeg`/`ffprobe` on the device
(already present). The preview cache directory is created on first use under
`<download_folder>/.preview-cache` unless `preview_cache_dir` is set; point it at the
roomiest mount (e.g. the 4TB SSD) if desired.

---

## 2026-06-29 - Rotation "Link song" search row polish (v0.43.2)

**Why:** Follow-up polish to the v0.43.0 search dropdown. The format pills
(e.g. `cdg+mp3`) and brand codes (e.g. `KV`) didn't line up into clean columns —
local rows sat 8px out of step with Karaoke Nerds / Divebar rows because each row
type used different inter-column spacing. One "Link" button also rendered smaller
than the rest (its font-size wasn't rem-anchored), and the ⭐ trusted-brand marker
had no explanation on hover.

**What:**
- **Aligned tag columns.** Format and brand pills now occupy fixed-width, right-aligned
  slots (`rotTagsHtml`) so they form consistent columns across every row type and group.
  Normalized the row flex spacing in the dropdown (`.kn-track` / `.kn-local-match` share
  one `gap`; the actions column's stray `margin-left` is dropped) so the slots land at the
  same x regardless of source.
- **Uniform controls.** Unified `.kn-play-btn` / `.kn-download-btn` sizing
  (rem-anchored font-size, shared padding/min-width) — all Link / DL & Link buttons now
  match. Fixed the one-off smaller button.
- **Tooltips.** ⭐ now has a "Reliably high-quality brand (KJ-trusted)" title and the
  **Best** pill a "Best available version for this song" title.
- Fixed a stale `test_css_loaded` e2e assertion left by the v0.43.1 cache-bust (the
  stylesheet `href` now carries a `?v=` query string).

**Deploy:** Frontend-only (JS/CSS) + version bump. `git pull` + restart busts the
cache via the new `?v=0.43.2`; takes effect on next browser refresh.

---

## 2026-06-29 - Rotation "Link song" search UX overhaul (v0.43.0)

**Why:** Linking a song to a rotation entry was slow and noisy during live shows:
the initial search didn't fire until you typed a throwaway character; there was no
"searching" feedback so you'd mash space and waste scrapes; clicking anywhere off the
results list wiped them (forcing a multi-second re-scrape); file type and download
source were shown inconsistently; popular tracks buried the good versions under 50+
low-quality commercial cover-band downloads; and the "Unknown" section lumped the
trusted 4TB-SSD library together with messy YouTube downloads.

**What (all in the rotation Link/Add search dropdown):**
- **Instant initial search.** Opening Link now fires the search immediately. Root cause
  of the old lag was a global "close on outside click" handler that fired on the *same*
  click that opened link mode and cleared the pending search timer — that handler is
  removed (#1, #4). The list now persists until Cancel / Esc / a completed link.
- **Dedicated Search button + "Searching…" indicator** beside the song input, so you can
  re-trigger on demand and always see when a search is in flight (#2).
- **File-type badge on every row** (mp4 / cdg+mp3 / …) and a **source badge** (GCS / Drive
  / YouTube) beside every "DL & Link" button so you know what you're downloading (#3).
- **Collapse low-quality commercial noise.** Non-"KJ-stated" commercial *download* options
  fold under a "▸ N more commercial versions to download" expander whenever a good option
  (community, or a stated-commercial brand) is already visible. The trusted set is the
  single source of truth already in `version_priority.py` (`COMMERCIAL_STATED` /
  `COMMUNITY_STATED`); stars now mark stated brands (#5A).
- **Meaningful groups instead of "Unknown."** Unknown-brand local files are split by the
  backend (`local_grouping.py`) into "Library — Karaoke - Digital/Active|Dead|…" (by SSD
  folder) and "From YouTube — community brand" vs "From YouTube — unverified" (by filename
  brand / our GCS-mirror naming / cross-reference against community brands in the same
  search) (#5B). Recognized-brand local files still sort into Community/Commercial.

**Deploy:** kj-autodeploy is OFF — deploy manually (`git pull` + service restart). This
release includes backend changes (`routes.py`, `version_priority.py`, new
`local_grouping.py`), so a **service restart is required** and will interrupt active
playback — restart between singers.

---

## 2026-06-04 — Fix stale results in rotation link search (v0.35.1)

**What changed**
- `doRotationSearch` (`static/app.js`) now bumps `rotSearchGen` at the start of every
  query, so an earlier, slower in-flight `/rotation/search` request supersedes itself
  and is discarded instead of rendered. Fixes the bug where the link autocomplete would
  show results for an *earlier* partial query (e.g. `frank`) after you'd finished typing
  a fuller one (e.g. `frank might`) — caused by out-of-order responses, since the live
  Karaoke Nerds scrape has highly variable latency (broad queries return more, slower).
  The latest query now always wins regardless of which response lands last.
- Input debounce raised 300ms → 700ms. `/rotation/search` does a live Karaoke Nerds
  scrape, so a longer debounce avoids firing intermediate queries on every keystroke
  (fewer wasted scrapes). Correctness is guaranteed by `rotSearchGen`, not the debounce.
- New e2e regression test `TestRotationSearchRace` reproduces the race in a real browser
  (shims `window.fetch` so a broad query resolves after a narrow one) — fails without the
  guard, passes with it.

**Deploy steps**
- Frontend + version-bump only (no Python behavior change). Auto-deploy pulls the code;
  the version bump (0.35.0 → 0.35.1) busts the `app.js?v=` cache so browsers load the fix
  on next refresh. No service restart required.

## 2026-06-04 — Unified song-text normalization + fuzzy matching

**What changed**
- New `text_normalize.py` (+ `static/text_normalize.js` twin, node-parity-tested) is
  the single source of truth for search normalization: `&`↔`and`, numbers↔words,
  diacritics/Unicode, `feat.`, abbreviations (pt/vs), apostrophes/punctuation. Every
  search call site (catalog FTS index+query, the `media_trigram` index,
  `routes.unified_search` local filter, `routes._normalize_song_key` grouping, and the
  frontend `app.js`) now routes through it. Fixes the "Simon and Garfunkel" vs
  "Simon & Garfunkel" link bug.
- rapidfuzz fuzzy fallback for typos (token-overlap gated, bm25-ranked `media_trigram`
  candidates). **New dependency: `rapidfuzz` (in `requirements.txt`).**
- `NORMALIZER_VERSION` stamp + `index_is_stale()` startup warning; `scripts/reindex_catalog.py`;
  recall metrics harness (`scripts/search_metrics.py`); 975 real rotation-history queries
  captured for regression testing. Decision: bracketed qualifiers like `(Live)` are NOT
  stripped, so version grouping is more granular than before.

**DEPLOY PROCEDURE (required for any normalizer change — order matters)**
Auto-deploy only `git pull`s; it does NOT install deps, reindex, or restart. On each device:
1. `git pull` (auto-deploy handles this).
2. **Install new deps in the venv** — `catalog.py` imports `rapidfuzz` at module load,
   so the service will NOT restart without it:
   `/opt/nomad/kjbox/kj-controller/venv/bin/pip install -r requirements.txt`
3. **Reindex** (full rebuild of FTS + trigram over ~398K rows; `reindex_catalog.py` calls
   `init_schema()` first, so it creates `media_trigram`/`catalog_meta` on a pre-existing DB):
   `/opt/nomad/kjbox/kj-controller/venv/bin/python scripts/reindex_catalog.py`
4. **Restart** (interrupts playback): `sudo systemctl restart kj-controller`
   (backend change — must restart to take effect; service runs on 127.0.0.1:5001).
Until reindexed, the query normalizer and the index disagree → degraded search + a stale-index
log warning.

**Deployment status**
- NomadPC: DEPLOYED + verified live 2026-06-04 (398,446 rows reindexed; `/search` for
  "Sound Of Silence - Simon and Garfunkel" returns the "& Garfunkel" rows).
- NomadPi: NOT yet deployed — run the procedure above if it's used for shows.
