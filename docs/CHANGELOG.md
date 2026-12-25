# Change Log

Device configuration changes. For Pi details, see [archive/NOMADPI-DETAILS.md](archive/NOMADPI-DETAILS.md). For mini PC setup, see [MINIPC-SETUP.md](MINIPC-SETUP.md).

## 2026-12-25 - Song identifier: typing the start of a title asks "Which one?" (v0.162.5)

On 2026-11-26 a singer typed "Me and julio" and the identifier auto-picked Ali G & Shaggy — Me Julie (fuzzy
"julio" ≈ "julie"); he requested it and it played. Now, when the leading guess is only a fuzzy title match and a
shown song's title starts with exactly what was typed, the singer gets "Which one?" with that song first. Checked
against every real query in `search_log.db` with the new `scripts/song_id_replay.py`: 12 of 3,254 changed. The
frozen held-out eval set didn't change. Details: SONG-IDENTIFICATION.md §8.

## 2026-12-22 - Remote access locked down: SSH keys-only, kjvnc retired, VNC allowlist, Tailscale re-joined (v0.162.1–v0.162.3)

The Cloudflare tunnel had exposed two things to the internet with no Access login: password SSH (`kjssh`) and VNC
via websockify (`kjvnc`). Now:

- **SSH:** `/etc/ssh/sshd_config.d/10-tunnel-keys-only.conf`: passwords only from LAN/Tailscale; keys anywhere
  (2026-12-21). Build host's Autopilot key authorised for `nomad`.
- **VNC preview:** `kjvnc.nomadkaraoke.com` deleted (karaoke-gen #1291); the KJ page uses
  `kjbox.nomadkaraoke.com/websockify` behind the KJ Controller Access app (#357).
- **VNC allowlist:** only localhost, the KJ LAN (192.168.8.0/24) and the tailnet reach VNC: x11vnc `-allow` drop-in,
  websockify bound to 127.0.0.1 (`websockify_listen`, #359), Caddy `remote_ip` on `/websockify`.
- **websockify orphan:** with `KillMode=process` websockify survived every restart since 2026-12-12, so new options
  never applied; startup now stops a stale one first (#360).
- **Tailscale:** re-joined Andrew's beveradb tailnet as `nomadpc.taildb15c0.ts.net` (100.65.135.97),
  `--accept-dns=false`. RealVNC default entry: `nomadpc.taildb15c0.ts.net`. Details: MINIPC-SETUP.md §1.5, §2.5, §5.5.

## 2026-12-21 - Remade Nomad releases replace the old ones (v0.162.0)

Andrew is remaking early Nomad tracks (e.g. NOMAD-0165 "This Is Me Smiling - So Excited to Sleep", 2023, remade as
NOMAD-1986). gen's admin **Replaces Old** action (gen v0.302.0) deletes the old release everywhere it controls and
publishes `gs://nomadkaraoke-divebar-files/files/Nomad Karaoke/release-replacements.json`. The master-sync timer now
downloads it to `~/kjdata/release-replacements.json` (next to rotation.db; a copy in the NOMAD-720p mirror would be
deleted by reconcile) and pokes `POST /library/replacements/apply`. The box then:

- hides every copy of a replaced release from search (local, Library panel, singer search, Divebar rows), which
  matters for the old file on the 4TB library drive that nothing deletes;
- moves rotation entries that aren't on stage or done onto the new master once it has arrived (on manifest change,
  on new masters, and at startup);
- links the remake whenever a KJ links an old copy by hand.

`GET /library/replacements` lists them. Matching is by the `NOMAD-#### - ` filename prefix. A failed or malformed
download keeps the previous copy.

## 2026-12-18 - "Film privately, don't post" for a singer (v0.161.0)

Andrew: two singers "both wanted me to record them and share the clips with them privately, not post online". The 📷
menu (rotation rows and the Singers panel) gains **Film privately, don't post** for the night. The marker then reads
"📷 Film privately", solid blue when the singer is up now or next. Those songs are never `postable` in
`/history/night-media` (reason `private_clips`), and only the KJ can change the mark: a "yes" from the singer's phone
or on one song doesn't undo it. night-clips v0.6.4 labels them "send privately" in its consent panel.

## 2026-12-18 - Photo consent on every row of the Singers panel (v0.160.0)

Andrew: "tonight singer Ky said yes to social photo posting, Mj said no - how can i record that?" The 📷 marker was
only on rotation rows, so once a singer's last song was done there was nowhere to set it. The Singers panel (Active,
Done and Gone) now shows the same marker beside each name: tap for "OK all night" / "No photos all night". Per-song
choices stay on the rotation row. `singer_stats` gains `photo_consent` ("yes"/"no"/null).

## 2026-12-13 - Auto Order weaves a crowd of new singers in with the regulars (v0.159.0)

Andrew: "a big group came in, and the 'new singers go first' rule was too broadly applied ... the regulars
go from having an expected wait time of 10-30 minutes to all having to wait over an hour". On 12-10, 31 new
singers arrived in four waves after the first hour and regulars went from ~20 min to 83-95 min between songs.
- **At most 2 first songs in any 3 rows**: a crowd is woven in two at a time with someone who has already
  sung between each pair. A KJ bump still wins; a normal night (1-2 newcomers at once) is unaffected.
- **No catching up**: songs sung are counted against how long someone has been here, so a late arrival's 2nd
  and 3rd songs no longer jump regulars who've been here since 9pm.
- **Overdue sooner**: the "waited too long" boost starts at 45 min (was 60) and is stronger (700 per 30 min,
  was 450), so a regular breaks through a stream of newcomers well before the old ~90 min.
- Replaying every recorded night: on 12-10 regulars' wait for a next turn p90 90 -> 72 min (worst 97 -> 79);
  newcomers' first song typical 28 -> 51 min (worst 61 -> 82); quiet nights unchanged. 20 people walking
  in at once: regulars' worst gap ~130 -> ~99 min. If newcomers' first waits feel too long, 3-in-4 is the
  gentler setting (see the design doc). New whole-night harness
  `scripts/auto_order_replay.py`; design + numbers in `archive/2026-12-13-new-singer-weave-plan.md`.
- "How Auto Order works" gains the new rules and two examples (a crowd arriving; a late arrival).

## 2026-12-12 - SSD banner clears as soon as a restart finishes (v0.158.1)

Live test of v0.158.0 on NomadPC: Restart SSD (18 s) and sleep → wake (drive's port really off while asleep, no
banner, remount + sync resumed at wake) both worked. One flaw: for the 1-5 s between a restart finishing and the next
5-second health check, the banner flashed "unplug and replug it now!". The power cycler now asks the monitor to check
again the moment a run finishes.

## 2026-12-12 - Restart SSD button; sleep mode switches the SSD off (v0.158.0)

Andrew: "if this system doesn't work automatically and the drive hangs mid-show, is there any way for me to toggle the
usb ssd power from the kj ui? ... we should probably unmount and power off the ssd gracefully when the KJ system enters
sleep mode too".
- **Restart SSD** on the red SSD banner and in System → Library SSD (`POST /system/ssd-restart`, two-click confirm):
  power-cycles and remounts the drive on demand, past the automatic attempt limits. The System panel shows
  "Restarting...", "Restarted at 21:04" or the reason the last restart failed. Hidden on a box without the hub.
- `ssd-power-cycle.sh` gains `--power-off` (unmount, clean NVMe shutdown, port off, left off) and `--power-on`.
- Sleep mode now switches the SSD off through the hub and back on at wake. It no longer sends `hdparm -Y` (ATA
  passthrough to this drive's USB bridge is a known hang trigger) or writes the stale `/sys/bus/usb/devices/2-1`
  autosuspend path (the drive's old direct port). Boxes without the hub only unmount: a
  software power-off (`udisksctl power-off`) would make the drive vanish as if unplugged, and nothing could bring
  it back at wake. Sleep waits for a running restart of the drive before switching it off, and Restart SSD is refused
  while sleep is entering or exiting.
- The drive monitor stays quiet in sleep mode (before, sleeping showed the red "SSD disconnected" banner).
- Sleep mode's script timeout 60 s → 300 s, to fit the helper's worst case.

## 2026-12-11 - Library SSD power-cycles itself when it hangs (v0.157.0)

After the 2026-12-04 mid-show hang (the third), the SSD now sits on a Rosonway RSH-A37S hub whose ports
`uhubctl` can power off. Set up on NomadPC 2026-12-11: SSD on hub port 1 (USB3 half `4-2`, USB2 half `3-7`) with a
proper USB-C to USB-A 3.x cable (5 Gbps, ~386 MB/s; an A-to-C adapter only gave USB2). Two manual tests
confirmed the drive really loses power and remounts cleanly; with `udisksctl power-off` first, the NVMe also logs no
unsafe shutdown.
- New root helper `kj-controller/ssd-power-cycle.sh` (sudoers `/etc/sudoers.d/kj-ssd-power-cycle`, settings
  `/etc/kjbox/ssd-power-cycle.conf`): pause catalogue sync, unmount (lazily if hung), clean NVMe shutdown when
  possible, port off 10 s, on, remount, resume sync. Every drive step has a deadline. The sync stays paused if the
  drive doesn't come back, so it can't fill the root disk.
- `ExternalMediaMonitor` runs it after 4 failed health checks in a row (~20 s), at most 2 attempts per outage, 2 min
  apart. A drive unmounted on purpose is never cycled. Banner: "restarting it automatically", then "replug it" only
  if that fails.

## 2026-12-08 - Variant versions labelled for singers; regular version first (v0.156.0)

PR 2 of the variant design (`docs/superpowers/specs/2026-12-08-variant-versions-design.md`), after the
Simlish-parody night. Andrew: variants (short versions, parodies, covers, live…) must stay choosable but be
"clearly labeled and hard to accidentally choose for singers who don't know any better".
- Every search version gets additive `variant` / `variant_tags` (from its own title's bracket/" - " qualifier;
  a local YouTube download also from its stored original YouTube title). Groups get `variant` and
  `base_title_key` (title without variant qualifiers). No change to normalisation, grouping keys, indexes,
  song identification or `priority_rank`. 4.4% of the 233k catalogue titles get a label; a plain "(Duet)"
  does not (it's the whole song for two singers).
- Plain searches: a variant song sits right after its regular song (`_variants_after_regular`); a query that
  names the variant ("last friday night short") keeps today's order. Inside a group, variant versions sort
  after regular ones, so a Simlish download filed under the plain song is never the default.
- Singer page: badge on variant rows/version cards ("✂️ Short version", "🎭 Parody", "🎤 Live", …); a variant
  right after its regular song folds into an "Also: ✂️ Short version · 🎭 Parody" line, one tap shows its row.
  33 locales.
- KJ: same badges in the Karaoke Nerds panel and on request-approval version cards.
- App v1 contract documents the new fields (additive; the app's own badge UI is a nomad-mobile follow-up).

## 2026-12-08 - KJ ⚠ when a YouTube version's own title says it's a parody/short/live… (v0.155.0)

Follow-up to 2026-11-19: Tim & Nate requested "Katy Perry – Last Friday Night", were auto-approved with a
KaraokeNerds community upload (BLODGE, `nfQpjCO9dbY`) that KN listed as the plain song, and sang a **Simlish
parody** on stage. The video's YouTube title said so ("… (VR Karaoke Simlish version from Sims 4)"); nothing
compared it with the request, and the tidy-up rename dropped it. Andrew reported the row to KN (now "Last
Friday Night (Simlish Version)").
- New `variant_titles.py`: spots variant markers (parody, short/edited, extended, live, acoustic, cover,
  remix, part-only, key change, unsure lyrics, old/superseded upload). Lexicon built from YouTube titles of
  all 65k KN community videos: 0.49% contradict KN, sampled flags ~all real. Contract:
  `tests/fixtures/variant_titles.jsonl`; re-tune with `scripts/variant_title_eval.py`.
- Every link of a YouTube download to a rotation entry (fresh download, reused file, manual link) compares
  the video's original YouTube title (`media_library.raw_original_name`) with the entry's song text and
  stores `rotation_entries.version_warning` (JSON). Relink/unlink clears it; undo and archive keep it.
- KJ: amber "⚠ Parody?" / "⚠ Shortened?" / … chip on the rotation row and Now Playing. Tap → what YouTube
  calls the video + **Pick another version** (opens that entry's re-link search). Warning only; nothing is
  blocked or swapped. Logged at INFO.
- Design: `docs/superpowers/specs/2026-12-08-variant-versions-design.md` (PR 2 will label variants for
  singers).

## 2026-12-08 - Singer limits sized from real nights; a 429 says how long; refused Change sends a new song (v0.154.1)

Follow-up to v0.153.1 (Alanna's "You've submitted a lot", 2026-12-03). Andrew: "reconsider whether the
per-phone limit of 12 actions per 5 minutes is a good idea, that seems like it could still be annoying for
some real users".
- **Measured** every recorded night (action logs 2026-09-24 → 12-07, 76 nights, 207 phones): the busiest real
  phone made 8 successful singer actions in 5 min (7 songs queued in a burst; 6 cancels at once), the busiest
  IP 21. The old 8/phone limit sat exactly on real behaviour (22 real 429s over those nights).
- Nothing limits how many songs a singer queues (the rotation is round-robin, so extra songs only lengthen
  their own list), so the limiter is only a runaway-client/script backstop: **per phone 12 → 60, per IP
  60 → 150** per 5 min (`sing_rate_limit_per_device` / `sing_rate_limit_per_ip`).
- Every singer-mutation 429 now carries `retry_after` (JSON) + `Retry-After`; the phone says
  "Lots going on right now — try again in N seconds." instead of "You've submitted a lot" (copy no longer
  blames the singer; all 33 locales).
- **Change song** refused because the original can't be changed (sung, gone, not this phone's, not a song)
  now sends the pick as a new song, with the Sent note "Your earlier song couldn't be swapped, so “…” was
  added as a new song."

## 2026-12-07 - KJ Library: remove a master-drive song, with a reason (v0.154.0)

**Deploy:** `.py` changes (incl. `catalog.py`), so auto-deploy restarts kj-controller (playback continues)
and then rebuilds the external catalog from the manifest. That rebuild now skips archived songs.
- Follow-up to the 12-03 quiet-outro track (DCK384-04), which needed a manual SSH session to remove.
- 4TB-drive (catalog) rows in Library search now have a 🗑 button. It opens "Remove from library" with
  the song, its path and a required "Why remove it?" box.
- Nothing is deleted. The file moves to `/media/nomad/Nomad4TBOne/Nomad Library Archive/<same relative
  path>` (same drive, so it's a rename; outside `HyperMule/`, so it's never indexed). A
  `<file>.removed.json` sidecar beside it holds the reason and original path.
- Every removal is appended to the ledger `~/kjdata/library-archive.jsonl` (one JSON object per line:
  `archived_at`, `original_path`, `archive_path`, `reason`, artist/title/disc id, size). Config keys
  `library_archive_dir` / `library_archive_log` override the defaults.
- The catalog row is removed with the normalized FTS delete (`ExternalCatalog.remove_path`), so no
  orphan search postings.
- **Fixed a latent bug:** `/catalog/build` rebuilds from the static manifest
  (`all-karaoke-files-2025.02.28.txt`), which still lists removed songs, so any `catalog.py` deploy
  would have brought the 12-03 track back as a dead row. Builds now skip every path in the ledger.
  The 12-03 removal predates the ledger, so a ledger line for it was added by hand (see below).

## 2026-12-04 - SSD hang: UAS disabled for the SanDisk + drive monitor reads past the cache (v0.153.2)

**Device change (applied by hand 2026-12-04 ~15:45, no show running):** `/etc/modprobe.d/sandisk-extreme-pro-no-uas.conf`
= `options usb-storage quirks=0781:55af:u` (initramfs updated). The 4TB SanDisk Extreme Pro now binds to
`usb-storage` instead of `uas` (`lsusb -t` shows `Driver=usb-storage`). Upstream Linux added the same quirk for this
exact device in July 2025 ("poor compatibility with UAS drivers"); NomadPC's 6.8 kernel predates it. Raw reads still
~810 MB/s. Goal: stop the bridge wedging (third hang: Aug 27, Sep 24, Dec 4 00:36 mid-show).

**Code (auto-deploy restarts kj-controller; playback continues):** `ExternalMediaMonitor._probe` now also reads 4 KiB of
`<mount>/.kjbox-health-probe` with `O_DIRECT`. On Dec 4 the old `os.listdir()` of the mount root kept succeeding from
the kernel cache for minutes while every real read failed with EIO, so the KJ got no "SSD disconnected" banner and
`/play` returned the generic 400 instead of the 503 "replug the SSD" toast. Probe file creation/O_DIRECT problems that
aren't EIO (read-only mount, no O_DIRECT support) fall back to the listdir-only check.
## 2026-12-07 - Singers no longer locked out by "You've submitted a lot" after refused changes (v0.153.1)

Live 2026-12-03 Alanna couldn't submit mid-show. A name+phone claim (`/identity/claim`) had handed her phone
her earlier **reorder** meta-request with an edit token, so the phone showed it as a song with Change. Six
Change taps were refused (`400 not a song request`), each spending a per-device rate-limit slot; with two
page-load claims and a cancel that hit the 8-per-5-min budget, so her real submit got 429.
- Claims, `_own_request_items` and `/my-requests` no longer hand out or list reorder meta-requests.
- Any singer mutation the server refuses (4xx other than 429) refunds its per-device slot (blueprint
  `after_request`); the per-IP slot is kept as the flood backstop.
- `/identity/claim` (runs on every page load / name save) has its own bucket (20 per device per 5 min)
  instead of spending the submit budget.
- Per-device budget 8 → 12 per 5 min (`sing_rate_limit_per_device`).

## 2026-12-04 - Singer: 📷 per-song panel shows this song AND the all-songs answer (v0.153.0)

**Deploy:** frontend change plus a `.py` docstring change, so auto-deploy restarts kj-controller (playback continues).
- Andrew: "🚫 No filming" was confusing even to him (it reads as a ban on filming in the venue). Also a
  singer who taps the pill beside a song changes only that song, and may never realise there's an
  all-songs answer in Social media settings further down.
- The pill now reads as a status of one thing: **📷 Social media: OK** / **🚫 Social media: no** /
  **📷 Social media?** (unanswered). It takes two grid columns so it never overlaps Change.
- Tapping it no longer flips the song. It opens a panel under the card: "OK to post photos or videos
  of this song on our social media?" with Yes / Please don't, the singer's answer for all their songs
  tonight with a **Change for all songs** / **Answer for all songs** link (opens, scrolls to and focuses
  the Social media settings box), and "This is only about what we post online. It doesn't stop anyone
  filming."
- The Social media settings box (when the singer has songs) says it is the answer for all songs tonight,
  that the host sees it, and that one song changes from its 📷.
- "Already sung tonight" now stays open across a full re-render (it only survived the 15 s poll before).

## 2026-12-03 - Singer: unanswered photo question no longer shows "📷 Don't post" (v0.152.6)

**Deploy:** frontend fix plus a `.py` docstring change, so auto-deploy restarts kj-controller (playback continues).
- Live: a singer saw a red "📷 Don't post" on their song cards and read it as the venue saying social
  media wasn't OK ("I don't know why it says that"). They had never answered the photo question; the
  real setting sits in "Social media settings" below the song cards, which they hadn't scrolled to.
- Cause: the per-song toggle treated "not answered" the same as "no".
- Now an unanswered singer's cards show a neutral, dashed "📷 OK to post?" that opens the Social media
  settings box, scrolls it into view, highlights it and focuses "Yes". It never saves a per-song choice.
  Answering redraws the cards' pills at once. The answered states read as status: "📷 OK to post" /
  "🚫 No filming" (was "📷 OK to post" / "📷 Don't post"). Labels stay about *posting*, not taking
  photos (an earlier "Photos OK" draft translated as "OK to take photos" in several locales).

## 2026-11-20 - /history/night-media also lists direct plays (v0.152.4)

`GET /history/night-media` gains a `plays` list: live plays of the night with no rotation entry (the KJ
played the song straight from the library), `{played_at (local), artist, title, media_id}`. The
night-clips tool (v0.6.0) offers them as songs a phone clip can belong to, so Andrew can say who sang.
Additive, read-only; best effort (an error returns `plays: []`).

## 2026-11-19 - Singer: picking a song from "Which song?" now shows the make-it card (v0.151.2)

**Deploy:** frontend fix plus a `.py` test change, so auto-deploy restarts kj-controller (playback continues).
- Live: a singer searched "miami" and picked Morgan Wallen from "Which song do you mean?". They got
  "The song you mean" with no "No karaoke version yet / Make it for me" card, and the only make-it
  offer was at the bottom of 32 other artists' "Miami" rows. Typing "miami morgan" showed the card.
- Cause: `songMissing()` holds back "no karaoke version yet" when the song index says karaoke exists
  (KaraokeNerds lists KV/SR versions, which this box can't play) and there are rows that might hold
  the song under another name. It counted the typed "miami" rows even after the picked song's own
  search ("Morgan Wallen Miami") came back empty. Now, once that search has run, only its rows count.

## 2026-11-14 - Full test suite no longer flaky on the build host (v0.151.1)

Test-only change (plus one tunable constant in `rotation.py`; device behaviour unchanged). Full
runs on `andrewmastech` used to fail 1-3 random tests that passed alone, and once 233.
- E2E `live_server` binds a free port instead of fixed 5099. Two sessions' runs at once on the
  shared host had one browser testing the other worktree's server.
- `tests/conftest.py` waits (max 3 s) after each test for threads it started and cancels pending
  timers, so a leftover worker can't land a call in the next test's module-wide mock
  (`routes.subprocess.run`, `routes.threading.Thread`, `subprocess.Popen`).
- AudioMonitor tests no longer leave 8 drain loops busy-spinning a CPU for the rest of the run.
- `test_app_sub_gets_only_up_next_and_now_singing` no longer assumes thread-pool send order.
- Conventions: `docs/TESTING.md` § "Keeping the full suite deterministic".

## 2026-11-13 - KJ: "How Auto Order works" explainer (v0.151.0)

**Deploy:** `.py` change, so auto-deploy restarts kj-controller (playback continues).

A read-only guide to how Auto Order decides the rotation, built from the real algorithm rather than a
drawing of it.

- Open it from **System → Rotation → How Auto Order works**, the **?** next to the Rotation header's Reorder button
  (also visible in Simple KJ mode), or "How does it decide?" under the Auto Order toggle in Requests settings.
- **How it works:** the hard rules, how each spot is filled, every scoring term from strongest to weakest (values
  read live from `AutoOrderConfig`), the look-ahead and wait-reset ideas, and the KJ's controls.
- **Examples:** 12 curated rotations (invented names) run through `compute_auto_order` every time the modal opens.
  Each shows before/after, and tapping an After row shows the exact score breakdown for every contender for that
  spot. Each story's claims are checked live and in `tests/unit/test_auto_order_explain.py`, so a retune that
  makes a story untrue fails the tests and flags the example in the modal.
- **Tonight's queue:** a dry run of Auto Order on the current rotation with the same breakdowns. Nothing is
  applied.
- **Print / PDF** prints the guide and examples on white.
- New: `kj-controller/auto_order_explain.py`, `static/auto_order_explain.js`,
  `GET /rotation/auto-order/explain`, and `compute_auto_order(..., trace=True)` (ordering unchanged; `_score`
  now sums `_score_terms`).
## 2026-11-13 - Singer search box starts empty after a request (v0.150.1)

After a singer searched and requested a song, going back to search ("Request another song", the Request tab,
Back) reopened the box on the last search text and its results. A successful send (and a "Change song")
now clears the search draft (query and make-it fields) and cancels any still-pending search from the old screen.

- `sing.js`: `resetSearchDraft()` after a successful `submitSelection()` / change-song.
- Test fix: `test_download_queues_item` / `test_download_failure_tracked` stopped waiting while the item was
  still `queued`, so they failed every time on the slower build host. `test_web_sub_still_gets_all_steps` (thread-pool order) and `test_header_and_cards_share_one_column` (detached node) were flaky there too.


## 2026-11-06 - KJ: add lyrics to a quick version gen made without any (v0.150.0)

Live show, 2026-11-06 01:24: Sombr "My Body Isn't Ready (Orchestral Version Live From Sound City)" played
with audio but nothing on screen. gen's quick version had found no lyrics (its LRCLIB lookup uses the exact
decorated title), so the draft only said "(lyrics unavailable)" (`lyrics_tier = none`). LRCLIB has synced
lyrics for the plain title.

- Rotation rows with a lyric-less quick version show **⚠ NO LYRICS**. Now Playing shows **⚠ No lyrics, add them**
  while that file plays.
- The modal auto-searches LRCLIB with the cleaned title, flags whether each synced result's length matches the
  video, and accepts pasted plain text or LRC.
- The box re-renders only the video track (fastgen crawl, audio copied) in place in a few seconds, then offers to
  play the song again.
- New: `kj-controller/quick_lyrics.py`, `GET /rotation/quick-lyrics/search`, `POST /rotation/quick-lyrics`.
## 2026-11-06 - Make-it keeps the title the singer chose, and title and audio always match (v0.149.3)

**Deploy:** frontend + test `.py` change, so auto-deploy restarts kj-controller (playback continues) and
`sing.js?v=` / `make.js?v=` bust the cache.

Seen live 2026-11-05: a singer typed "Cole Phillips – Roll of Dice", a 2025 song that isn't in any of our data. gen's
Gemini fallback "corrected" it to "Roll of the Dice". The singer tapped "keep what I typed", but the make wizard ran
gen's AI judge again and put the "the" back. gen job `f01c9997` got the wrong title on the right audio (Spotify
"Roll of Dice", score 1.0).

- **Keep what I typed is trusted** (`sing.js` `makeIsKeptTyped`): when the singer turned the correction down and the
  form still holds what they typed, the wizard starts `trusted`. Only the formatting tidy runs, not the AI judge.
- **A different-song correction never lands on the old song's audio** (`make.js` `applyFullVerdict`): with good
  audio results for the typed title (tier 1–2), a confident `content` verdict is only offered ("Did you mean…?").
  Before, it was applied without a new search. With weak results (tier 3) it is applied and the audio is searched
  again, as before.
- **Undo of a content correction searches again** for the song now shown (`toggleCorrection`). A formatting tidy is
  the same song, so it keeps its results.
- gen side (v0.294.0) and decide (v0.37.0): a live Spotify search confirms songs our catalogue doesn't have, and an AI
  correction nothing can confirm is never `confident`. See `SONG-IDENTIFICATION.md` D14.

## 2026-11-06 - Singer page: pipeline translations for the five strings added on 2026-11-05 (v0.149.2)

The strings added mid-show (`identity.switchShort`, `identity.switchConfirm`, `mySongs.phoneCode`,
`saveSongs.signOutEmail`, `make.socialStall`) had been hand-translated, because `translate.py` needed a gcloud
login. They were re-run through the Gemini pipeline (`scripts/gcp-admin python scripts/translate.py ... --target all`,
5 strings x 32 locales, after removing them from the locale files). Review fixes on top:

- `switchShort` stays "🔄 " + each locale's existing `switchSinger`, so the two labels always match. The pipeline had
  re-worded it, e.g. ja シンガー where the page uses 歌手.
- `signOutEmail`: de "Per E-Mail abmelden" and nl "Uitloggen met e-mail" meant "sign out *by* email" →
  "Von E-Mail abmelden" / "Uitloggen bij e-mail". hi switched to the formal करें used by the existing "Log out".

## 2026-11-06 - Google sign-in tap detected via Google's own click_listener (v0.149.1)

A test against production after v0.149.0 found the window-blur check misses some Google taps. The Google button now
also passes GIS `renderButton`'s documented `click_listener`, and the blur check stays as a backup. A tap seen by
both within 1.5 s counts once. Verified in Chromium against the live page: one `tap` event, popup opened, then
`stall` and the email hint.

## 2026-11-06 - Google/Apple sign-in: a fallback when it never comes back, and every step logged (v0.149.0)

Live 2026-11-05 a singer's Google and Apple taps on the make-it screen "did nothing" (likely a Safari private
tab), she had no way forward, and nothing reached the box to say why.

- **Fallback:** each Google/Apple tap starts a 6 s watch. If no sign-in has come back, "Nothing happening? Use your
  email below instead." appears under the buttons (make-it screen and "Save tonight's songs"). A successful sign-in
  or an error clears it. The watch state lives on the screen's holder, so it survives re-renders.
- **Logging:** new `POST /sing/make/social-event {provider, event, detail, purpose}` (always 204, INFO log
  `make social: <provider> <event> device=<8> purpose=... detail=...`, and in the action log). Events: tap, token,
  no_token, closed, error (Apple's error code), script_failed, stall (with page visibility). Google's button is a
  cross-origin iframe, so its tap is detected when the window blurs with that iframe focused.
- New string `make.socialStall`, hand-translated into 32 locales (re-run `translate.py --full` later).

## 2026-11-05 - KJ "Link phone" by code + an obvious "Switch singer" (v0.148.0)

Andrew, same show: "we'll also need to make sure there's some way in the KJ UI for me to link phone user sessions
/ profiles (whether they've ever submitted a song or not) ... and a way to let singers log out and switch
profiles more obviously in the UI (I couldn't figure out how to log her out earlier)".

- **Phone code:** My songs shows "Phone code: 1234". New `device_link_codes` table (one 4-digit code per device
  per night). `GET /sing/link-code` returns it, and once the host links the phone, `linked: {name, items}`.
  The page polls it every 5 s while My songs is open and adopts the name and edit tokens.
- **KJ "Link phone"** button on each singer (Singers panel, next to Merge): prompts for the code and posts
  `/rotation/singer/link-phone`, which writes a `kj`-origin device alias. Works for phones that never sent a
  song. Only a link made tonight counts.
- **🔄 Switch singer** link on search and My songs (it was only at the bottom of "edit my name"), with a confirm.
  Switching now also clears the phone's stored request ids, so the next person doesn't see the previous
  singer's songs.
- The save-songs "Log out" button is now "Sign out of email" (it signs out of the Nomad Karaoke email account, not
  the singer).
- New strings translated by hand into all 32 locales: `translate.py` needs Andrew's `gcloud auth login`, and he
  was mid-show. Worth a re-run with `--full` later.
## 2026-11-05 - Make-it: a visible "working" state while we find the audio (v0.147.1)

On the one-screen make-it page (v0.142.0), the audio search, which can take up to ~30 s, showed only a dim
grey line of italic text, so it looked stuck.

- The audio section now uses the same bouncing, colour-cycling notes as the song search ("Finding the best
  audio for your song…"). So do the "Double-checking the song details…" and sign-in "One moment…" states.
  Screen readers get it as `role="status"`.
- The pinned "Finding the audio…" button shows a spinner and `aria-busy` while it waits (and while sending).

## 2026-11-05 - Singer page: a new tab or phone re-joins the singer of the same name (v0.147.0)

Same show: after Safari private tabs reset her again, the singer re-entered her name but My songs was empty,
because the server only treats a phone as a singer once it has submitted a song under that name.

- New `POST /sing/identity/claim {device_id, name, phone?, strict?}`. A name that exactly matches (ignoring case and accents) a
  singer in tonight's rotation or requests aliases the device to that singer's spelling, so My songs lists
  their songs (reorder only: the trust a phone already gets by submitting one song under the name). If the
  phone number also matches one on that singer's request tonight, the requests' edit tokens come back too
  (Cancel/Change). Tip claims never count.
- The name screen calls it on Next; a singer with songs waiting lands on My songs instead of search.
- Every page load claims again in `strict` mode, which needs the phone to match, so a name saved last week
  never joins tonight's same-name singer.
- Manual fix during the show (before this shipped): `singer_aliases` row device `d753a945…` → "Alanna M"
  (origin self) written directly to `~/kjdata/rotation.db` on NomadPC, 22:56.

## 2026-11-05 - Singer page: a phone with no saved name always gets the name screen (v0.146.2)

Live at tonight's show, a singer's 20 sends bounced with `singer_name is required`, shown as "Couldn't send
— ask the host if requests are paused". She was in a Safari Private Browsing tab: since Safari 17 every
private tab has its own storage, so each new tab (the QR code, a texted link) started with no name and a
new device id. My songs → "Request another song" went straight to search without checking for a name.

- "Request another song" now uses the same check as the Request tab: name screen first if there's no name.
- `render()` sends a nameless phone from search/make to the name screen, whatever path got it there.
- `submitSelection()` never sends a nameless request; it opens the name screen instead.

## 2026-10-30 - Singer search: no make-it offer for "love story" (v0.146.1)

Live at tonight's show, two singers searched "love story" and were offered make-it, although the top row
was Taylor Swift's Love Story with 24 karaoke versions. Three causes (search log `search_log.db`):

- **Identifier:** for a self-titled song ("Love Story — Love Story", an obscure KaraokeNerds entry; also
  "BONES — Bones") the typed words counted as both artist and title, so it outscored Taylor Swift. It is now
  scored as a title match only and popularity decides. Typing the name twice ("bones bones") still means
  the self-titled song. `song_id_eval.py`: 125 cases unchanged (99 confident-correct, 0 wrong).
- **Picking a "Which song?" candidate dropped the index's `karaoke` flag**, so a pick whose name matched no
  row ("Love Story — Love Story") showed "No karaoke version yet · Make it" above the real versions.
- **Sticky "Not seeing your song? Generate it" bar** no longer shows when a row's title is what the singer
  typed (with or without the artist). Across all nights the bar had ~430 shows and 3 taps.
## 2026-10-29 - YouTube breaker, compact song cards, switch save-songs account (v0.146.0)

**Deploy:** `.py` change → auto-deploy restarts kj-controller (playback continues).

- **No reliability copy for singers.** The version list no longer says "Definitely available — works even
  offline" / "Very reliable — from our cloud library" / "Almost always works — YouTube downloads occasionally
  fail", and the open song row lost its amber YouTube line (Andrew: "no need to confuse or worry singers").
- **YouTube breaker** (`youtube_breaker.py`): when a singer's YouTube download still fails after its retries
  with a yt-dlp/network/bot-check error, YouTube-only versions disappear from singer search for the rest of
  the night, `kj_pick` binds to local/Divebar versions, and that singer's request swaps to the best local or
  Divebar version of the same song (they get the existing "we found another version" push). A probe re-tries
  a real download every 30 min and turns YouTube back on once it works; any successful YouTube download also
  does. A private/deleted video never trips it. The KJ's YouTube settings show the state, with "Retry now".
- **Cross-source fallback:** a request whose YouTube candidates are all gone now also falls back to a local or
  Divebar version instead of ending in ❌ (the v1 follow-up from the July fallback work).
- **My songs cards:** with 3+ buttons they sit in a row under the song instead of a 5-high column on the
  right, so each card is about 140px tall instead of 340px.
- **Save tonight's songs:** when the phone is already signed in, the line names the account ("Save tonight's
  songs to x@y.com") and offers **Log out** (also beside "Stop saving" once saving). Log out signs this phone
  out of that gen account and shows the normal sign-in: Continue with Apple / Google (the make screen's
  buttons, now shared via `make.js` `socialButtons`) or an email code; signing in saves straight away.
  Previously a phone signed in by an earlier make-it saved to that account with no way to change it, and the
  save sign-in had no Google/Apple. 2 new strings, hand-translated into all 32 locales (Gemini key
  unavailable; the next `translate.py` run may polish them); the 4 reliability strings were removed.

## 2026-10-29 - Singer search: open-row facts wrap between items (v0.145.1)

- Seen on prod after v0.145.0: "🎵 Original · CC Karaoke · CDG+MP3" wrapped inside "CC Karaoke". Each fact now
  stays on one line and the row wraps between them. CSS only; reaches phones once kj-controller next restarts
  (the `?v=` cache-bust is read at startup).

## 2026-10-29 - Singer flow: one tap to request, quieter My songs (v0.145.0)

Andrew tried the singer flow himself and found three screens repeating themselves:

- **Search rows:** an open row no longer draws a second "Best" version card that repeated Original,
  brand and ▶ Preview. The row's facts line adds the format (`🎵 Original · CC Karaoke · CDG+MP3`).
  Only a YouTube-only version adds a reliability line ("Almost always works — YouTube downloads
  occasionally fail"); "definitely available" is the default and goes unsaid. "Choose from N versions →"
  still opens the full list with the Best badge, pills and per-version Pick.
- **No "Is this the right song?" step:** Request sends straight away and lands on My songs. The
  Sent note carries the two things that screen was for: **Undo** (cancels the request) and
  **+ Add singer** (the 👥 Singers editor). The note stays 15 s (was 8 s). Change-song swaps and
  YouTube links send the same way. A failed send stays on search with the reason. The one-time
  photo/video question is asked on My songs (its section stays open until answered). The partner
  editor lives on the make screen and in 👥 Singers. An old `#confirm` link opens search.
- **My songs:** "Save tonight's songs to an account" moved from under the name to one quiet line at
  the bottom of the card, with the explanation behind ⓘ.
- Removed the duplicated ~210-line block in `sing.css` and 22 singer strings only the confirm screen
  used; 4 new strings were translated by hand into all 32 locales (Gemini key unavailable; the next
  `translate.py` run may polish them).

## 2026-10-29 - App: claim your songs from past Nomad nights (v0.144.0)

- Signed-in singers can now see and claim the songs they sang at past Nomad nights from the app's
  Me tab, so their karaoke log in decide covers nights before they had the app. Two new app API v1
  routes: **`GET /sing/api/v1/history/suggestions`** and **`POST /sing/api/v1/history/claim`**
  (contract in `kj-controller/docs/api/singer-v1.openapi.json`). They need only the gen bearer: no
  event code, no open night, no device link (R29), so they work any day.
- Matching is loose but never automatic: a past entry is suggested when any singer's first name
  (folded, 2+ letters) equals the first word of a name the account goes by ("Wren" matches
  "Wren B"). The singer sees the songs and ticks the ones that were theirs; unticked ones are
  remembered as "not mine". First account to claim a song holds it (one per singer on a duet).
- Claims go to decide through the existing history outbox as ordinary `kj_` records (new tables
  `history_claims`, `history_rejections` in `rotation.db`). The host can undo a wrong claim with
  `POST /history/claims/undo` on the KJ host (docs/TROUBLESHOOTING.md); un-marking a claimed song as
  Done tonight releases it automatically. Deleting a gen account also deletes its claims.
- Rate limits: 30 suggestion reads and 20 claims per device per 10 min. App responses carry no
  emails, devices, request ids, phones or notes.
- Test API (loopback only): `POST /history/seed`, `GET /history/state`; `/reset` now also empties
  past nights and claims (docs/TESTING.md).

## 2026-10-29 - NomadPC config: Android app-link fingerprints for release builds

- `config.json` `app_android_sha256_fingerprints` on NomadPC went from the debug key only to debug + EAS upload key
  + Google Play app signing key, so Play and release installs of the app verify `sing.nomadkaraoke.com` and
  `kjbox.cc` links (Phase 6 release readiness). Backup at `config.json.bak-20261029-assetlinks`; `kj-controller`
  restarted at 02:14 EDT (no show). Values and how to set them: MINIPC-SETUP.md § 3.4.2.

## 2026-10-29 - Singer search: compact rows, Original / Cover band, audio pills, other-artists group, sort (v0.143.0)

- A singer browsing "lana del rey" got 83 songs at ~290px each (about 3 per phone screen) and no
  way to show only songs with a community version. Each song is now a compact row: title; artist ·
  N versions; **🎵 Original** or **🎸 Cover band** · brand of the version Request would get; Request
  over ▶ Preview on the right. Tapping the row opens the familiar detail (pills, availability,
  "Choose from N versions"); one or two results still open straight away. Page height for that
  search: ~24,300px → ~8,700px (about 6½ songs per screen).
- **Community / Commercial are now "Original" / "Cover band"** everywhere singers see them (row,
  version pills, section heading, explainer, which still notes the community/commercial names).
- Lists of 6+ songs get single-choice pills **All / 🎵 Original / 🎸 Cover band** (with counts; a pill
  that would show nothing or everything is hidden) and **Sort: Best match / A–Z**. With a pill on,
  rows show, preview and request the best version of that kind. For an artist search (the artist's
  name is in the query), songs by other artists go into a collapsed **"▸ N songs by other artists"**
  group at the end; featured/joint credits stay in the artist's group.
- Why a sort: in the month's search log, 40% of searches returned 20+ songs, and 38 of 121 requests
  after them were outside the top 3, nearly all artist searches hunting a known song (Bruno Mars →
  Runaway Baby/Moonshine, Stevie Wonder → "As"/Sir Duke). Filter use is logged as `filter_toggle`.

## 2026-10-28 - KJ UI: "Manage Filler Music" modal (v0.140.0)

- New **Manage** button beside System -> Media & Output -> Filler Music opens a modal to add, rename,
  preview and delete filler tracks without SSH/scp (`filler_library.py`, routes under `/filler_music/*`).
- **From YouTube**: paste a link (title/length pre-fill), optional start time + length (default 5:00,
  blank = whole video, max 60 min), optional loudness evening (ffmpeg `loudnorm`). Section download
  first, falls back to full audio + local trim. Runs as a background job with progress; one at a time.
- **Upload a file**: any audio/video (<=100 MB, Cloudflare's request cap), converted to MP3 with the
  same clip/loudness options.
- **Smooth the loop** (on by default for new tracks) crossfades the last 3 s into the first 3 s so
  the filler never hard-stops when VLC repeats it (output is 3 s shorter; tracks under 12 s get plain
  fade in/out). Each existing track also has a **Smooth loop** button that saves a `<name> (loop)` copy.
- Display names are stored in `<filler_music_dir>/.filler-labels.json`; filenames never change under
  the player. The track playing now can't be deleted. Previews play in the browser, not the venue.
- Output is written to a hidden `.import-*` temp dir and renamed in atomically; stale ones are removed
  at startup. Imports that come out shorter than requested (YouTube cut-off) are rejected.

## 2026-10-27 - KJ UI: drag-resizable columns + wrapping rotation song titles (v0.139.0)

- The line between the two KJ columns is now a drag handle (`#column-resizer`): drag to widen the
  left/main column, double-click to reset to 2:1, arrow keys nudge it when focused. The split is
  saved per browser (`localStorage` `kj-col1-share`); the left column keeps at least 520px and the
  right at least 260px. Hidden on mobile (single-column layout).
- Rotation song titles wrap instead of being cut off with "…". When the left column is narrow, the
  action buttons wrap below the singer/song info, and the song drops to its own line inside it.

## 2026-10-27 - Singers can add/remove duet partners on a song already sent (v0.138.0)

- A singer asked at the desk to turn their queued song into a duet with a friend; partners could only be
  set at submit time. My songs cards now have **👥 Singers**: the confirm screen's partner editor
  (existing-singer picker / new singer) in a modal.
- **`POST /sing/requests/<id>/singers`** `{edit_token, device_id, additional_singers}` (full list, `[]` =
  solo). Owner-gated like cancel/change. Pending → stored on the request. Approved → also rewrites the
  queued rotation entry's `singer`/`singers_json` in place (keeps its slot, undoable "Edit entry", no KJ
  approval). Partner names fold onto tonight's known singers; self/duplicates dropped; the entry's own
  primary (KJ rename) wins. Done/Left → 409. Not yet in the app API v1.

## 2026-10-25 - App pushes use the Android "tonight" channel (v0.137.1)

- Expo messages to app subscriptions now carry `channelId: "tonight"`, the notification channel the
  mobile app creates, so Android applies its importance/sound settings. iOS ignores the field. Web push
  and the `data` payload are unchanged.

## 2026-10-25 - Deleted Nomad accounts are erased from the box (v0.137.0)

- **Account-deletion poller** (`account_deletions.py`): once at start, then every 600 s
  (`account_deletion_poll_interval`), asks gen `GET /api/kjbox/account-deletions` (all pending; partner
  secret) and, per entry, calls `SingStore.forget_gen_account(email_hash)` (matches
  `sha256(lower(gen_email))`) **before** `POST .../{id}/ack`. Only runs when `gen_kjbox_secret` is set.
- **Erased:** `singer_accounts`, `sing_gen_accounts`, those devices' push subscriptions, aliases and
  request phone numbers (cleared, the requests stay), `app_friend_requests`, `singer_photo_consent` and
  `song_media_consent` for the names those devices sang under, and pending/failed `history_outbox`
  rows. `photo_consent_events` is append-only: rows stay, with `request_id` and `instagram` nulled.
- gen unreachable is a WARNING and a retry next tick. No `since` cursor: an entry whose erase or ack
  failed is listed again and re-processed (the erase is idempotent).
- A device is erased only if the deleted account is its most recent link; a device since taken over
  by someone else keeps its data (only the deleted person's own link rows go).

## 2026-10-25 - App pushes only at up next and your turn; unregister endpoint (v0.136.0)

- **App (Expo) pushes** are now sent only for `up_next` ("You're up next") and `now_singing` ("It's your
  turn"). Approved, rejected, up in 2, alternate-version, unavailable, quick-ready and `sung` no longer
  buzz the app; the Tonight tab already shows them. Every app push carries `data.url = "/tonight"`.
  **Web push is unchanged** and still gets every step.
- **`DELETE /sing/api/v1/push-token {expo_push_token}`** removes the caller's own token row (idempotent;
  another account's token is never touched). Added to the OpenAPI contract as `unregisterPushToken`.
- **Test API:** `GET` / `DELETE /sing/api/test/push-outbox` read and clear the captured pushes (only when
  `KJBOX_TEST_API=1`).

## 2026-10-22 - Search finds both spellings of a title and offers them as one song (v0.135.1)

- Two songs at tonight's show went wrong because catalogues spell their titles two ways.
  - **Fall Out Boy "Thnks fr th Mmrs".** "thanks for the memories" found only the NM/SD discs. The SF,
    ASK, Zoom, Sound Choice and Sing King versions are all titled without vowels, so the KJ pick played a
    poor version.
  - **Lana Del Rey "Pawn Shop Blues".** "Pawn Shop Blues" and "Pawnshop Blues" were two separate songs.
    The singer picked the first, which held only a bare instrumental (no lyrics). The lyric video was in
    the other one.
- **Search:** after the normal search, the catalog FTS, the mirror FTS and the downloads scan run
  supplementary searches for other spellings of the title (`text_normalize.fts_supplement_queries`):
  - **vowel-dropped:** each word may appear without its vowels. Kept only when the row's own title is
    vowel-dropped, and only for queries with 2+ words that drop to 3+ letters.
  - **joined words:** any one adjacent pair may be a single word ("pawn shop" finds "Pawnshop", "la roux"
    finds "Laroux"). A joined last word is never prefix-matched.
- Supplement rows are kept only when the ordinary query could not have matched them
  (`supplement_row_ok`). They are appended after the normal results, so normal ranking is unchanged.
- Looser versions were replayed against 600 real singer queries on the NomadPC and rejected:
  - per-word vowel dropping: "The Marias" matched "Mrs.", "Mariah Carey" matched "Cry" and "Mac Dem"
    matched Run-D.M.C.
  - an unfiltered joined-word search re-added rows past the limit in 136 queries, and "Rock me" matched
    "Rockmelons".
- **Grouping:** `routes._merge_spelling_variants` folds groups by the same artist into one song when the titles
  are equal ignoring spaces, or when one title is vowel-dropped and both have the same consonants. The best
  version of the merged song is then picked across both spellings.

## 2026-10-22 - NomadPC config: history sync to decide + Android app-link fingerprint

- `kj-controller/config.json` on NomadPC gained `decide_api_url` (`https://decide.nomadkaraoke.com`),
  `decide_kjbox_secret` (value from Secret Manager `decide-kjbox-secret`, never committed), `box_id`
  (`nomadpc`) and `app_android_sha256_fingerprints` (the app's debug keystore SHA-256
  `FA:C6:…:03:3B:9C`; add the release key's in Phase 6). Backup: `config.json.bak-20261022-phase5`.
  `kj-controller` restarted (playback unaffected). The history outbox is now live; Google Digital Asset
  Links reports `linked=true` for sing.nomadkaraoke.com (kjbox.cc served by the Cloudflare Worker).

## 2026-10-22 - App API v1, history outbox, web "Save tonight's songs", local stack (v0.135.0)

- **`/sing/api/v1/*`** for the Nomad Karaoke app: gen-token auth (verified via gen, cached), server-side
  ownership across linked devices, idempotent submits/changes/tip claims, closed JSON error enum, ETag
  rotation, previews, make-it with the app user's gen account, `/me` with linked-device songs, rename guard.
  Strict contract in `kj-controller/docs/api/singer-v1.openapi.json`. Existing `/sing/*` is unchanged.
- **History outbox:** songs marked Done for linked singers go to decide's karaoke log
  (`PUT/DELETE /api/partner/kjbox/karaoke-log/{history_id}`); undo retracts. Inert until `decide_api_url` and
  `decide_kjbox_secret` are set (see MINIPC-SETUP 3.4.1).
- **Web:** "Save tonight's songs to your Nomad Karaoke account" (`/sing/account/link|unlink`; sign-in works
  with make-it off). `/sing/forget` now requires the event code.
- **Expo push** channel (`POST /push-token`, new `sung` step); `/.well-known/assetlinks.json` and
  `apple-app-site-association` (Android fingerprints from `app_android_sha256_fingerprints`).
- **Local stack** (`kj-controller/scripts/local-stack.sh`, port 8040), loopback-only test API and a night-replay
  test; see TESTING.md.

## 2026-10-16 - Night clips tagged the previous singer: match on play start, not Done time (v0.134.1)

- The night-clips tool matched each phone clip to the latest `sung_at` before it. Since the Night Log
  (v0.129.0), `sung_at` is the entry's `done_at`, i.e. when the song *ended*, so every 10-15 clip
  was tagged with the singer who had just finished. Example: the 22:14:47 clip was Lulu K's "Ana Ng"
  (played 22:13:31) but was tagged Ashlee A & Jude ("Wonderwall", Done 22:13:13).
- Night Log entries and `/history/night-media` songs now carry `started_at` (the `play_events` play
  start, local time). night-clips 0.1.1 matches on it and still falls back to `sung_at` for older
  nights. It ignores songs ticked Done without being played: three Juan G songs on 10-15 would
  otherwise have taken a 02:05 clip from "Medicina De Amor". A new `after_song_end` flag marks
  clips filmed more than 30s after the matched song was Done (e.g. an entry deleted after it played).

## 2026-10-16 - Rotation "✓ Done" toggle: show, re-play and restore completed entries (v0.134.0)

- New **✓ Done** button in the Rotation header (next to 📁 Paths), remembered per device. When on,
  tonight's Done/Left entries appear dimmed above the live queue, in rotation order, each with the
  time it finished.
- Each done row has **preview / play** buttons (play re-plays the song and leaves it marked Done) and
  **Restore**, which sets it back to Waiting. Done entries keep their position, so a restored entry
  goes back to its original spot, which is the top of the queue after an accidental "Done".
- `GET /rotation?include_done=1` returns `done_entries`. Without the flag the response is unchanged,
  so other clients and the 2s/10s polls are unaffected.

## 2026-10-16 - Catalog build waits for the startup reindex; singer song name follows the best version (v0.133.1)

- **Deploy race (seen deploying v0.133.0):** `auto-deploy.sh` POSTs `/catalog/build` 15s after a
  restart whenever `catalog.py` changes, which collided with the new background reindex. The build
  failed with `sqlite3.OperationalError: database is locked` and rolled back, leaving the previous
  catalog intact. The reindex finished: 398,446 rows in 42s. `ExternalCatalog` now serializes its
  two whole-index writers with an in-process lock, so the second one waits instead of failing. The
  startup reindex re-checks staleness once it holds the lock and skips if a full build already
  refreshed the index.
- **Singer song card title:** a song group took its display name from whichever local file the
  catalog returned first, so it showed "Over, Thinking" (the CD+G zip). It now uses the best-ranked
  local version ("(Over)Thinking", the MP4).
- **v0.133.0 verified on NomadPC:** catalog stamp `3.1`; "Nia Archives Overthinking" returns all 3
  NOMAD-0147 files with the MP4s first (rank 40 vs 41 for the zip); "acdc thunderstruck" now returns
  the AC-DC files (10 local rows, up from 2). A manual `nomad-catalog-sync` run rebuilt the mirror to
  `3.1` in 51s and the app reloaded it. KN and Divebar now find "(Over)Thinking", and `song_id.db`
  was left alone ("run unchanged").

## 2026-10-16 - "overthinking" finds "(Over)Thinking"; MP4 beats CD+G within a brand (v0.133.0)

- **Joined-word search:** typing a run-together word ("Nia Archives Overthinking", "acdc", "blink182")
  found nothing when the file splits it ("(Over)Thinking", "Over, Thinking", "AC-DC"). The search
  indexes now also hold each adjacent word pair joined (`text_normalize.index_text`): external catalog
  FTS, the KN/Divebar catalog mirror, the downloaded-media scan in `unified_search` (rotation, singer
  and library search) and the KJ's local-media filter (JS twin, parity-tested).
- **Index rebuilds happen by themselves:** the indexes stamp the new `SEARCH_INDEX_VERSION` ("3.1").
  On first start after deploy, kj-controller rebuilds the stale catalog FTS index on a background
  thread; searches keep using the old index until the rebuild commits. The catalog mirror is unusable
  (searches fall back to the Divebar Cloud Function) until the next `nomad-catalog-sync` run (daily
  12:15 UTC, and 10 min after boot) rebuilds it. `song_id.db` is unaffected.
- **MP4 over CD+G:** same brand and same source tied on `priority_rank`, so whichever file the search
  returned first was marked Best (NOMAD-0147's CD+G zip, 2026-10-16). Rank now adds a format
  tiebreaker (`source*3 + format`, CD+G = +1): a video beats a CD+G of the same brand and source,
  while a local CD+G still beats a not-yet-downloaded MP4.

## 2026-10-16 - Rotation durations for every song + auto-approve that never needs a blind click (v0.132.0)

- **Durations:** only YouTube downloads showed a song length in the rotation (yt-dlp provides one; library
  CDG zips/MP4s, Nomad masters and community files had `duration = NULL`, so wait estimates assumed 4 min
  each). Linked entries missing a duration are now probed in the background (~0.25s/file on NomadPC, nice
  10, rev bumps coalesced) — no added latency on any rotation action.
- **Song changes auto-approve:** a singer changing an already-approved song created a request that always
  waited for the KJ, even with auto-approve on — every request pending >3s on 2026-10-15 was one of these.
  Changes now auto-approve and take over the original's slot.
- **Requests panel explains itself:** a request being auto-added (e.g. Divebar resolving, up to ~10s)
  shows "Adding automatically…" with no buttons (manual approve/reject is refused, closing a double-add
  race); a failed auto-add shows "⚠ Needs you: <reason>"; the badge counts only rows needing the KJ; the
  empty state says what can still land there with auto-approve on. New `sing_requests.auto_status` /
  `auto_error` columns (additive migration).

## 2026-10-14 - night-clips: automatic Instagram login when the saved session expires

- When `~/.night-clips/ig-profile` is no longer logged in, the publisher logs in with
  `NOMAD_INSTAGRAM_USERNAME` / `_PASSWORD` / `_2FA_SECRET` from the workspace `.envrc`. It generates
  the 6-digit code itself (stdlib RFC 6238, `nightclips/totp.py`) and handles Meta's newer
  "Go to your authentication app" page (`accounts/login/two_step_verification`, with "Trust this
  device" left ticked). Anything unexpected falls back to the manual login wait. Tested live with a
  throwaway profile.
- `tools/night-clips/.gitignore` now ignores `.venv/`.

## 2026-10-14 - night-clips: Instagram carousel drafts from the night's phone clips (Mac tool)

- New Mac-only tool `tools/night-clips/` (`uv run night-clips [YYYY-MM-DD]`). It finds the
  night's clips in Dropbox Camera Uploads, matches each one to the singer and song on the kjbox
  when recording started, applies per-singer media consent, pre-selects up to 20 clips (at least
  one per consenting singer) and serves a localhost review page with a caption editor. Publishing
  drives instagram.com through Playwright and stops before Share. See `tools/night-clips/README.md`.
- It reads `GET /history/night-media` (kj-controller v0.131.0) over `ssh nomadpctunnel`. On an older box it
  falls back to `/history/night` with every singer's consent treated as **unknown**, so nothing is
  pre-selected. The tool makes no kj-controller changes and needs no version bump.

## 2026-10-14 - Singer search: "No karaoke version yet" make-it card up top + sticky bar (v0.130.0)

- **Problem:** when a singer's song was identified but had no karaoke version, the "Generate it on
  demand" link sat below every fuzzy-match result, often several screens down. Most singers never
  found it.
- **Identified song, no karaoke version:** the song card now says "🎵 Title — Artist · No karaoke
  version yet" with a **Generate it on demand →** button that goes straight into the make wizard
  with the identified artist and title. The other rows move under "Other songs with similar names",
  showing 3 with a "Show N more" button. Exact-typed songs (`kind: "same"`) used to drop the
  identification; they now keep it so this case is caught too.
- **Not sure which song they mean:** a slim sticky bar ("Not seeing your song? Generate it") stays
  above the tab bar. It never shows for a confident identification.
- If make-requests are off, or in Simple Mode or change-song mode, the card tells the singer to ask
  the host, and no bar is shown.
- New search-log choices `make_offer_shown` / `make_offer_tap` (`where`: `top_card`, `sticky_bar`,
  `bottom_link`). `scripts/search_log_report.py` prints a breakdown. Design: `docs/SONG-IDENTIFICATION.md` D13.

## 2026-10-14 - Per-song photo/video consent + Instagram handle (v0.131.0)

- **Why:** a singer flipped their photo consent from yes to no mid-night because ONE song didn't go
  well. They meant "not that song", but the only control was night-wide.
- **Singer (`/sing`, My songs):** each of the singer's own songs (queued or sung, not friends' songs)
  has a 📷 **OK to post / Don't post** toggle. It follows their night choice until tapped, and tapping
  it back to match the night choice clears the override. Changing the night choice from yes to no
  after singing asks **"Just one song" or "Nothing from tonight"**. Picking "just one song" opens the
  sung list and keeps the night choice as yes.
- **Instagram handle:** optional field under a "yes" ("so we can tag you"). It's stored in
  `localStorage: sing_instagram`, sent with `/sing/submit` and `/sing/photo-consent`, and kept in
  `singer_photo_consent.instagram`.
- **KJ:** the 📷 marker now opens a menu: OK all night, No photos all night, OK for this song only,
  Don't post THIS song, Clear song override. A song override shows a purple ♪ badge, and the marker
  shows the effective consent for that performance. A singer's own song "no" also shows here.
  Merging "no" with anything gives "no".
- **Storage (auto-migrated):** `sing_requests.media_consent` holds the singer's own override.
  `song_media_consent` holds KJ overrides keyed by `(entry_id, entry_created_at)`, because entry
  ids get reused across nights. `photo_consent_events` is an append-only per-night log of every
  consent and handle change, so past nights resolve correctly after the per-name row is overwritten.
- **API:** `POST /sing/song-consent`, `POST /rotation/entry/media-consent`, and
  `GET /history/night-media?night=YYYY-MM-DD`. The last returns each sung song with each performer's
  resolved consent, the reason and handle, and whether the song is `postable`. It's for the
  `tools/night-clips` Instagram tool. Resolution logic lives in `media_consent.py`.

## 2026-10-09 - Night Log: review any past karaoke night (v0.129.0)

- New **Night Log** in the KJ UI: an **Open** button below Song Stats (advanced mode) opens a wide modal.
  Pick a night to see every song in the order it was sung: time sung / added / wait, singer, whether the KJ or the singer's phone
  added it (and how: library search, YouTube, KaraokeNerds, Divebar, make-it), and the media source
  (library, Nomad master, Divebar, YouTube, upload) with a "fetched tonight" flag. Summary cards, a
  "show unsung" toggle, and CSV download. Nights with fewer than **10** songs sung are hidden by
  default (the min-songs box is editable; 0 shows every date).
- `rotation_archive` gains `entry_id`, `done_at`, download/gen, `singers_json`, `paid` and other columns
  (auto-migrated on startup), filled by **New Rotation** from now on. Older nights are reconstructed
  from `play_events` and `sing_requests` (on the 2026-10-08 night: 71 of 81 songs timed, 59 linked to
  singer requests).
- API: `GET /history/nights?min_songs=`, `GET /history/night?night=YYYY-MM-DD` (`night_log.py`).

## 2026-10-09 - KJ rotation: "hasn't answered" photo-consent marker no longer looks like "no" (v0.128.2)

- The 📷 marker for a singer who never answered the photo/video question was the same struck-through
  red camera as an explicit "no", with only a faint dashed outline, so the KJ couldn't tell them apart.
  It now shows an un-struck camera with a dashed amber outline and an amber "?" badge. Behaviour is
  unchanged: unanswered still means assume no photos, and clicking still sets OK.
  (`static/style.css` `.photo-consent-unknown`, settings legend in `templates/index.html`.)

## 2026-10-08 - Reused Nomad brand codes no longer keep the old song's name (v0.128.1)

- **Bug (live night, 2026-10-08):** the KJ searched *Amy Macdonald - Poison Prince* and linked the
  NOMAD-1754 result, but the rotation entry came out as **"Eli - The Comeback"**. gen had recycled
  NOMAD-1754: the Eli job (8a10a22d) was edited (which recycles its code) and then deleted on
  2026-10-08 05:06–05:08 UTC, and Poison Prince was given 1754 at 01:24 UTC that night. Master
  sync removed the Eli file and copied the new one. But the rescan matched the new file to the
  existing `nomad-1754` `media_library` row and `upsert_scanned` only refreshed `file_path`, so
  search (and the add-and-link song text) still said Eli. The same stale state was found on
  NOMAD-1537, NOMAD-1583 (both recycled codes) and NOMAD-1681 (an artist correction that never applied).
- **Fix (`media.py` `_reconcile_master_row`, `media_library.py` `replace_identity`):** for masters,
  if the file now under a brand code parses to a different artist/title than the row's
  `raw_original_name`, the row takes the new identity. Manual edits survive while the filename is
  unchanged. If it is a different song (`naming.song_match` is None: the title differs, and it isn't
  the same artist with a near-identical title), the play/preview/version-note rows for that `media_id`
  are re-keyed to `nomad-####~retired-<timestamp>-<rand>`, so the new track doesn't inherit the old
  one's "usual"/play counts. If old and new files briefly coexist mid-sync, the newest mtime wins
  (filename breaks ties), so the row can't flip-flop.
- **Pre-deploy check:** replaying the logic against a copy of NomadPC's `media_library.db` and its
  NOMAD-720p listing changes exactly those 4 rows. 1681 keeps its stats; 1754 retires 1 preview row
  (the night's preview of the new file, logged under the Eli name).
- **Same root cause, worse symptom: wrong original-vocals guide.** `_resolve_vocals_guide` took the
  alphabetically first `NOMAD-#### - *` file in `NOMAD-vocals-padded/`, and the vocals sync is
  additive-only (GCS holds 247 guides, the device 1,710, so deletes can't be turned on). A recycled
  code keeps the old song's guide, so **NOMAD-1537 Luvcat – Spider played Alma Nocturna's vocals**
  and **NOMAD-1295 Fox Stevenson – Victory Over Truth played Queen Anne – Let's Dance's**.
  `_pick_guide_for_master` now prefers the guide with the same artist+title, then a corrected one
  (same `song_match` rule), and never returns another song's guide. Checked across all 1,760
  device masters: 1537 and 1681 switch to their own guides, 1295 correctly gets none, and nothing
  else changes.

## 2026-10-08 - Singer "song for a friend" + rename guard (v0.128.0)

- **Bug (live, 2026-10-08):** Nats added her song, tapped "Request another song", then tapped
  "(not you?)" on the search screen to add her friend Alex's song. That link opened *Edit your name*,
  so typing "Alex" renamed **her** song + phone alias to Alex (`/sing/rename` at 01:36:59 UTC).
- **Fix:** requesting for someone else is now its own path. "🎤 song for a friend" sits on the
  search screen (beside "✏️ edit my name", which replaces "not you?"), as a My songs button, and
  on the edit-name form. It asks for the friend's name (+ optional phone), shows a "Picking a song for
  Alex" banner, and submits with `for_friend: true`. The server then keeps the typed name (no device
  alias override) and ignores the owner's photo consent. The phone remembers which requests were for a
  friend (`sing_my_request_ids.friends`), labels them "For Alex", and leaves them out of the
  owner's rename / phone-number / photo-consent updates.
- **Rename guard:** a self-rename to a different first name while the phone has its own songs queued
  asks "Rename yourself to Alex?", with "Alex is a friend: request a song for them" (pre-filled) as
  the primary choice. Spelling fixes ("Nat" → "Nats B.") rename without asking.

## 2026-10-03 - Make-it best pick also matches the artist (v0.127.1)

- **Bug (found checking v0.127.0 against a real search):** for *Braxton Keith - The Chair*, George
  Strait's 1985 "The Chair" (Spotify popularity 68) beat Braxton Keith's (65) on the popularity
  tiebreak. That gave a confident "Recommended" pick of the wrong artist.
- **Fix:** `getBestResult` / `getSearchConfidence` take the requested artist. Among title matches,
  those by the requested artist win (`isArtistMatch`: tolerant of "The", featured artists and small
  typos). A Spotify pick by another artist isn't a confident match (tier 3). Wired into the singer
  wizard and the KJ Gen modal. In step with karaoke-gen.

## 2026-10-03 - Make-it: Spotify title match is the recommended pick, YouTube is the last resort (v0.127.0)

- **Bug (real night, 2026-10-01):** Bryan's make-it for *Braxton Keith - The Chair* got 10 Spotify
  results and no torrents. `getSearchConfidence` counted Spotify as "not lossless", so it returned
  tier 3: **"Limited sources found"**, the YouTube link box first, and a wrong-track best pick
  ("I Own This Bar"). He pasted a YouTube link, which then hit gen's YouTube bot-check.
- **Fix (`audio_rank.js`, ported in step with karaoke-gen `audio-search-utils.ts`):**
  `getBestResult(results, searchTitle)` only considers torrent/Spotify results whose track name
  (`target_file`; for Spotify that's the track title) matches the requested title, when any do.
  YouTube is never promoted this way. Ties go to seeders, then popularity. A title-matched Spotify
  best pick is tier 2 ("Recommended audio"), with an "Official release on Spotify" reason and no
  "no lossless sources" warning.
- **Singer make-it:** with a tier 1/2 pick, the YouTube box is collapsed behind *"Can't find your
  song? Use a YouTube link instead"*. Tier 3 (nothing usable) still shows it first. The KJ Gen
  modal gets the new ranking too.

## 2026-10-02 - Make-it "YouTube is blocking us" message + catalog search thread-safety (v0.126.2)

- **Bug (real night, 2026-10-01):** a singer's make-it from a YouTube link failed 5 times. gen
  rejected it (YouTube bot-check on gen's downloader), kjbox replied `gen_rejected`, and the phone
  had no message for that code, so it showed **"Couldn't send — ask the host if requests are
  paused"**. Requests weren't paused.
- **Fix:** gen 400/403/422 rejections whose detail mentions YouTube + bot now return
  `youtube_blocked` ("YouTube is blocking us right now…"). Other rejections return `gen_rejected`
  ("We couldn't make that one…"). Both are mapped in `sing.js` and `make.js`, translated to all
  33 locales.
- **Bug:** `/sing/search` (and `/catalog/stats`) occasionally 500'd with `TypeError: 'NoneType'
  object is not subscriptable` in `ExternalCatalog.is_available()`. `ExternalCatalog` and
  `CatalogMirror` shared one `check_same_thread=False` SQLite connection across Flask's request
  threads, and concurrent use made `fetchone()` return `None`.
- **Fix:** new `sqlite_conn.ThreadLocalConnection` gives each thread its own connection.
  `close()` / `reload()` close all of them and threads reopen lazily.

## 2026-10-02 - Singer self-rename no longer rewrites songs already sung (v0.126.1)

- **Bug (real night, 2026-10-01):** Bryan and Roy shared one phone. Bryan entered himself with Roy
  as duet partner, they sang it, and later Roy renamed the phone to "Roy O" via `/sing/rename`. The
  rename rewrote the already-Done duet to **"Roy O & Roy O"**, so Bryan's song vanished from the
  night and his sang-count dropped.
- **Fix:** `rename_singer_in_entries` (used only by the singer self-rename) now skips **Done**
  entries, which are history, and skips any entry whose singers already include the new name
  (no "X & X" duplicates). Queued songs still follow the rename. KJ-side rename/merge is unchanged.
- Tonight's data was repaired by hand via `/rotation/edit` (#1337 back to "Bryan L & Roy O",
  #1348 "Bryan" → "Bryan L").

## 2026-10-01 - Gen button: make a rotation entry's video with karaoke-gen (v0.126.0)

- **"Gen" button beside Add** opens a modal with the same guided flow singers get from make-it:
  gen's match-judge tidies the artist/title ("Corrected to … / Undo", "Did you mean …"), gen's
  lossless-first audio search lists sources (best pick first, the rest grouped like gen's Choose
  Audio step, with filename / availability / wrong-track hints), plus a YouTube-link fallback.
  Picking one starts the gen job and adds the entry as **Being Made (!)**. The GenPoller links the
  finished NOMAD master, and ⚡ QUICK READY works as it does for singer make-its.
- **Existing entries:** click a row's 🔗 link button, then **Gen** (or the dropdown's MAKE row).
  The job is tied to that entry and its song text is set to the picked title/artist. If the entry
  already has a gen job in progress, the KJ confirms before a new one replaces it (for stuck jobs).
- The search dropdown's **MAKE** row now opens this modal instead of starting a blind
  auto-download job, and it also appears when the search finds nothing.
- **Gen account:** calls use gen's admin token (`GenClient.kj_*`), so jobs belong to gen's admin
  account and need no credits or email code. `X-Client-Id: kjbox` keeps them kjbox jobs (quick
  version). The gen job is created *before* the rotation entry, so a gen failure leaves the
  rotation untouched and the modal stays open to retry.
- New routes `/rotation/gen/{resolve,check,search,validate-url,create}` (`kj-controller/kj_make.py`).
  gen's result ranking moved from `static-sing/make.js` to the shared `static-sing/audio_rank.js`,
  used by both the singer wizard and the KJ modal.

## 2026-10-01 - KJ UI usable on a phone: stacked rotation rows + hideable sliders (v0.125.0)

- **Rotation rows stack on phones (≤768px).** Before, the ~8 action buttons were wider than a
  phone, so the singer name, song and badges were squeezed to nothing. Each row now has three
  lines: singer(s) with pills and badges, then the song (wraps instead of being cut off), then the
  action buttons spread across the full width as bigger touch targets. Edit mode gets
  full-width 16px inputs, so iOS doesn't zoom in. Rows in the **Singers** panel stack the same
  way. Desktop is unchanged.
- **Root cause:** the old phone overrides were in the early Responsive block, so the later
  base `.rotation-*` rules overrode them. See DEVELOPMENT.md § "Mobile overrides must come AFTER
  the base rules".
- **"Hide sliders" toggle** in the Playback Controls header hides Karaoke/Filler/Original-vocals
  volume and Seek. It's saved per device (`localStorage` `kj-sliders-hidden`), so a phone can
  keep them collapsed while the NomadPC still shows them.

## 2026-09-26 - Feature: kjbox.cc short links for the singer QR codes (v0.121.0)

The QR codes and on-screen text now use much shorter links, so they scan from further away and
are easy to type.

- **Public (internet): `kjbox.cc/<code>`**, e.g. `kjbox.cc/2121`. The box no longer serves this
  name. A Cloudflare edge redirect (302) sends it to `https://sing.nomadkaraoke.com/?t=2121`, so
  singers stay on the same origin and keep their saved name/device id, push subscriptions and
  installed PWA. `kjbox.cc/` with no code goes to the code-entry page.
- **Local (venue wifi, offline): `l.kjbox.cc`**, with no code. This name resolves to the box's
  LAN IP, so loading it proves the phone is on the "Nomad KJ Box" wifi. The singer UI is served
  at the root with the current token implied. Anything tunnel-borne (`CF-Connecting-IP`/`CF-Ray`)
  or from a non-private client IP still needs the code. The host guard makes it sing-only, the
  same as `sing.nomadkaraoke.com`. It is plain HTTP on purpose: phones reject the mkcert cert, so
  the old `http://<lan-ip>/sing/` Local URL hit a cert warning after Caddy's `:80` → https
  redirect.
- **Denser QR:** the QR payload is uppercased (`HTTP://KJBOX.CC/2121`) so it fits QR
  alphanumeric mode. That gives a **21×21** code, down from 29×29 for the old URL, so modules
  are about 38% bigger at the same size. We only uppercase when nothing after the host has
  letters (`sing.qr_data`, mirrored in `desktop/overlay_painters.py`). The `http://` scheme is
  deliberate: `https://` would push it to 25×25, and the edge hop lands on https anyway.
- **`{url}` placeholder** in overlay text (ticker text/prefix/empty text, static text, QR label):
  the engine substitutes the display form (`kjbox.cc/2121`). kj-controller publishes it as the
  top-level `event_url` in overlays.json. The Scan-to-Sing preset's label is now `{url}`.
- **Fixed:** editing a QR overlay silently dropped `follow_event_url`, because the editor
  rebuilds `config` from the form and had no field for it. This is why the live QR was frozen on
  a hardcoded URL. There is now a "Point at the singer link" checkbox, which makes the URL field
  read-only when ticked. Follow-QRs are filled immediately on create/update/import/preset, and
  on every boot, so a URL-scheme change reaches the screen without a token change.
- **Config:** `sing_short_url_base` (default `http://kjbox.cc`) and `sing_local_short_host`
  (default `l.kjbox.cc`). Set either to `""` to go back to the old URLs.
- **Infra (Cloudflare, zone `kjbox.cc`, Free plan, recorded per standing rule):**
  - DNS: `kjbox.cc` A `192.0.2.1` **proxied** placeholder; `www` CNAME `kjbox.cc` proxied;
    `l` A `192.168.8.170` **DNS-only**, TTL 300. The `l` record is a fallback for when the phone
    has internet but bypasses the router's DNS; offline shows rely on the router.
  - Redirect rules (phase `http_request_dynamic_redirect`, ruleset
    `5ca1902e26c049cab9c7f519b022cf66`):
    - `kjbox_cc_root`: path `/` → `https://sing.nomadkaraoke.com/` (302, keeps the query string).
    - `kjbox_cc_token`: any other path →
      `wildcard_replace(http.request.uri.path, r"/*", r"https://sing.nomadkaraoke.com/?t=${1}")`
      (302).
  - The tunnel has no `l.kjbox.cc` ingress, and none should be added.
- **Router ("Nomad KJ Box" wifi, GL.iNet 4.8.1 / OpenWrt 23.05, `192.168.8.1`, 2026-09-26):**
  - A static DHCP lease already existed: `84:47:09:5A:1D:13` → `192.168.8.170` ("NomadPC
    Ethernet"). dnsmasq `rebind_protection` is `0`.
  - Added `uci add_list dhcp.@dnsmasq[0].address='/l.kjbox.cc/192.168.8.170'` and reloaded
    dnsmasq. The router answers locally with no internet, and returns NODATA for AAAA so
    offline phones don't wait on a dead upstream. This is not visible in the GL.iNet UI; use
    LuCI or `uci show dhcp`. **If the box's LAN IP changes, update this, the lease and the
    Cloudflare `l` record.**
  - Access: `ssh -J nomadpctunnel root@192.168.8.1`. The Mac's `~/.ssh/id_ed25519` key is in
    `/etc/dropbear/authorized_keys` (comment `claude-kjbox`). The root password is the router
    admin password, which is not stored in the repo.
- **Caddy:** new `http://l.kjbox.cc` site in `kj-controller/deploy/Caddyfile`, which reverse
  proxies to Flask without the https redirect. The Caddyfile is symlinked from the repo, but
  Caddyfile changes need **`sudo systemctl restart caddy`**. `reload` fails because the global
  `admin off` disables Caddy's reload API. A restart only blips web connections and never
  touches playback. Done on NomadPC 2026-09-26 19:36, and the live QR overlay was switched to
  `follow_event_url` (now `http://kjbox.cc/2121`).

## 2026-09-25 - Feature: Singer "make it" — karaoke-gen job submission inside the singer UI (v0.117.0)

Singers who can't find a song get **"We'll make it for you"** (in the empty search, and under
results as "Not the version you wanted?"). The old "make it yourself on gen.nomadkaraoke.com"
card is gone. See [archive/2026-09-24-singer-make-it-auto-flow-plan.md](archive/2026-09-24-singer-make-it-auto-flow-plan.md).

- **Real gen customer:** the singer verifies their email with a 6-digit code. Their job is
  created on their own karaoke-gen account, so gen's normal delivery emails go to them.
- **Gen's submission flow, reused:** match-judge fixes lazily typed artist/title ("Corrected to
  X — undo" / "Did you mean…?"). The lossless-first audio search shows the best pick first,
  with Spotify/YouTube options one tap away and a YouTube-link fallback. There is no audio
  edit, private delivery or customisation step.
- **Free at the show:** kjbox quietly tops up 1 gen credit per make-it. New singers keep gen's
  welcome credit.
- **Straight into the rotation** as `Being Made (!)`, with no approval step. When gen finishes,
  the GenPoller links **only** the synced NOMAD-#### master and flips the entry to `Waiting`.
  The KJ row shows SYNCING / NEEDS INPUT badges.
- **Lyrics review:** the singer can review from gen's email (one-click sign-in), or the KJ from
  the NEEDS REVIEW badge. Whoever is first wins.
- **Needs** gen v0.239.0+ (`/api/kjbox/*`) and `gen_kjbox_secret` in config.json. Without them
  the make-it option is simply not offered.
- **Device change (NomadPC, 2026-09-25 23:45):** `gen_kjbox_secret` added to
  `/opt/nomad/kjbox/kj-controller/config.json`. Its value is Secret Manager `kjbox-partner-secret`,
  created 2026-09-26 UTC, and the gen side reads it as `KJBOX_PARTNER_SECRET`. The previous
  config was backed up to `config.json.bak-20260925-*`. To rotate: add a new secret version,
  redeploy gen, and update this key.

## 2026-09-25 - Feature: "New Rotation" auto-starts night recording for 12h (v0.116.0)

Clicking **New Rotation** now starts the `kj-night-capture` sidecar (transient systemd unit,
`RuntimeMaxSec=12h`, final snapshot on stop), so every show is recorded without anyone
starting it by hand. If it's already running, it's left alone. Failures never affect the archive.
Config: `night_capture_enabled` (default on), `night_capture_max_hours` (12). Verified on
NomadPC: start, already-running, timeout → final snapshot, restart after a failed timeout.
See [NIGHT-RECORDING.md](NIGHT-RECORDING.md).

## 2026-09-25 - Fix: Real-night edge cases from the 2026-09-24 show (v0.115.0)

Four failures mined from the ActionRecorder log of the 2026-09-24 show
(catalogue: [TESTING.md](TESTING.md) § "Edge cases from real nights").

- **Photo consent 429s:** `savePhotoConsent` now sends `device_id` (own budget, not
  the venue's shared IP). The buttons are disabled while a save is in flight, and
  re-tapping the current answer sends nothing. A static test now fails on any new
  singer POST without `device_id`.
- **Push for singers with no phone:** `/sing/push/subscribe` accepts phone **or**
  `device_id`. New `sing_push_subscriptions.device_id` column (additive migration).
  Ladder and decision pushes match phone-less subs by the device that made the
  request. The client now checks the response instead of claiming push is on.
- **Per-IP rate limit was 5, not 60:** `config.py` still defaulted
  `sing_rate_limit_per_ip` to 5 (from the old IP-only limiter), overriding the
  intended 60. On venue wifi the 6th singer action in 5 min would 429 everyone.
  Defaults are now 60 per IP and 8 per device.
- **SSD dropout blamed the file:** `/play` returns 503 `library_drive_offline`
  (with a "replug the SSD" toast) when the file is under `external_media_mount` and
  the drive is down, instead of "bad zip" / "invalid path".
- **ActionRecorder:** unmatched `/sing/...` paths (scanner probes) are logged as
  `actor: anonymous`, not `kj`.
- Test infra: `KJ_E2E_PORT` overrides the fixed E2E server port (5099), so two
  worktrees can run the E2E suite at once.

## 2026-09-24 - Fix: Popular songs (>50 versions) couldn't be requested (v0.114.1)

Singer Owen tapped Backstreet Boys "I Want It That Way" live and got
5 × "Couldn't send", then "You've submitted a lot". Nothing reached the KJ.

- **Cause:** the song had 60 versions in search. A plain tap sends a `kj_pick` with
  the whole snapshot, and `_validate_kj_pick_payload` still refused anything over
  50 (a Phase A guardrail). Search unification now surfaces every local copy, so
  popular songs go past it.
- **Fix:** oversized snapshots are trimmed to the 50 best by `priority_rank`
  (the same ranking auto-approve / ⭐ BEST use). Only >1000 versions are refused.
- **Also:** a `/sing/submit` 400 now refunds the device's rate-limit slot, so a
  singer retrying a rejected submit no longer locks themselves out. The per-IP
  slot is still consumed as the flood backstop.

## 2026-09-24 - Feature: Night recording — in-app ActionRecorder + sidecar capture (v0.113.0)

First step toward realistic end-to-end tests built from real nights (see
[NIGHT-RECORDING.md](NIGHT-RECORDING.md) and [FUNCTIONALITY-MAP.md](FUNCTIONALITY-MAP.md)).

- **ActionRecorder** (`action_recorder.py`): every non-poll KJ/singer request (body,
  JSON response, status, timing, client UA/IP) appended to
  `~/kjdata/action-logs/<night>.jsonl`. On by default on the device
  (`action_log_enabled`).
- **Sidecar** (`scripts/night_capture.py`): run as transient unit `kj-night-capture`
  during a show — DB row diffs, `/status` timeline, journal, periodic snapshots.
  Output in `~/kjdata/night-captures/<date>/`. Started 21:11 on 2026-09-24.

## 2026-09-24 - Fix: No answer = no photo consent; My songs consent buttons overflow (v0.112.1)

Andrew's first look at v0.112.0 on the box:

- **Unknown consent now shows as "no photos"** in the KJ rotation. It's the same red
  struck-through 📷, with a dashed outline so it can still be told apart from an
  explicit no. Previously it was invisible until hover. Clicking toggles OK ⇄ no
  (unknown → OK); a click no longer clears a choice back to unknown.
- **My songs consent buttons no longer overflow the card.** The `.push-optin .btn`
  240px min-width pushed "🚫 Please don't" out of the box on wide screens. Covered by
  an e2e bounds check.

## 2026-09-24 - Feature: Footer social links + singer social-media photo consent (v0.112.0)

Andrew asked for social links in the singer page footer, and for singers to say whether
photos/videos of them may be posted on social media, shown beside their name in the
KJ rotation.

- **Social links.** The KJ Public Request Form modal → "📣 Footer & venue notices"
  gained Instagram / Facebook / TikTok / YouTube / X / Website / Email fields. They
  render as a round icon row ("Follow us") at the bottom of every singer screen.
  Validated server-side (http(s) only; email → `mailto:`). A failed save now alerts
  with the server's reason.
- **Photo consent.** A new "📷 Ask singers whether they're OK with photos/videos…"
  toggle in the same section. When on, the confirm step asks once per device
  (optional). The device remembers the answer and sends it with each request. My songs
  lets the singer change it.
- **KJ rotation marker.** 📷 on a green tint = OK to post; 📷 struck through in red =
  please don't. Unknown shows as a faint camera on row hover (always faint on touch
  screens). Click to cycle unknown → OK → no → unknown. Duet rows get a marker per
  singer.
- Storage: night-scoped `singer_photo_consent` table keyed on the folded singer name.
  It carries across KJ renames/merges and singer self-renames ("no" wins a conflict).
- New singer strings are translated into all 32 locales.
- Tests: `tests/test_footer_social_photo_consent.py` (29) +
  `tests/e2e/test_footer_social_photo_consent.py` (7).
## 2026-09-24 - Fix: Cancelled / host-removed songs no longer linger on My songs (v0.111.1)

Report: a cancelled song stayed on the singer's list, struck through, reading "Added to the
queue." — `_statusLine` had no `cancelled` case and fell through to the default.

- **Singer-cancelled songs leave the list** (✕ Cancel, and the original of a ⇄ Change, which
  the server cancels on approval). The card disappears immediately on a successful cancel
  (local state updated, no wait for the poll) with a 15 s "Cancelled: <song>" notice.
- **Host-removed songs are named honestly**: `/sing/my-requests` now sets `removed: true` when
  an approved request's rotation entry was cancelled by the host (status `Cancelled` — it
  stays in the rotation for the KJ, and the phone used to compute a bogus "#N in line" for
  it) or deleted. Shown as "The host took this song off the list — ask them if that's a
  surprise."; not counted as a live song (tab badge, status tile).
- **✕ Dismiss** on rejected and host-removed cards forgets the request on this device
  (`forgetRequestId`) so the singer isn't stuck with it all night.

## 2026-09-24 - Feature: KN panel buttons match rotation search — source-coloured Download + ▶ Preview (v0.111.0)

Andrew wanted to tell GCS-mirror downloads from YouTube downloads at a glance in the
Karaoke Nerds panel, the same way the rotation-link search already shows them:

- **Download buttons show their source.** YouTube = red outline + YouTube icon, GCS
  mirror = green outline + Drive icon. They reuse the rotation search's `RS_ICON_*`
  SVGs and `dl-youtube`/`dl-mirror` classes (`knSourceDownloadBtn`). Clicking a mirror
  download shows "Queued" and keeps the icon.
- **▶ Preview on every playable version:** library files, already-downloaded tracks,
  mirror files and YouTube tracks. It uses the shared `previewButtonHtml` from
  `preview.js`, so it opens the same in-browser audition modal as rotation search.
  Disc-only rows have nothing to audition, so they get no Preview button.
- The rotation-search button styles (22px height, pink/green/red accents, fixed 88px
  Play/Download width) now also apply to `.kn-track-actions`. KN version rows wrap
  their badges under the brand name, so the name isn't squeezed to one letter.
- Tests: 4 new e2e tests in `TestKnGroupedPanel` (source icon/class, Queued keeps the
  icon, Preview count incl. none on disc-only rows, Preview descriptor).

## 2026-09-24 - Feature: Singer UI polish — app-shell header, "Existing singer" picker, honest availability copy (v0.110.0)

Andrew's device-testing feedback on v0.108.x, three items:

1. **Version rows say how sure we are it'll play** (not where the file lives), with a
   coloured tier dot on a full-width line under each version:
   🟢 local — "Definitely available — works even offline";
   🔵 cloud mirror — "Very reliable — from our cloud library · 9 MB";
   🟠 YouTube — "Almost always works — YouTube downloads occasionally fail".
   Confirm-screen source lines reworded to match.
2. **Duet partners: "👥 Existing singer" / "+ New singer"** replace the always-visible
   wall of everyone's names. Existing opens a picker built for 50+ names: fixed-height
   modal, filter box pinned on top (accent/case-folded, Unicode-aware), A–Z list with
   sticky letter headers, 46px tap rows, already-added names disabled, and a
   "+ Add "X" as a new singer" escape hatch when the filter finds nobody (or the list
   fails to load). Picked partners render as a name + "On tonight's list" row (no
   name/phone fields). Backend: `/sing/singers` now splits KJ-typed duet labels
   ("Anya & Celeste", "Cam + Taylor" — no `singers_json`) into individuals
   (`_split_duet_name`; `&`/`+` only, never "and").
3. **Consistent app-shell header, no tab-switch pop-in.** A persistent `<header>` outside
   `#sing-root` holds brand + 🌐 language (a real flex row — the pill used to be absolutely
   positioned in every card and overlapped the first thing in it) and a status stack built
   from ONE `statusTile()` component: "Your next song" (My songs always, Rotation, or any
   tab when ≤3 from the mic → green) and "Now on stage / Up next" (Rotation). CSS layout
   tokens (`--nk-shell-w`, `--nk-gutter`, `--nk-pad`, `--nk-radius*`) give the header,
   tiles, cards and footers one shared column, so edges line up on every tab. Jank fixes:
   everything paints synchronously from cached state (`state.nowPlaying` fed by both
   `/now` and `/my-requests`; My songs list painted from the cached view-model; rotation
   list stale-while-revalidate) and refreshes in place; the stage tile's first load is a
   same-size skeleton. Replaces the old in-card "You're next" banner, the "Now / Up next"
   widget and the sticky next-song bar (the bottom tab bar already reaches My songs).

Tests: e2e `TestExistingSingerPicker` (5), `TestShellHeader` (3), availability tiers;
integration `TestSplitDuetName` + KJ-typed duet endpoint case.

## 2026-09-24 - Fix: KN panel grouped by song + mirror-only versions reach singers (v0.109.0)

Report: searching "fall out boy dance dance" in the KN panel showed library files in a flat
"In your library" list, the song split across KN's "Dance, Dance" (community) and
"Dance Dance" (full catalog) spellings, and a Funbox GCS-mirror file in its own section —
and the singer UI didn't show the Funbox file at all.

- **Singer search now includes standalone GCS-mirror versions.** The grouped branch of
  `unified_search` computed `divebar_rows` but never passed them to
  `_group_search_results`, so any mirror file that no KN row or local file covered was
  silently dropped for singers. They now join their song's group as a KN-shaped version
  (`kn.divebar` set, no YouTube URL, `mirror_only: true`) — the shape the singer UI already
  renders, previews and submits as `source_type=divebar` (and kj_pick binds to), so no
  singer frontend change was needed.
- **KN panel uses the singer grouping.** `POST /karaoke-nerds/search` now returns
  `{songs, karaoke_nerds_timeout}` (`unified_search(grouped=True, include_disc_only=True)`):
  one collapsible row per song holding its library files, KN tracks and mirror files,
  playable versions best-first, then disc-only KN rows — only for brands we don't already
  have (matched by canonical brand or raw code / disc-id prefix). Header shows
  "N in library" + version count; the top song opens by default. Local-catalog cap raised
  from 10 to `sing_search_catalog_limit` (60), matching singer search.
- **Result grouping ignores file-quality tags** `(MPX)` / `[HM]` (and `multiplex` /
  `homemade`), which split "Fall Out Boy (MPX)" and "Dance, Dance [HM]" into their own
  groups. Grouping-only (`text_normalize.result_group_key`); `group_key` — also the persisted
  play-stats `song_key` — is unchanged. `(Live)` etc. stay distinct.
- **Brand registry:** `ME-` / `PY-` disc prefixes now resolve to Mr. Entertainer / Party
  Tyme (the library's download sets), so those files rank as commercial brands instead
  of "Library file".

## 2026-09-24 - Fix: Singer UI i18n on the public host + tappable rotation preview (v0.108.1)

- v0.108.0 rendered raw translation keys on `sing.nomadkaraoke.com`: `i18n.js` fetched
  `/static/messages/<locale>.json` relative to the blueprint base (`""` on the public host),
  but singer assets are only served under `/sing/static/` there. Fixed in PR #226 by
  resolving the messages directory from `import.meta.url`; v0.108.1 bumps the asset
  version so browsers that cached the broken file (4 h `max-age`) pick up the fix, and
  restarts the service so the new `APP_VERSION` lands in the HTML.
- Rotation-tab ▶ Preview: the button sat inside the clipped song span, so a long title
  pushed it out of the tappable area. Title text is now its own clipped span; the button
  never clips (+ e2e click assertion).

## 2026-09-23 - Feature: Singer UI walkthrough fixes + full localisation (33 languages) (v0.108.0)

A full "walk the product as a real singer" pass on the live `/sing` UI (two personas,
KJ side driven through the box API), then fixes for everything it surfaced, plus the
same auto-translation pipeline karaoke-gen uses. Findings + rationale:
`docs/archive/2026-09-23-singer-ux-walkthrough-i18n-plan.md`.

**Localisation (new)**
- `kj-controller/static-sing/messages/en.json` is the single source of every singer-facing
  string (~350 keys, nested, `{placeholder}` interpolation, CLDR plural forms). 32 locale files (33 languages with English) are generated by `scripts/translate.py` (copied from gen: Gemini/Vertex two-pass
  translate+review, shared GCS cache `nomadkaraoke-translation-cache`, `glossary.json`
  keeps brand/product names untranslated). `scripts/validate-translations.py` checks key +
  placeholder parity; `scripts/check-i18n-keys.py` checks every `t()` key in `sing.js`
  resolves. New `.github/workflows/i18n.yml` runs both; `.githooks/pre-commit` auto-translates
  when `en.json` is staged; workspace `scripts/translate-all.sh` gained the 6th directory.
- Runtime `static-sing/i18n.js` (no build step): locale = `?lang=` → saved choice →
  `navigator.languages` → English; loads `messages/<locale>.json` (English always loaded as
  fallback, so a missing string never renders as a raw key); sets `<html lang dir>` (RTL for
  ar/he); fills server-rendered strings via `data-i18n` attributes (offline banner, closed
  page, code entry). 🌐 language pill on every card opens a native-name picker; switching
  re-renders in place. Service worker shell now caches `i18n.js` + `en.json`.

**Walkthrough fixes (singer UI)**
- **Shared-venue-wifi rate limit** — all singer mutations were budgeted per IP (5 / 5 min),
  which on venue wifi is one address for the whole bar. Now budgeted per device
  (`sing_rate_limit_per_device`, default 8 / 5 min) with a loose per-IP ceiling
  (`sing_rate_limit_per_ip`, default now 60). Every 429 shows one honest "too many changes
  from this phone" message (reorder/rename used to say "couldn't save").
- **Search ranking** — grouped results are ranked by relevance (exact title → in library →
  version count) instead of raw catalog order, and the singer search's local-catalog cap is
  60 (`sing_search_catalog_limit`) instead of the KJ picker's 10, which used to truncate the
  popular songs entirely (Luis Fonsi 5th for "despacito"; Jeff Buckley 8th, Leonard Cohen
  10th for "hallelujah").
- **Single-version songs** now get the same decision row as multi-version ones (Community/
  Commercial pill, format pill, brand, ▶ Preview) — previously a bare "Add to queue".
- **One primary button everywhere**: "Request this song →" (multi-version songs add "Best
  version picked automatically · Choose from N versions →").
- **Change-song mode is visible**: a "Swapping out: <song>" banner on search (with "Keep my
  song" to back out), "Swap to this song?" confirm copy, no partner section on a swap, and
  the pending replacement card says "Replaces <song> once the host confirms"
  (`supersedes_request_id` now on the public request view).
- A song that is **playing right now** no longer offers ⇄ Change / ✕ Cancel.
- **Duets** show every first name in the rotation ("José & Maria") via new `display_name`.
- **Copy for everyone**: "KJ" → "the host" (one explanatory "your host (the KJ)" on the name
  screen), idioms removed ("break a leg", "flag the KJ down"…), "#3 in line", "You're next —
  right after this song" (My songs now agrees with the Rotation tab), empty-state numbering
  follows the cards actually shown, house rules quote the configured ♥ threshold and no longer
  reference a screen that doesn't exist.
- Name screen: Nomad Karaoke brand strip (+ "with <KJ name>" when set), phone example in the
  venue's SMS region, shorter consent text, search box focused after Next.
- Rotation rows wrap to two lines up to 480 px (titles no longer truncate on a 390 px phone);
  the next-song bar wraps its status instead of truncating; notifications block renders
  immediately (no 2 s layout shift); links inside it keep the accent colour; favicon 404 on the
  public host fixed (`static-sing/favicon.ico`).
- Unknown local disc-id prefixes are labelled "Library file EEK-01507" rather than shown as
  the *brand*.

**New (Andrew's mid-session to-do)**
- **▶ Preview on My songs cards and every Rotation-tab row** for songs already on the box:
  new `previewable` + `entry_id` fields on `/sing/rotation` and `/sing/my-requests`;
  `POST /sing/preview/resolve` accepts `{"source":"entry","entry_id":N}` and resolves the
  file server-side (paths never reach the phone; 404 until the file is present).
- **KJ-configurable footer** under every singer screen (Public Request Form modal → "📣
  Footer & venue notices"): a free-text message shown verbatim + pre-built, translated,
  toggleable notices (🔌 phone chargers at the host's table, 📺 lyrics on the big screen,
  🎤 duets welcome, 📱 add more songs any time, 💜 tips, 📶 wifi, 💧 water, 📸 photos).
  Stored as `sing_footer_settings` in `rotation_meta`; rides `GET/POST
  /rotation/requests/config` (`footer_settings`); singers read `GET /sing/event-info`.

**Tests**: `tests/test_sing_ux_i18n.py` (rate-limit keying, duet names, relevance ranking,
footer store/config/endpoint, entry preview, message-file parity + no-jargon guard) and
`tests/e2e/test_sing_i18n_footer.py` (language switch/persist/RTL/fallback, code-entry
translation, footer, single-version row, auto-pick hint, empty-state numbering, change-mode
banner + confirm, now-singing card, "replaces" line, duet rotation rows + preview).

**Noted, not changed**: Tip tab pre-selects the threshold amount; the 300 ms anti-mis-tap
window silently swallows a tap on freshly rendered results; singers can't see a YouTube
track still downloading on the box; a duet partner is flagged `has_tipped` in KJ singer
stats when only the lead's entry was hearted.

## 2026-09-22 - Feature: Singer UI — decision-grade version picker, tabs, honest refresh (v0.107.0)

Four singer-UX improvements to the public `/sing/*` SPA:

1. **"Auto-select best version" wording** — the multi-version CTA no longer
   claims "the KJ picks" (auto-approve is normally on). Verified first that
   auto-pick (`resolve_kj_pick_best`) ranks with the same
   `version_priority.rank_version` + config the admin picker and the
   rotation-link "Best" pill use — new tests pin the equivalence.
2. **Version rows that help singers decide** — each expanded version shows a
   tappable **Community/Commercial pill** (explains cover-band audio vs
   original-audio-minus-vocals), the **full brand name** ("Karaoke Version"
   not "KV", via new `priority_display` from `annotate_versions`) tappable
   for a curated brand blurb, a **format pill** (MP4 / CDG+MP3) opening a
   technical-details modal (new token-gated `POST /sing/media-info`, path
   withheld), and a **▶ Preview** button reusing the KJ preview player
   (`static/preview.js` gained a `window.__PREVIEW_URL` hook; new
   `/sing/preview/*` + `/sing/lib/*` token-gated, rate-limited delegates).
   Filenames/full paths no longer shown to singers.
3. **Bottom tab bar + hash routing** — 🎵 Request / 🎤 My songs (live badge) /
   📋 Rotation (new full-page view). Steps map to `location.hash`, so browser
   Back navigates inside the SPA and a reload restores the section.
4. **Honest rotation freshness** — the "updated just now" label previously
   rendered once and never changed; rotation views now tick the age every 5s,
   auto-refresh every 30s while visible, and carry a manual ↻ Refresh button.

Follow-up batch (same release, 2026-09-23):

5. **House rules tucked away** — the 🎤 House rules section is now a collapsed
   one-line `<details>` instead of a full card dominating every screen.
6. **💜 Tip tab + tip-for-heart priority** — new tab (shown when the KJ
   configures payment handles) linking to Venmo / Cash App / PayPal / custom
   URL. After tipping, the singer files a claim (`POST /sing/tip-claim` → a
   `source_type="tip"` meta-request, never auto-approved); the KJ's Requests
   panel shows "💜 Tip $25 — Confirm/Dismiss". Confirming hearts (`paid` ♥)
   every active entry the singer appears in and, at/above
   `sing_tip_priority_threshold` (default $20), applies the same singer-level
   +1 `priority_bias` as the rotation view's bump-up button. New config keys
   (all optional): `sing_tip_venmo`, `sing_tip_cashapp`, `sing_tip_paypal`,
   `sing_tip_url` (+ `sing_tip_url_label`), `sing_tip_priority_threshold`,
   `sing_tips_enabled` (explicit off switch).
7. **Duet partner auto-match** — the confirm screen offers tap-to-add chips
   of tonight's known singers (`GET /sing/singers`), and `/sing/submit`
   canonicalizes typed partner names onto known spellings (folded-exact,
   unambiguous first-name, or length-scaled Damerau-Levenshtein typo match) so
   "sara" no longer re-enters "Sarah B." as a duplicate singer.

Third batch (same release, 2026-09-23):

8. **House rules → Rotation tab only, single layer** — the collapsed section
   now lives only on the 📋 Rotation view and expands straight to the full
   rules (no nested "Read the full rules").
9. **Tip tab last + smoother payments** — tab order is now Request · My
   songs · Rotation · 💜 Tip. The tip flow is amount-first: $5/$10/$20
   presets (♥ marks ≥ threshold) + custom, with the chosen amount
   deep-linked into each payment app (Cash App/PayPal path amounts, Venmo
   pay intent). New `sing_tip_stripe_url` config key surfaces a "Card /
   Apple Pay" button (Nomad's existing Stripe payment link
   `https://buy.stripe.com/00geUZgfHdhx6TS001` — the same one the live
   nomadkaraoke.com/tip page uses). **Zero-config fallback**: with no tip
   keys configured, tipping is ON pointing at nomadkaraoke.com/tip
   (`sing_tips_enabled: false` disables). While the Tip tab is open, claim
   statuses poll every 15s so a KJ confirmation reaches the singer.
10. **Infra (Cloudflare, recorded per standing rule)** — the parked
   `kjtip.me` zone now 301-redirects everything to
   `https://nomadkaraoke.com/tip` (proxied placeholder A `192.0.2.1` +
   `www` CNAME, zone dynamic-redirect ruleset "kjtip.me → nomadkaraoke.com/tip").
   Handy short link for venue signage/QR.
11. **Dev harness rewritten** — `dev_server.py` now runs the REAL
   RotationManager/SingStore/SmsStore on `~/kjdata-dev/rotation.db`
   (seeded with a realistic mid-night rotation: now-singing/up-next/duet/
   ♥-tipped/bumped/on-hold entries + pending song & tip claims), fixing the
   mock's broken `/sing/my-requests`. `--reseed` wipes+reseeds, `--db PATH`
   runs any rotation.db, `--fetch-real` scp's a read-only copy of the live
   DB from nomadpc. Sheet sync is stripped from dev config.

Fourth batch (same release, 2026-09-23):

12. **Tip tab parity with nomadkaraoke.com/tip + KJ-configurable settings** —
   the singer Tip tab now mirrors the public tip page: "♡ Tip {KJ name}"
   header, $3/$5/$10/$20 presets + custom amount, and branded method buttons
   (CashApp green / Venmo blue / PayPal blue / Zelle purple with
   copy-to-clipboard / Card purple) using the same icons, colors, and URL
   shapes as `public-website components/TipPage.tsx`. All tip settings are
   now editable from the **Public Request Form modal** (💜 Tipping section):
   enable toggle, KJ display name, Venmo/Cash App/PayPal usernames, Zelle
   phone/email, Stripe card link, ♥ threshold. Stored in `rotation_meta`
   (`sing_tip_settings` JSON) — modal values override the `sing_tip_*`
   config.json fallbacks, and clearing a field reverts to the fallback.
   `apply_confirmed_tip` reads the same effective threshold the singers see.

Fifth batch (same release, 2026-09-23):

13. **"Show upcoming singers" removed from My songs** — redundant with the
   dedicated 📋 Rotation tab.
14. **"Sung here before? Need ideas?" on the Request screen** — collapsed
   `<details>` under the search box showing the singer's own play history
   ("You've sung before", from the same play-stats DB as the KJ Song Stats
   panel, matched on normalized singer name) plus "Crowd favourites here"
   (venue top songs). Tapping a row fills the search box and runs the
   search. New token-gated `GET /sing/my-stats`. Dev harness now seeds
   historical plays (into `~/kjdata-dev/media_library.db` — the dev config
   redirects `media_db_path` so seeds never touch a real stats DB).

15. **Pre-tabs landing screen removed** — the old home screen (now-playing
   widget + rotation expander + "Get started" gate) was an orphan once the
   tab bar existed: not a tab, duplicated the Rotation tab, and buried
   Request behind a Continue tap. Fresh visits now boot straight into the
   Request flow (search when the singer is known, the name screen — which
   inherited the welcome copy and a "Switch singer" link — when not).
   Smart-restore to My songs still applies from an untouched boot screen; a
   stale `#name` hash degrades to search once identity exists; the search
   screen's dead-end Back button is gone (tabs are the navigation).

16. **My songs: personal status banner** — the venue-wide Now/Next widget
   (duplicating the Rotation tab) is replaced by a personal banner: "🎤
   You're next" / "#70 · ~305–311 min", fed by the singer's own queue
   positions; hidden when they have no live songs.
17. **?r= accepts a comma list** — `?r=1,2,3` seeds several request ids at
   once (legacy single-id links unchanged). Powers the dev harness's
   "review as <singer>" URLs; also usable by a KJ to hand someone their
   songs list.
18. **Dev harness: real nights** — `--fetch-real` now tries `nomadpc` then
   `nomadpctunnel`; new `--night YYYY-MM-DD|biggest` restores an archived
   night from the copied DB into the live rotation as a mid-night snapshot
   (first ~40% Done, one Now Singing, one Up Next, rest Waiting — e.g.
   2026-04-09: 118 tracks, 45 singers); `--as <name>` (default Andrew)
   links approved sing_requests to that singer's entries and prints a
   ready `?r=` singer URL so "My songs" shows their attributed songs
   (queued + Already sung). Reloader disabled (it re-ran the restore and
   orphaned the links).

19. **My-songs bar reworked** — it now names the singer's actual next song
   ("Your next song (of 11): Good Charlotte — Anthem") instead of a bare
   count, and only appears where it earns the space: on the Rotation tab,
   or on any tab (green urgent styling) when the singer is ≤3 songs from
   the mic. Wait estimates everywhere now format ≥1h as "1h 28m" instead
   of "88 min" (rotation list, song cards, bar, My-songs banner).
   Dev harness `--as` takes a comma list and prints one attributed singer
   URL each (e.g. `--as Andrew,Celeste,Jasmine`).

20. **?r= carries edit tokens** — items may be `id` (read-only status view)
   or `id:edit_token` (full self-service: Cancel / Change song / ▲▼
   reorder, exactly as if the device had submitted the song). The dev
   harness's per-singer review URLs now include the tokens, so reviewing
   as Celeste shows the complete self-service card controls.

21. **Drag-to-reorder** — the per-card ▲▼ buttons are gone; a "↕ Reorder
   songs" button on My songs (shown with 2+ reorderable songs) switches to a
   compact drag list (⠿ handle, pointer-based so it works on touch; the
   handle is touch-action:none while the list still scrolls), then "Save new
   order" files ONE reorder request with the full order. Poll repaints are
   suspended while dragging.
22. **Notifications explained + add-a-number** — the My-songs opt-in block is
   now a "🔔 When you're up" section listing each channel's real status
   (browser pop-up on/off/blocked/iOS-install; text message to <number>)
   plus a plain-language summary ("You'll get BOTH a pop-up and a text").
   Singers can add or change a mobile number after signup: new
   `POST /sing/update-phone` writes it onto every request the device proves
   ownership of (edit_token), which is exactly where `_resolve_sms_target`
   reads the number — so "you're up" texts work retroactively. The push
   subscription re-syncs with the new number client-side.

23. **Compact song cards** — Cancel/Change are now small right-aligned
   buttons ("⇄ Change" / "✕ Cancel") beside the title+status, roughly
   halving card height. Change is NOT redundant with cancel+re-request:
   it files a supersede, so on approval the new song keeps the original
   entry's queue slot instead of dropping to the bottom (tooltip added).

Backend (`sing.py`, `sing_store.py`, `routes.py`, `version_priority.py`)
requires a service restart.

## 2026-09-22 - Change: KN panel + Library filter unified onto the shared search engine (v0.106.0)

Search-unification recs 5–6 (final two items of the 2026-09-19 handoff). `POST
/karaoke-nerds/search` now returns the full `unified_search` payload — the KN
panel gets the exact composition rotation/singer search get: server-side
`in_library`, Divebar GCS-mirror cross-ref (`track.divebar` → panel downloads
from the mirror instead of YouTube), local-master suppression, and a new
server-side `local_path` join (KN track's YouTube video already on disk →
"Downloaded / Play"). The panel's client-side matching from #219
(youtube_id map, normalized master match, per-song "In your collection" term
filter) is deleted — replaced by server-provided "In your library" and
"GCS mirror" sections. New `GET /library/search` backs the Library panel's
filter with `unified_search(local_only=True)`, giving it the same typo
tolerance as rotation search ("boks" now finds "Books from Boxes"); the
old client-side term filter remains only as instant first paint + offline
fallback. No device config changes.

## 2026-09-14 - Change: Karaoke Nerds search no longer scrapes karaokenerds.com (v0.100.0)

`karaoke_nerds.search()` (song search behind `/karaoke-nerds/search`,
`/rotation/search`, and the public `/sing/search`) previously scraped
karaokenerds.com/Search on every query — including per singer keystroke during
live shows — which drove KaraokeNerds' aggressive 429 rate limiting. It now
queries **our own** `karaokenerds_community` catalog through the Divebar Cloud
Function (`divebar.kn_community_search`, new `kn_community_search` action),
refreshed daily by the authorized `kn-data-sync` export. Same result shape, no
new device config (reuses `divebar_api_url`). **Requires** the Divebar Cloud
Function's `kn_community_search` action to be deployed first (karaoke-gen infra).
Nothing on the device touches karaokenerds.com anymore.

## 2026-08-22 - Feature: Ambient + 4TB USB SSD temperature graphs in System → Stats (v0.94.0)

Added two live temperature graphs to the System → Stats section, alongside
CPU/MEM/DISK: **Ambient** (the motherboard ACPI thermal zone, a room-temperature
proxy) and **4TB SSD** (the connected SanDisk Extreme Pro). The USB SSD is an
NVMe drive behind an ASMedia bridge that `sensors` can't see — it's read with
`sudo smartctl -j -x -d sntasmedia /dev/sda` (device auto-detected via `lsblk
-S`, cached 20s). Bars color cool→warm→hot by threshold. A note line surfaces
the drive's **lifetime SMART over-temp counters** (`warning_temp_time` /
`critical_comp_time`) — the persistent "has it ever overheated" record; on
NomadPC both read 0 min. Requires `smartmontools` (added to MINIPC-SETUP.md);
degrades gracefully (row hides) if absent or on a Pi with no external drive.
`GET /system/stats` now also returns `ambient_temp_c`, `ssd_temp_c`,
`ssd_warning_time_min`, `ssd_critical_time_min` (each omitted when unavailable).

## 2026-07-17 - Fix: VLC video no longer covered by the rotation ticker (v0.87.2)

The VLC karaoke renderer now honours the reserved top ticker strip
(`video_top_margin_px`, default 80) just like mpv — previously VLC launched
fullscreen and the ticker composited over the top of its video, while mpv
rendered below the strip. VLC ignores its own geometry CLI flags and maps its
video window only when a song starts, so `VlcKaraokePlayer._position_window`
now places the window **per-play** with `wmctrl` (matched by the `VLC media
player` window title). Because xfwm4 offsets wmctrl moves by a fixed
frame-extent amount *and* VLC nudges its own window while a 4K file loads, it
drives a short closed loop (request → settle → measure → adjust by the observed
error) until the window lands within 2px of target. Validated end-to-end on
NomadPC: VLC video settles at `1920×1000+0+80`, matching mpv. (v0.87.1 shipped
the per-play placement but a single-shot correction mis-landed on the live 4K
window at `y=160`; v0.87.2 replaced it with the convergence loop.)

Investigation context (no code change): confirmed **VLC 3.0.20 hardware-decodes
nothing via VAAPI** on NomadPC — its decoder module declines every codec, so
VLC always software-decodes. Fine at 1080p (~40% of one core), but 4K VP9 pegs a
core and drops ~⅓ of frames (the source of the glitching that prompted this
work). mpv hardware-decodes 4K VP9/AV1 fine and stays the default renderer; VLC
remains a first-class fallback for everything at 1080p.

## 2026-07-09 - Fix: Original Vocals guide muted the instrumental + hide stem folders (v0.81.0)

**Bug 1 — only vocals audible on NOMAD masters (live-show blocker).** Pressing Play on a
NOMAD track played *only* the original vocals guide; the karaoke instrumental was silent.

Root cause: the guide mix hardcoded the lavfi-complex track IDs — `[aid2]` = guide (scaled),
`[aid1]` = instrumental (full). But mpv's `id` numbering for embedded vs. external audio is
**not deterministic**: on a `replace` loadfile the previously-attached external guide can
retain `aid1` while the master's own embedded audio becomes `aid2`. Observed live on
`NOMAD-1211 - Keane - Nothing In My Way.mp4`: `aid1` = external FLAC guide, `aid2` = embedded
aac instrumental. The hardcoded graph therefore set the **instrumental** to `volume=0`
(muted) and passed the **guide** at full → only vocals. Raising the "Original Vocals" slider
actually un-muted a sliver of the instrumental (why a little backing leaked in).

Fix: `_apply_vocals_mix()` now resolves the real track IDs from mpv's live `track-list`
each time it builds the graph — instrumental = the embedded (`external:false`) audio track,
guide = the external one — instead of assuming `aid1`/`aid2`. If both tracks can't be
resolved (e.g. guide attach lost), any stale graph is cleared so the instrumental is never
left muted (falls back to normal playback). `mpv_manager.py`.

**Bug 2 — stem folders duplicated songs in the library/search.** The original-audio and
isolated/padded vocals-guide folders (`NOMAD-audio`, `NOMAD-vocals`, `NOMAD-vocals-padded`)
were being indexed, so each NOMAD master appeared up to 4× (one row per stem, all sharing
the master's brand identity). These stems feed the Original Vocals mix — they are not
playable karaoke content.

Fix: `scan()` skips these dirnames (same mechanism as the quarantine/preview-cache skip), so
only the playable master (`NOMAD-720p`) is indexed. Overridable via
`config['non_library_dirnames']`. Because the FLAC stems and the MP4 master share a
`media_id`, existing DB identity rows are intentionally **not** pruned by path (would orphan
the master); the library list is `index`-driven, so a **Rescan Media** clears the duplicates.
`media.py`, `config.py`.

**Deploy note:** backend change — takes effect after the kj-controller restart. The mpv fix
applies on the next Play (runtime logic, no renderer bounce). To drop the duplicate library
rows, click **Rescan Media** once after deploy.

## 2026-07-09 - Fix: mpv playback aborts to idle after restart (stale lavfi-complex, v0.80.0)

**Bug:** After a kj-controller service restart, a normal song could refuse to play — UI
showed "Playback may not be progressing", `time 0:00`, `audio_error: true`. Confirmed on
NomadPC with `NOMAD-1508 - Atomic Kitten - Eternal Flame.mp4` (file itself was healthy and
played fine in a fresh mpv).

**Root cause:** the long-lived karaoke mpv process survives service restarts via
`try_reconnect()`, but the fresh `MpvKaraokePlayer` object reset `_lavfi_active=False`,
desyncing from mpv's real state. mpv still carried a leftover `lavfi-complex`
(`[aid2]…amix…[ao]`) from an earlier **Original Vocals guide** song. A normal song has only
`aid1`; the stale graph references a non-existent `[aid2]`, so `loadfile replace` builds an
invalid graph → `playback-abort=true` → mpv drops to idle while the app still thinks it's
playing. Clearing the graph in place is not a fix: on mpv 0.37, clearing `lavfi-complex`
while no audio track is loaded orphans the `@rb` rubberband filter (audio never selects,
pitch breaks) and cannot be recovered via IPC — verified on device.

**Fix (v0.80.0):** `MpvKaraokePlayer.try_reconnect()` now only preserves an **actively
playing** instance (so a mid-song deploy never cuts a singer off); an **idle** instance is
torn down (`_teardown_reconnected_idle()`: IPC quit → `pkill` fallback on the unique socket
arg → unlink socket) and reported "not found", so the coordinator launches a fresh mpv with
a pristine `--af=@rb:rubberband` and no `lavfi-complex` — the same clean state as a cold
boot. For the playing case, `_lavfi_active` is reconciled from mpv's actual `lavfi-complex`
so the next song still clears a guide mix correctly.

- `kj-controller/mpv_manager.py`: `try_reconnect()` respawn-on-idle + reconcile; new
  `_teardown_reconnected_idle()`.
- Tests: `tests/unit/test_mpv_karaoke_player.py` — idle→respawn, playing→reconcile.
- Deployed to NomadPC and verified end-to-end after a full device reboot.

## 2026-07-09 - Original Vocals guide: auto-sync from GCS (write-path, v0.77.0)

**Feature (v0.77.0):** the 5-minute master-sync timer now pulls a **second** GCS prefix —
`gs://nomadkaraoke-divebar-files/files/Nomad Karaoke/vocals-padded/` — into
`NOMAD-vocals-padded/`, so guides emitted by karaoke-gen at render time (silence[intro] +
mixed_vocals, already aligned) land on the device automatically. New NOMAD tracks now get
their "Original Vocals" guide with **no** re-run of the retro-fit pipeline.

- `scripts/sync_masters.py`: `main()` runs `run_sync` twice — masters (unchanged) then the
  vocals prefix via `_vocals_config_view`. The shared `run_sync` is untouched; a vocals-sync
  error is isolated and never fails the master run.
- **Additive-only** (`vocals_sync_delete_removed=False`): the device's existing 1,459
  retro-fit guides — absent from the initially near-empty GCS prefix — are never
  reconcile-deleted. No `/rescan` poke (guides are glob-resolved at play time, not indexed).
- Config: `vocals_sync_enabled` (default **False** — flip to True on the device to activate),
  `vocals_sync_source`, `vocals_sync_dest` (""→`{download_folder}/NOMAD-vocals-padded`),
  `vocals_sync_delete_removed`.
- **Known limitation:** a recycled brand's stale guide isn't auto-removed under additive-only
  sync (future: backfill existing guides to GCS, then enable reconcile). See
  [ORIGINAL-VOCALS.md](ORIGINAL-VOCALS.md).

**Activation:** set `"vocals_sync_enabled": true` in the device config; the karaoke-gen
write-path (nomadkaraoke/karaoke-gen#875) must be deployed first so the GCS prefix populates.

## 2026-07-08 - Original Vocals guide: per-track alignment + review-clip fix (v0.75.x)

**Feature (v0.75.0, #181):** during a NOMAD master, an "Original Vocals" slider (default
0 % / off) mixes the original singer's isolated vocals under the karaoke as a sing-along
guide (mpv `--lavfi-complex` amix; shared rubberband pitch). It **auto-enables** whenever a
guide for that brand exists in `NOMAD-vocals-padded/` — no config. See
[ORIGINAL-VOCALS.md](ORIGINAL-VOCALS.md) for the full operational model.

**Per-track alignment (#182):** replaced the fixed-5 s guide padding with a measured,
human-verified per-track offset (cross-correlate `NOMAD-audio` ↔ `NOMAD-720p`, apply to the
guide). Applied to the device: re-emitted the **72** tracks whose real intro differs from 5 s
(longer title-card-plus-intro cases) at their measured offset; **excluded 8** unalignable
tracks (parody / live / pitched / unique). Padded guides: 1467 → **1459**.

**Review-clip fix (#183):** the review clips (a QA tool, *not* the emitted guides) were
misaligned for ~32 % of tracks by a `clip_cut` clamping bug when a vocal entered within 3 s of
the song start — which made a correct pipeline look broken. Review clips are now the **first
60 s of the video from t=0** with the guide `adelay`'d by the offset (mirrors the emit
exactly); the buggy onset-windowing was removed. **The emitted guides were never affected.**

## 2026-07-07 - Top ticker fills the reserved strip (v0.74.1)

**Why:** After v0.74.0 shipped, a ~21 px wallpaper band showed between the bottom of the ticker
bar (natural height ≈ font + 2·padding ≈ 59 px) and the top of the lowered video (at the 80 px
margin) — a visible gap.

**What:** The top ticker now **fills the reserved strip**. kj-controller writes
`video_top_margin_px` into `overlays.json` (`OverlayManager.set_video_top_margin`, at startup),
the overlay engine injects it into each ticker's config as `_strip_h`, and a `position:'top'`
ticker sizes its bar to the strip height (text vertically centred) instead of its natural height.
This makes `video_top_margin_px` the **single source of truth** for both the video geometry and
the ticker height, so they can't drift. Bottom tickers and non-strip setups are unchanged.

## 2026-07-07 - Ticker off video into reserved top strip + per-overlay damage (v0.74.0)

**Why:** Andrew's controlled A/B (same 4K file, same temp) showed the full-screen animated overlay
was the real 4K frame-drop lever: `4K + overlays + VNC` = mpv 122 % CPU / 168 drops vs
`4K + VNC, no overlays` = mpv 74 % / 3 drops. The overlay engine redrew the **whole** transparent
window every ticker frame, so the compositor re-blended the entire screen (video included) 30×/s.

**What (two complementary changes, both engine-flexible):**
1. **Per-overlay damage.** `overlay_engine._on_frame` now invalidates only each animated overlay's
   own bounding box (`queue_draw_area(*painter.bbox())`) instead of the whole window. Only the region
   that actually changed is recomposited.
2. **Reserved top strip.** The karaoke video renders **below** a reserved strip
   (`video_top_margin_px`, default **80**; `0` restores the old fullscreen behaviour — clean
   rollback). `mpv_manager` launches mpv borderless at `--geometry=1920x1000+0+80` (was `--fs`).
   With the ticker in the strip and the video lowered beneath it, the ticker's damage rect never
   overlaps the video window, so the compositor stops re-blending video pixels for the ticker.

Coordination is a **convention, not a shared value**: kj-controller sizes the video; the overlay
engine positions the ticker at `position:'top'` (bar height ≤ strip). VLC honours the strip only
when `video_strip_vlc` is enabled (needs `wmctrl` repositioning — **validate on device first**;
default off = VLC stays fullscreen). mpv — the default and only viable 4K engine — always honours it.

**Config:** `video_top_margin_px` (80), `screen_width`/`screen_height` (1920×1080),
`video_strip_vlc` (false). Complements the v0.73.0 GPU auto-pin.

**Measured on NomadPC (2026-07-07, 78 s / 71 samples, 4K VP9 + rotation ticker enabled,
windowed strip):** mpv **70.7 % CPU**, **7 real drops** (5.4/min), render fps 25.0 (100 %
fps-ok), hwdec vaapi, GPU busy 91 % avg, 65 °C. That's the "no-overlays" baseline **with the
ticker on** — vs the documented over-video baseline of **122 % CPU / 168 drops**. mpv
`osd-dimensions` confirmed the video renders at 1920×1000 below the 80 px strip; a screenshot
confirmed the ticker sits in the strip, not over the video. Recording:
`/home/nomad/kjdata/perf_recordings/20260707-005115-after-strip-4k-ticker`. VLC strip path
(`video_strip_vlc`) still needs on-device `wmctrl` validation before enabling.

## 2026-07-06 - Auto-pin GPU to max clock during playback (v0.73.0)

**Why:** Live 4K recordings (see the recording tool, v0.70.0) showed dropped frames on 4K video
track the **iGPU frequency stalling below its 1200 MHz ceiling** (dropping samples averaged ~1015 MHz
vs ~1115 when clean) — not temperature (a cool 64–69 °C throughout). 4K VP9 decode + compositing sits
right at this iGPU's capacity, so when the governor doesn't boost fully, it tips into drops.

**What:** The PerfSampler now pins the iGPU's minimum clock to its hardware max while a song is playing
(via the existing `set-gpu-clock.sh` helper) and unpins when playback stops. It's driven off the
sampler's existing 1 Hz playback-state signal — no change to the playback hot path, engine-agnostic
(mpv or VLC), and best-effort (a device without the sudo helper/entry simply no-ops). Toggle with
`auto_pin_gpu_during_playback` in config.json (default **true**).

This is a complementary headroom margin; a follow-up will also move the scrolling ticker off the video
into a reserved strip (shrinking the video) to remove the overlay's over-video compositing cost for
both engines.

## 2026-07-06 - Perf recording + CDG-aware health + panel reorg (v0.70.0)

**Why:** First live use of the v0.69.0 monitor (previous entry) surfaced two things:
(1) there was no way to *record* the metrics for well-informed before/after decisions — you had
to eyeball the 5-minute in-memory ring; (2) CDG tracks lit up RED with "9 drops/s" that were
actually **benign**.

**CDG-aware health (the RED was mostly a false alarm).** A CDG track declares a ~300 fps container
(the CD subcode packet rate) but the display is 60 Hz, so mpv *must* drop the surplus — frames that
were never visible. The health logic now:
- compares render fps against the **display-capped target** (`min(container, ~display)`), not the raw
  container rate;
- only counts vo-drops as "real" when the source isn't over-driving the display (a 30 fps h264 drop
  is real; a 300 fps CDG drop is decimation);
- always treats **decoder** drops (real decode failures) and fps falling short of target as problems.
The panel now shows render fps vs the real target, labels benign drops, and stops crying wolf on CDG.
CDG is also software-rendered (`hwdec: no`) — a genuine lead on subtle CDG-specific pacing, now
measurable.

**Recording.** A Record button (with a label) persists every 1 Hz sample to
`<perf_recordings_dir>/<timestamp>-<label>.jsonl` (default `~/kjdata/perf_recordings`, override with
`perf_recordings_dir` in config.json). Past sessions are listed with a computed **summary**
(duration, render fps min/avg vs target, real-vs-benign drops, GPU/CPU/temp aggregates, health
distribution) and are downloadable. `perf_recorder.py` + `GET/POST /perf/record/*`. This is the
mechanism for Phase-2 (compositing fix) before/after validation and CDG-vs-h264 comparison.

**Panel reorg.** The Overlays list is now collapsible (Hide/Show in its header, state remembered),
and the Performance section is moved to the top of the System column so playback/GPU/CPU info sits
high on screen.

## 2026-07-06 - Performance monitor + live playback-smoothness investigation (v0.69.0)

**Why:** Suspected subtle video/CDG frame-skipping that was hard to confirm ("could just be
poorly-made tracks"). Ran a live A/B measurement matrix on NomadPC and built an in-UI monitor so
smoothness can be watched during real shows.

**Investigation findings** (heavy 15 Mbps 4K H.264 30fps, live device — full detail in
[superpowers/specs/2026-07-06-perf-monitoring-design.md](superpowers/specs/2026-07-06-perf-monitoring-design.md)):
- mpv (`hwdec=vaapi`) plays single-video content with margin — **0 dropped frames** with overlay,
  compositor, VNC each on individually. The GPU is the bottleneck (pegged ~97–99%).
- Frames drop **only under stacked load**: ticker over video **+** VNC preview open **+** multi-tab
  polling → **~2 dropped frames / 18s**. No single villain; the loads are additive. VNC is the
  biggest single lever (x11vnc 0→17% of a core; Xorg +14%) and the one that tips it over.
- Under sustained load the iGPU sat at **1000 MHz, never boosting to its 1200 MHz ceiling** — a
  power/thermal cap and a likely direct cause of the GPU-bound drops.
- VLC (legacy path) **never drops but software-decodes at ~206% CPU** (≈2 cores) — robust to GPU
  pressure but 3× the heat/power; not a free win.
- Content is not the cause (library is ~all 30fps; even 15 Mbps 4K decodes fine on hwdec).

**What shipped:** a lightweight Performance panel in the KJ UI (`perf_sampler.py` 1 Hz sampler →
`GET /perf/stream`, polled only when the panel is open) surfacing engine dropped-frames/FPS, GPU
busy% + act-vs-max freq, per-process CPU, overlay self-reported FPS, VNC-connected, temperature and
`/status` latency; A/B toggles (overlay / compositor / GPU-clock / VNC) + VNC auto-pause during
playback; and a fix for the `pgrep`-per-`/status`-poll churn.

**Device-side artifacts to apply on NomadPC (one-time):**
```bash
# 1) let the perf monitor start/stop the overlay engine + pin the GPU clock (NOPASSWD)
sudo tee /etc/sudoers.d/kj-perf >/dev/null <<'EOF'
nomad ALL=(root) NOPASSWD: /usr/bin/systemctl start overlay-display, /usr/bin/systemctl stop overlay-display
nomad ALL=(root) NOPASSWD: /opt/nomad/kjbox/kj-controller/set-gpu-clock.sh
EOF
sudo chmod 440 /etc/sudoers.d/kj-perf && sudo visudo -c
# 2) the GPU-clock helper ships in the repo; ensure it is executable
chmod +x /opt/nomad/kjbox/kj-controller/set-gpu-clock.sh
```
Both the compositor and GPU-clock toggles are **not persisted across reboot** by design (an
experiment must not silently become permanent config). See
[MINIPC-SETUP.md](MINIPC-SETUP.md#57-performance-monitor-artifacts) for details.

## 2026-07-05 - AV1 karaoke videos crashed mpv → switched NomadPC to the non-free Intel media driver

**Why:** ~25% of recent YouTube downloads are AV1-encoded, and every AV1 file reliably
SIGSEGV'd the mpv karaoke engine within ~4s (deterministic; 5+ coredumps, fault in
`libavcodec.so.60` reached from `avcodec_send_packet`). This was the real cause of the
2026-07-02 on-stage failure — once mpv died, every subsequent song failed until a manual Fix.
VLC played the same files fine.

**Root cause (corrected):** NomadPC ran the stock `intel-media-va-driver` — the DFSG **free**
repack (`24.1.0+dfsg1`), which has Intel's AV1 decode kernels stripped/degraded. It
*advertises* `VAProfileAV1Profile0` in `vainfo` but returns "internal decoding error 23" on
real decode, and ffmpeg 6.1.1 mishandles that into a null-pointer deref → segfault. mpv
defaults to `hwdec=vaapi` (`/etc/mpv/mpv.conf`), so the engine always used hardware decode and
always hit the broken path. It was **not** an mpv/ffmpeg version bug — Ubuntu noble ships no
newer ffmpeg/mpv/dav1d anyway, and the same crash is reported upstream on ffmpeg 7.0.

**What:** Replaced the free driver with Intel's full upstream **non-free** driver — no reboot,
one-package swap:
```bash
sudo apt-get install -y intel-media-va-driver-non-free   # 24.1.0+ds1-1; removes the free pkg
LIBVA_DRIVER_NAME=iHD vainfo | grep -i av1                # VAProfileAV1Profile0 : VAEntrypointVLD
# VA drivers load per mpv process → relaunch the engine (no reboot):
curl -s -X POST http://127.0.0.1:5001/fix_audio -H 'Content-Type: application/json' -d '{}'
```
Verified: all 4 known AV1 files (My Hero, Olivia Rodrigo – Drop Dead, Afroman – Because I Got
High, Justin Bieber – Baby) now **hardware**-decode (`hwdec-current=vaapi`, 0 new coredumps);
H.264 control (ABBA) unaffected; rubberband pitch + HDMI audio intact; CPU ~half of software
decode. Device left on stock `/etc/mpv/mpv.conf` (`hwdec=vaapi`); the only delta from stock is
this driver package.

**Rollback:** `sudo apt-get install intel-media-va-driver` (restores the free driver;
`va-driver-all` is satisfied by either).

**Interim mitigation (NOT deployed):** forcing software decode with `--hwdec=no` (or a user
`~/.config/mpv/mpv.conf` `hwdec=no`) also stops the crash, but costs ~85% of one CPU core per
song vs hardware decode — retained only as a documented fallback.

**Backstop:** Track A auto-recovery (v0.68.0 #165 / v0.68.1 #166) still auto-restarts the engine
and shows the KJ an amber banner if any future file crashes it.

**Deferred (needs physical access):** a full system/kernel upgrade (372 pending noble updates,
kernel 6.8.0-100→134, mesa 24→25) is good hygiene but a *remote* reboot risks lockout (no
physical console access) — do it when someone can reach the box. It would not have fixed this
crash anyway (noble has no newer ffmpeg/mpv/dav1d). Step-by-step plan (pre-flight, rollback,
verification): [archive/2026-07-05-nomadpc-full-system-upgrade-plan.md](archive/2026-07-05-nomadpc-full-system-upgrade-plan.md).

## 2026-07-05 - Max mode: bottom toolbar so the cursor can reach the screen's bottom edge (v0.67.3)

**Why:** In fullscreen Max mode the canvas filled to the very bottom of the browser
window, so framebuffer y=1080 sat at the window's edge — you couldn't comfortably hover
the bottom of the remote desktop to trigger its auto-hide menu bar (a primary reason for
using Max). Also removed a stale hard-coded URL prefilled in the Browser Mode box.

**What:**
- **Second (bottom) toolbar.** Max mode now has two fixed 36px toolbars: the top holds the
    size + connection buttons (Disconnect / Interactive / Forget), the bottom holds the
    interactive keyboard/URL controls. The canvas is inset between them (`top`/`bottom` set in
    JS to each bar's height via the `ResizeObserver`), so its bottom edge sits 36px above the
    window edge — hovering it now reaches framebuffer y≈1078 (bottom of the desktop).
- `.vnc-max-toolbar-full` padding set to `0` so the bars stay a compact 36px.
- **Browser Mode box** no longer prefills `browser_mode_url` from config (a stale
    `youtube.com/watch?v=…` was sticking around) — it starts empty with its placeholder.

## 2026-07-05 - Screen Preview Max mode: fix click coordinates + dock controls into toolbar (v0.67.2)

**Why:** Two issues with the Screen Preview's fullscreen "Max" mode: (1) interactive
clicks landed in the wrong place, and (2) the interactive controls (Disconnect, Interactive
toggle, text+Send, keyboard keys, URL+Go) were unreachable — they render below the preview,
which the fullscreen canvas covers.

**What:**
- **Click coordinates.** `.vnc-thumbnail canvas` forced `width/height:100% !important`, which
    stretched the canvas to the (non-16:9) Max viewport. noVNC's `scaleViewport` computes an
    aspect-preserving scale, so the stretch desynced click mapping — a center click landed at
    framebuffer x≈1093 instead of 960 (~133px off). Replaced with `max-width/height:100%`, so
    noVNC sizes and centers the canvas itself; clicks now map correctly (center → 959,540) in
    every size. Cost: a negligible ~4px letterbox border in the small fixed previews.
- **Controls in Max mode.** `setVncSize('max')` now moves `#vnc-controls` and
    `#vnc-interactive-controls` into the fixed top toolbar (and back when leaving Max/hiding).
    A `display:contents` rule on the nested wrappers flattens every leaf control into the
    toolbar's single wrapping row; a `ResizeObserver` keeps the fullscreen canvas's top offset
    synced to the toolbar height as controls dock/undock or the keyboard row shows/hides.

## 2026-07-05 - Overlay click-through fix — VNC/desktop clicks were being swallowed (v0.67.1)

**Why:** In the Screen Preview's interactive mode, clicking had no effect on anything on
the device desktop (e.g. a Dropbox "unsupported desktop environment" dialog the KJ needed
to dismiss). Investigation proved the VNC path itself was fine end-to-end — the browser
emits the click, websockify + x11vnc inject it into X at the correct coordinates (confirmed
via `RawButtonPress` on `:0`). The blocker was the fullscreen `kjbox-overlay` window: its
X **input shape was the full 1920×1080 rectangle** instead of the intended empty
(click-through) region, so it intercepted every pointer click before it reached the desktop
window underneath. Proof: raising a window above the overlay let the exact same click work.

**Root cause:** `overlay_engine.py` applied the click-through input shape
(`input_shape_combine_region(cairo.Region())`) **only in `_on_realize`**. GTK resets the
input shape to the full window on the `size-allocate` that fires right after realize (and on
any later resize, e.g. an HDMI mode change), silently clobbering it — so the overlay ended up
catching all clicks. Nobody noticed because the KJ normally drives everything from the web
UI; this dialog was the first time anyone needed to click the actual desktop via VNC.

**What:**
- Re-apply the empty input shape on `realize` **+ `map-event` + `size-allocate`** (renamed
    `_on_realize` → `_apply_click_through`), so the post-realize allocate can no longer
    clobber click-through. Overlay clicks now pass through to VLC/desktop as intended.
- Added regression tests (`test_apply_click_through_*`) asserting the handler applies an
    empty input region and is a safe no-op before the window is realized.

**Deploy note:** takes effect only after the **overlay service is restarted**
(`overlay-display.service`) — autodeploy restarts `kj-controller`, not the overlay.

## 2026-07-02 - Rotation click-gesture cleanup + Library search-first view (v0.61.0)

**Why:** Three KJ-requested polish items. (1) Ctrl/Cmd+click deleted a rotation entry —
too easy to fire by accident, and rarely needed since inline edit already has a Delete
button. (2) Shift-clicking a song name opened edit mode but put the cursor in the *singer*
field. (3) The Library always rendered its full multi-thousand-file list below the search
box, which is just noise before you've searched; the placeholder's "(press /)" hint was
also confusing.

**What:**
- **Removed the Ctrl/Cmd+click delete gesture** on rotation rows (row handler, the
  modifier-hover indicators in both the per-row listener and the global keydown/keyup, and
  the dead `.rotation-delete-hover` CSS). Deletion is still available from the **Delete**
  button in edit mode. Ctrl/Cmd+click now just copies like a normal click.
- **Shift+click now focuses by target:** shift-clicking the song text lands the cursor in
  the song field (selected), a singer name in the singer field. The pencil button keeps
  singer focus. (`enterRotationEditMode` gained a `focusTarget` arg.)
- **Library is empty until you search.** A blank box shows only a hint (the header count
  still reflects the whole library). Typing **`*`** surfaces your 10 newest files
  (`/media` is already sorted newest-first). After a download/upload the box switches to the
  `*` newest view so the just-added file is visible — without wiping an in-progress search
  (the completion refresh re-runs the active query in place). The "Needs review" filter
  still shows its subset on demand. Placeholder now reads `…catalog songs (or * for
  newest)…` — the `(press /)` hint is gone (the `/` shortcut still works).

**Files:** `static/app.js`, `static/style.css`. Tests: 9 new e2e (4 rotation-gesture, 4
library, 1 download-during-search regression) in `tests/e2e/`.

**Deploy:** Frontend-only — auto-deploy `git pull`, no service restart, no playback
interruption. Takes effect on next browser refresh (`app.js?v=0.61.0` cache-bust).

## 2026-07-02 - Dedicated right-rail Requests section; Screen Preview → col2 (v0.60.0)

**Why:** Singer requests rendered into a panel nested *inside* the Rotation container
(above the rotation list). When a request arrived mid-show, the rotation container inflated
and the rotation list jumped down under the KJ's cursor — a real mis-click hazard, and
constant in Simple Mode where all requests come through the singer web UI.

**What (frontend — takes effect on browser refresh after `git pull`; no restart):**
- **New permanent `Requests` section in the right rail** (`#col2`), directly below Screen
  Preview. Header = `Requests` + a status dot (green `.yt-dot-ok` when the public form is
  on, grey when off) + a pending-count badge + a **Settings** button (opens the existing
  request-form modal — QR, kill switch, SMS). The old `Requests` button was removed from the
  Rotation header, and the inline pending panel was removed from the Rotation container, so
  **Rotation's height no longer changes when a request arrives** — it can't shift under a click.
- **Queue is capped + scrollable** (`max-height: 260px; overflow-y: auto`), so a busy night
  never pushes the sections below it. Newest-at-top-of-queue, approve in order.
- **Screen Preview moved to the top of `#col2`** in *both* modes. This made the right rail a
  single structure shared by advanced and simple, which let us **delete the Simple-mode grid
  special-case** (the `.main-layout { 1fr }` collapse + `#col1` `grid-template-areas` carve-out
  from v0.51.2/#132). Simple mode is now just the same `2fr 1fr` grid with the advanced-only
  col2 sections and col1's Overlays/System hidden. Preview still rises to the top-right; the
  existing `TestSimpleModeLayout` assertions still hold.
- Mobile (`≤768px`): `.requests-panel` slotted into the explicit section-order right after
  Rotation; the order list was renumbered.
- Tests: new `tests/e2e/test_requests_panel.py` (9 e2e) — placement, old-button removal,
  status dot, **Rotation bounding-box invariance when a request arrives**, queue cap, and the
  simple-mode rail. Full e2e (105) + integration (639) green.

## 2026-07-02 - Unify Playback Controls layout across Simple + Advanced modes (v0.56.0)

**Why:** The Playback Controls section rendered differently per mode. Simple mode used a
compact bar (buttons + Seek on one row, the two volume sliders side-by-side on the next),
which reads well; Advanced mode stacked everything full-width and taller. Advanced also
showed the Pitch control while Simple hid it. Andrew wanted one consistent, compact section
in both modes with **all** controls available in each.

**What (frontend — takes effect on browser refresh after `git pull`; no restart):**
- **Compact layout is now shared by both modes.** The `.playback-controls` grid rules
  (button-group + Seek on row 1, Karaoke + Filler volumes on row 2, header + now-playing
  spanning full width) were de-scoped from `body.simple-mode` to plain `.playback-controls`,
  still inside `@media (min-width: 769px)` so the mobile stack is untouched. The
  `grid-area: playback` placement (for #col1's simple-mode grid) stays Simple-only.
- **Pitch shown in both modes.** Removed `body.simple-mode #np-pitch-group { display:none }`.
  Pitch runtime visibility is now governed solely by the existing renderer-aware JS
  (`updateNowPlaying`: shown when `renderer.supports_pitch`, i.e. mpv). Updated the stale
  app.js comment that claimed the CSS hides pitch in simple mode.
- Tests: new `TestPlaybackControlsUnified` (5 e2e tests) asserts the compact 2-row geometry
  in both modes, that the two modes match, and that Pitch is not force-hidden in Simple. Full
  `tests/e2e/test_frontend.py` suite (69 tests) passes.

## 2026-07-02 - Replace status bar with idle now-playing status pill + filler indicator (v0.55.1)

**Why:** The bottom `#status-bar` ("Status: stopped | Filler: wii.mp3") was a redundant,
differently-styled restatement of information the now-playing block already presents when a
song is playing. When nothing was playing, the now-playing block just showed a muted
"Nothing playing" with no status pill and no indication of what filler music the audience
was actually hearing.

**What (frontend — takes effect on browser refresh after `git pull`; no restart):**
- **Removed** the `#status-bar` div (and its CSS, responsive override, simple-mode grid
  rules, and the two JS lines that populated `#player-state` / `#current-filler`).
- **Idle state now mirrors the playing state:** shows a grey **STOPPED** pill (new
  `.np-state.state-stopped`) next to "Nothing playing", reusing the same pill styling as the
  green PLAYING / amber PAUSED pills.
- **Filler indicator:** a new `#np-filler-row` (pink "♪ FILLER" badge + track name) appears
  under the title **only in the idle state** when a filler track is configured — this is the
  music actually audible between songs. It is hidden during karaoke playback (CSS
  `.np-info--playing .np-filler-row`) and when no track is set (JS toggles `.hidden`). Driven
  by the existing `current_filler_track` status field — no backend change.
- Tests: `tests/e2e/test_frontend.py` updated (STOPPED pill, filler indicator drive-test,
  now-playing-in-Playback-Controls placement); all 59 frontend e2e tests pass.

## 2026-07-02 - Playback Controls header toolbar + Simple-mode layout tightening (v0.54.2)

**Why:** The Simple/Advanced mode toggle and the Status/Filler line were tucked away
in the System section, while the Playback Controls header had empty space in its
top-right corner (unlike every other section, which carries its controls there).
Separately, Simple mode kept Playback Controls full-width across the top, which left
dead space to the right of it and pushed Screen Preview down.

**What (frontend — takes effect on browser refresh after `git pull`; no restart):**
- **Mode toggle relocated:** the Simple/Advanced segmented toggle now lives in a new
  `.header-row` at the top-right of Playback Controls, styled compact
  (`.mode-segmented-compact`: 0.65em, #222/#444/#ccc) to match the other section
  header buttons (e.g. Screen Preview's Hide/200px/Fit). Its IDs and `onclick`
  handlers are unchanged, so `setKjMode()`/`applySimpleMode()` still drive it.
- **Status/Filler moved:** the `#status-bar` ("Status: … | Filler: …") moved out of
  System and into Playback Controls (below the sliders).
- **Simple mode hides System entirely:** the whole `.system-controls` section is now
  hidden in Simple mode (its only stand-in-relevant control, the mode toggle, moved
  to the always-visible Playback Controls header).
- **Simple-mode grid tightened:** the `#col1` grid areas changed from
  `"playback playback" / "rotation preview" / "rotation system"` to
  `"playback preview" / "rotation preview"`, so Playback Controls is now the same
  width as Rotation and Screen Preview rises to the top-right corner — no dead space.

## 2026-07-02 - Fix: rescan must not clobber curated media identity (v0.54.1)

**Why:** `MediaIndex.scan()` re-derived deterministic identity from each filename and
upserted it, **overwriting LLM-refined and manually-edited `media_library` rows on every
rescan/restart** (resetting `needs_review`, polluting titles with the `[media_id]` token). This
made refinements non-durable — a critical flaw surfaced by the Phase-4 migration + rescan.

**What:**
- New `MediaLibraryStore.upsert_scanned(record)`: for a media_id that already exists, only
  refresh the on-disk fields (`file_path`, `ext`) and **preserve** artist/title/source/
  needs_review/parse_method. Brand-new media_ids still get the full deterministic row.
- `scan()` now calls `upsert_scanned` instead of `upsert`.
- `_resolve_media_id` is token-aware: a canonical `Artist - Title [media_id].ext` slug is parsed
  with the token stripped (`naming.strip_media_id_token`) and its source taken from the token
  prefix, so a brand-new tokened file also gets clean identity.

## 2026-07-02 - Download-naming Phase 4: reviewed backlog migration (v0.54.0)

**Why:** P1–P3 canonicalize *new* downloads; the existing backlog still sits at legacy
flat paths. P4 migrates it into the per-source slug scheme so the whole library is consistent.

**What:** new `scripts/normalize_download_library.py` (device-only, off-show):
- **Dry-run by default** → `normalize_report.csv` + `.md`: `media_id, source, artist, title,
  confidence, needs_review, old_path, new_path`. Correct Artist/Title in the CSV and pass it back
  with `--from-csv <file> --execute` to apply your fixes as the files move.
- `--execute`: backs up `media_library.db` / `rotation.db` / `media_index.json` first, then moves +
  renames each download into `downloads/<source>/Artist - Title [media_id].ext`, repoints the
  `media_library` row (`update_path`) + live `rotation_entries`/`rotation_archive` `file_path`
  (reusing the cleanup script's NFC/NFD-tolerant `relink_references`), and triggers a rescan.
- **Masters (`NOMAD-720p`) are exempt** — kept at GCS-native `NOMAD-####` names so the rsync mirror
  stays cheap. Missing files and already-migrated rows are skipped.
- New `MediaLibraryStore.update_path(media_id, file_path)`. Tip: run `scripts/refine_titles.py` first
  to LLM-upgrade `needs_review` names before migrating.

## 2026-07-02 - Download-naming Phase 3: canonical Artist - Title everywhere (v0.53.0)

**Why:** P1/P2 built the canonical media-identity store + download renaming; P3 surfaces it in
the UI and flips the rotation display order to a consistent `Artist - Title`.

**What (frontend — takes effect on browser refresh; backend bits need a restart):**
- **Rotation `Artist - Title` flip (req C):** rotation-search row builders (KN, local, divebar) now
  write `song_artist` as `Artist - Title` (was `Title - Artist`). Backend consumers flipped to match:
  `_resolve_sms_target` fallback split and the `song_artist_fallback` in download-and-link.
- **Available Songs canonical names + review/edit:** `list_items` now joins `media_library` so rows
  show canonical `Artist - Title` (not the raw filename) + `source`/`needs_review`. New inline ✎ editor
  (Artist + Title) posts to **`POST /media/metadata`**. A **"Needs review"** filter button + amber tag.

## 2026-07-02 - Divebar status dot fix + unified header toolbar buttons (v0.52.1)

**Why:** The "Search Divebar Karaoke" status dot stayed grey even when the catalog
modal reported "Fully synced". Separately, the Rotation and Overlays header toolbar
buttons had drifted apart visually (each button class was authored in a different PR).

**What (frontend — takes effect on browser refresh after `git pull`; no restart):**
- **Status dot fix:** `updateDbHealthDot()` set the dot's class to `green`/`yellow`/`red`,
  but the CSS only defines `.yt-dot-ok`/`.yt-dot-warn`/`.yt-dot-error`. Those tokens matched
  no rule, so the dot always fell back to the base `#444` grey — it had never shown a colour
  since it was added. Fixed the class names to match the CSS (the sibling YouTube health dot
  was already correct). The dot now goes green at ≥95% GCS-mirror sync.
- **Toolbar unification:** the Rotation buttons (Restore, Paths, Refresh, +Add, Requests,
  New Rotation) and Overlays buttons (Wallpaper, Backup, Restore, Scan to Sing, +Add) now share
  one font-size (0.75em), weight (500), padding (4px 10px), border-radius (6px), and neutral
  colour (#222 / #444 / #ccc) via a shared rule. Preserved as intentional/functional: the
  **New Rotation** red accent (it archives the whole night) and the **Paths** toggled-on blue
  active state.

## 2026-07-02 - Download-naming Phase 2: LLM parse + download renaming + dedup-skip (v0.52.0)

**Why:** Phase 1 stood up the canonical media-identity store; downloads still landed with messy,
inconsistent names and re-downloaded songs we already had. Phase 2 makes every *new* download
land with a canonical `Artist - Title [media_id]` name in a per-source folder, and skips
re-downloading files already on disk.

**What (backend — needs a service restart to take effect):**
- New karaoke-gen endpoint `POST /api/parse-karaoke-titles` (separate gen PR) turns messy
  filenames into `{artist, title, confidence}` via Vertex Gemini (fixes artist/title order, e.g.
  KaraFun-reversed). kjbox calls it via `GenClient.parse_titles`; **degrades gracefully offline**.
- Downloads (`download_video` / `download_from_url` / `download_cdg_pair`) now stage → gate →
  `_finalize_download_identity`: deterministic parse → best-effort LLM refine → write
  `Artist - Title [media_id].ext` into `downloads/{youtube,community,gen,uploads}/` → upsert
  `media_library`. Fixes the old gen `divebar__` mislabel (gen → `source=gen`).
- **Dedup-skip:** the four enqueue sites (`/download`, `/divebar/download`,
  `/rotation/download-and-link`, sing-approve) link an already-downloaded file instead of
  re-downloading when the prospective `media_id` is already present on disk.
- **`scripts/refine_titles.py`** batch-refines the existing `needs_review` backlog (DB-only,
  dry-run by default, offline-tolerant). Does NOT rename files (that is the Phase-4 migration).
- New config `parse_confidence_threshold` (0.75). Slug embeds `[media_id]` so `scan()` round-trips
  identity; YouTube dedup catches the existing backlog, community dedup is forward-looking.

## 2026-06-30 - Search-row dedup + unified renderer + redundant-download cleanup (v0.50.0)

**Why:** Searching the rotation "Link song" box for a song held in multiple forms (e.g.
*Maxïmo Park – Books from Boxes*) showed three rows that all play the same Nomad video, and one
row rendered with different fonts/pills/alignment. Root causes: a downloaded file surfaced both
as a `local` row and as a Karaoke Nerds "✓ Downloaded" row (no `local`↔`karaoke_nerds` dedup),
and the rotation search rendered KN vs local rows through two divergent templates.

**What (frontend — takes effect on browser refresh after `git pull`; no restart):**
- **Dedup:** `renderRotSearchDropdown` drops the redundant local row when a downloaded KN row
  already claims that exact on-disk path (`extractYouTubeId` → `downloadedIdToPath`), so a
  downloaded file shows once.
- **Unified rows:** new `renderRotRowHtml` skeleton (`.rs-row`/`.rs-main`/`.rs-title`/`.rs-sub`/
  `.rs-actions`); `renderRotLocalRow`/`renderRotKnRow`/`renderRotDivebarRow` delegate to it, so
  every row shares font size, title colour, and a fixed 170px action column (fmt/brand pills +
  buttons line up). The shared `.kn-track*`/`.kn-local-match` classes (also used by the main KN
  browse view) were left untouched.
- **Removed** the inline "Community" and "✓ Downloaded" pills — community shows via the section
  header + green left-accent; "Link" vs "DL & Link" already signals on-disk vs download.

**What (ops tooling — no deploy):**
- New `scripts/cleanup_redundant_downloads.py` (dry-run by default; `--execute` deletes verified
  litter and **quarantines** YT re-downloads of NOMAD masters; `--relink-twins` re-points
  rotation rows off a referenced twin onto its master first). Per-file safety: litter deleted
  only with a same-video-id completed playable; quarantine goes to `/opt/nomad/_redundant_quarantine`
  (a sibling of the download folder, outside `media_folders`, so rescan can't re-index it).
- **Executed on NomadPC 2026-06-30 (no show running):** 393 litter deleted, 95 twins
  quarantined (reversible), 14 rotation rows re-linked to masters; YTDownloads 1575 → 1087; 0
  broken links caused; media index clean. Backups: `rotation.db` / `media_index.json`
  `.bak-20260630-cleanup`. (Separately discovered 9 pre-existing broken `divebar__` rotation
  links, unrelated to this cleanup — see archive doc.)

See [archive/2026-06-30-search-dedup-row-unification-cleanup.md](archive/2026-06-30-search-dedup-row-unification-cleanup.md).

## 2026-06-30 - Feature: "Last sang" time in Singers list (v0.49.0)

**Code (v0.49.0 — frontend takes effect on browser refresh after `git pull`; backend change needs deploy + restart):**
- The Singers list already showed "Joined: Xh Xm ago" and a "Sung: ×N" pill per singer.
  It now also shows "Last sang: Xh Xm ago" immediately after the Sung pill, using the same
  compact elapsed-time format as the rotation count pill (e.g. "30m ago", "1h15m ago").
- Backend: new `_add_last_sang_to_singer_stats()` helper in `routes.py` enriches
  `singer_stats` dicts with `last_sang_minutes` at all three response sites
  (`_singer_action_response`, GET `/rotation`, redo/undo endpoint). Mirrors
  `_add_last_sang()` for rotation entries.
- Frontend: `buildSingerRow()` in `app.js` renders the label when
  `last_sang_minutes` is present; hidden when the singer has not yet sung tonight.

## 2026-06-30 - Preview cache relocated out of the download folder + content-addressed (v0.47.0)

**Why:** The "Available Downloads" (YTDOWNLOADS) list showed phantom `graphics` / `audio`
rows. They were browser-preview cache artifacts (extracted CDG halves): the preview cache
defaulted to `<download_folder>/.preview-cache`, *inside* the indexed download folder, so
`MediaIndex.scan()` indexed them as downloads. Separately, local-file cache keys were
`realpath|size|mtime`, so renaming/moving a source file orphaned its cached preview.

**What:**
- Preview cache now resolves to a **sibling** of the download folder
  (`/opt/nomad/preview-cache` on device) via `config.resolve_preview_cache_dir()` — outside
  every indexed path, so artifacts can never be indexed again.
- Local-file cache keys are **content-addressed**: `sha1(size + sha1(head 1MiB) + sha1(tail
  1MiB))` (`preview_cache.content_signature`), surviving renames/moves at ~2 MiB read cost.
  `PARAMS_VERSION` bumped `1`→`2`. GCS/divebar keying (by `file_id`) unchanged.
- `MediaIndex.scan()` also prunes the resolved preview-cache dir defensively.
- **Deploy:** one-time `rm -rf /opt/nomad/YTDownloads/.preview-cache` (old cache, 1 day old,
  regenerable); push; `systemctl restart kj-controller`. See
  [archive/2026-06-30-preview-cache-relocation-design.md](archive/2026-06-30-preview-cache-relocation-design.md).

## 2026-06-29 - Divebar GCS-mirror downloads land + CDG renders on mpv (v0.42.0)

**Why:** Selecting a GCS community-mirror (Divebar) version to download/link/play failed
for CDG zips with a "Download failed" toast, and even once downloaded a CDG zip played
audio-only (no graphics) on the default mpv renderer. The GCS mirror is mostly `mp4` +
`zip` (CDG+MP3), so both bugs hit the common case.

**What:**
- **Download extension (`utils.divebar_ext`)** — the on-disk extension was hardcoded `.mp4`
  at all three divebar enqueue sites (`divebar_download`, `download_and_link_rotation`,
  `approve_sing_request`), so a CDG zip landed as `…​.mp4`, was classified `video`, failed
  the ffprobe gate, and was deleted. Now derived server-side from the resolved download URL
  path (the GCS mirror always carries the real extension), falling back to the frontend-
  threaded catalog `format`, then `.mp4`. Frontend now threads `format` through the divebar
  download payloads (`app.js`, `static-sing/sing.js`). No `_gate_playable` change needed —
  a correctly-named `.zip` already validates via the existing `cdg_zip` path.
- **CDG graphics on mpv** — `/play` now feeds each renderer correctly: VLC gets the `.mp3`
  (auto-discovers the sibling `.cdg`); **mpv gets the `.cdg`** (graphics) with the `.mp3`
  attached as an external audio track via `audio-add <mp3> select` (after `loadfile <cdg>`).
  `audio-add` is used rather than a `loadfile` option because the `loadfile` options-arg
  position changed between mpv 0.37 (device) and 0.38+; `audio-add` is version-stable. mpv
  playback **aborts** if the audio fails to attach (a bare `.cdg` is silent). New
  `ZipPlayback.current_cdg_path()`; `audio_file` threaded through the `KaraokePlayer`
  protocol (`PlaybackCoordinator.play_video` → `play`), accepted+ignored by VLC.
- **Verified live on NomadPC** (mpv 0.37): repro CKK CDG zip downloads as `.zip`
  (`overall_ok: True`), and plays graphics + synced audio on **both** renderers
  (track-list `video=cdgraphics` + external `audio=mp3`, time-pos advancing, HDMI screenshot).
- Builds on the search-surfacing work in #114/#115 (GCS mirror rows in rotation search).
  Out of scope: bare `.cdg` (no audio) / bare `.mp3` (no video) catalog entries.

**Deploy steps**
- Backend change ⇒ **service restart required** (`git pull` + `sudo systemctl restart
  kj-controller`; interrupts active playback). kj-autodeploy is OFF. Already deployed to
  NomadPC (commit `9c656ac`, v0.42.0) and reverted to the persisted `render_mode = vlc`.

## 2026-06-28 - Ops: Full-library playability run launched on device + harness committed

**Why:** With the playability checker shipped+deployed (v0.40.0), sweep the *entire*
karaoke library once to find corrupt / unplayable files to review and delete. Internal
storage first (smaller, more diverse, higher corruption risk — fresh YouTube pulls + the
period divebar downloads were truncating), then the 4TB SSD archive. Must be monitorable,
resumable, gentle on the SSD, thermally safe, and pausable around live events.

**What:**
- **`kj-controller/scripts/playability-run/`** — committed the operational harness
  (`start.sh`, `pause.sh`, `run_all.sh`, `ssd_runner.py`, `monitor.sh`, `progress.sh`,
  `report.sh`), deployed to `/opt/nomad/playability-run/` on the device.
- **Phase A** (internal: YTDownloads + MP4-720p, ~2,485 mp4) — deep render in **both VLC
  and mpv** (the matrix), ~16–18 h. **Phase B** (4TB SSD: HyperMule ~398k CDG zips +
  NomadKaraoke ~1,982 mp4) — integrity-only, no render, gentle, ~20 days active, pausable.
- Resumable JSONL manifests (skip checked files by mtime/size, durable append-per-file);
  transient systemd units running the batch as **`nomad`** with `Nice=19` +
  `IOSchedulingClass=idle` + `CPUQuota=200%` + `MemoryMax=2G` + 0.3 s/file throttle;
  `monitor.sh` logs temp/load every 5 min and hard-stops at 92 °C.
- **⚠️ Gotcha baked into `start.sh`:** the batch MUST run as `nomad` — VLC refuses to run
  as root ("cannot be run by non-trusted users") and would falsely flag every video.
- **Runbook:** [PLAYABILITY-FULL-LIBRARY-RUN.md](PLAYABILITY-FULL-LIBRARY-RUN.md) — full
  check / pause / resume / read-results / reinstall instructions for future sessions.

## 2026-06-28 - Feature: Playability tier-2 async render verification + frontend — shipped + deployed (v0.40.0, PR #112)

**Why:** Tier-1 (the inline gate) hard-blocks on integrity+decode but skips the expensive
render proof. A file can pass the gate yet still fail to render video in the *active* renderer
(e.g. an odd codec under mpv). Tier-2 catches that off the request path so the KJ sees a warning
before hitting play.

**What:**
- **`rotation_store.py`** — new `playability_warning` column + `set_playability_warning(id, reason)`
  setter (deliberately does NOT bump `updated_at` — that feeds the "last sang" pill).
- **`routes.py`** — single-worker queue + daemon worker. After a file passes the tier-1 gate and
  is linked (`/rotation/link`), a background `check(path, renderers=(active,), depth="deep")` runs
  against `current_app.vlc.render_mode`; on failure it stamps the entry's `playability_warning`,
  on success clears any stale one. Best-effort — never affects the already-successful link;
  pure-audio files are skipped. One worker ⇒ one off-screen Xvfb render at a time.
- **`playability_render.py`** — `XvfbDisplay` now auto-picks a *free* display (`pick_free_display`
  probes sockets + lock files) instead of a hard-coded `:99`, so a tier-2 check and a manual batch
  sweep can't collide. Explicit displays still honoured.
- **Frontend (`static/app.js` + `style.css`)** — rotation rows with a `playability_warning` show a
  ⚠️ next to the song (reason on hover; click for a full toast). A tier-1 422 reject on
  link/upload now pops a prominent, auto-dismissing toast naming the reason, instead of only a
  fleeting log line.

**Tests:** `test_playability_tier2.py` (worker logic + enqueue + plumbing), `test_link_gate.py`
(enqueue-on-link / not-on-block), `test_playability_render.py` (free-display picker),
`test_rotation_store.py::TestPlayabilityWarning`. Full unit+integration suite green (1 expected
Xvfb skip). Frontend syntax-checked; visual verification deferred to on-device.

**Deploy notes (NOT yet deployed):** backend change → needs `kj-controller` restart (interrupts
playback); same `xvfb`+`Pillow` device deps as tier-1. Still-open follow-ups in the handoff:
tier-2 background concurrency is serialized (single worker) — if it's ever parallelised, the
free-display picker already covers Xvfb collisions; download-auto-link paths don't yet enqueue
tier-2 (only `/rotation/link` does).

## 2026-06-28 - Feature: Playability checker (verify render before play) — built + validated, NOT yet deployed

**Why:** On 2026-06-25 a queued file (`Mirah - Gone Sugaring`) "played" but showed a black
screen — a truncated download (`moov atom not found`). Audio-but-no-video failures are also
invisible in logs (the song finishes normally). New checker verifies a file actually *renders
video* before it can be linked/uploaded/downloaded.

**What (new modules in `kj-controller/`):** `frame_analysis.py`, `playability.py`,
`playability_render.py`, `playability_batch.py` (see ARCHITECTURE.md § Module Structure).
`PlayabilityChecker.check()` runs ffprobe integrity → ffmpeg decode → **off-screen Xvfb render
proof in VLC + mpv** (never touches the live `:0` display or `hw:0,0` audio) → verdict.
Supports CDG zips. A resumable batch tool produces a VLC-vs-mpv playability matrix.

**Gates (inline, tier-1):** `/rotation/link`, `/upload`, and `media.py` downloads now run a
fast integrity+decode check and **hard-block** unplayable files (422 / reject+delete). Tier-2
(async full render verification flagging linked entries) is now built — see the tier-2 entry above.

**Validated on NomadPC** against all 77 files from the 2026-06-25 show: caught the truncated +
an audio-only file; found and fixed a CDG false-positive (was capturing the black CD+G intro —
now seeks mid-file); confirmed **mpv can't render CD+G** (mpv-primary switch must keep CDG on
VLC). Timing: integrity ~0.15s, decode 2–21s, VLC render ~3.5–7s.

**Deploy notes (NOT yet deployed):** backend change → needs `kj-controller` restart (interrupts
playback). Requires **`xvfb`** (system pkg) + **`Pillow`** (venv) on the device — installed on
NomadPC, verify on NomadPi. Design/plan/findings/handoff in `docs/archive/2026-06-2*-playability-*`.

## 2026-06-25 - Feature: "time since last sang" on the rotation count pill (v0.39.0)

**Code (v0.39.0 — frontend takes effect on browser refresh after `git pull`; backend field needs deploy + restart to populate):**
- The rotation count pill showed how many songs each singer has sung tonight
  (`×4` / `NEW`) but not *how recently* — which matters as much when reordering
  to keep things fair. A `×4` who just sang is very different from a `×4` who
  hasn't had the mic in over an hour.
- The pill now appends a compact, dimmer "· <elapsed>" (e.g. `×4 · 1h15m`,
  `×1 · 22m`). `NEW` singers stay clean (nothing to show yet).
- Backend: a new `done_at` column is stamped only when an entry transitions to
  Done (and never touched by reorders/edits, unlike `updated_at`, so the time
  stays accurate after the rotation is shuffled). `rotation_store.get_last_sang_times()`
  returns minutes since each singer's most recent `done_at`, mirroring
  `get_songs_sung_counts` (done-only, case-insensitive, credits each member of
  a duet). `routes._add_last_sang()` attaches `last_sang_minutes` per entry via
  the single `_decorate_rotation_entries` helper. Multi-singer entries surface
  the longest wait. Elapsed time is computed server-side (device localtime) so
  there's no device-vs-browser timezone drift.
- **Until the service is restarted**, the backend serves the old code without
  `last_sang_minutes`; the frontend degrades gracefully (shows the count pill
  only, no time).

## 2026-06-12 - Fix: MAKE-request approval stuck pending + duplicate gen jobs (v0.38.1)

**Code (v0.38.1 — needs deploy + restart to take effect):**
- Bug: approving a "made for you" (MAKE) sing-request submitted a karaoke-gen job
  but left the request stuck `pending`, and re-clicking Approve spawned a
  **duplicate** gen job. Root cause: gen's `/api/audio-search/search?auto_download`
  creates its job *before* the flaky audio search; on a transient search failure
  (`404 no_results`, expired Dropbox creds) it returned 4xx/5xx, so kjbox's
  `approve_sing_request` make-branch raised *after* `add_entry` but *before*
  `mark_approved` → request stayed pending, orphan entry, no dedup.
- Fix: the make-branch now **always succeeds** — the singer is queued; if gen
  can't start the job the entry is left UNLINKED with a `"Being Made (!)"`
  status (KJ starts generation later via the rotation row's make button). The
  request is always marked approved, so re-clicking returns 409 — **no duplicate
  gen jobs**. (`kj-controller/routes.py`)

**Deploy steps (manual; kj-autodeploy is OFF):**
- `git pull` on NomadPC, then `sudo systemctl restart kj-controller` (backend
  change — interrupts active playback).

## 2026-06-11 - SMS: Telnyx 10DLC campaign + inbound webhook (delivery receipts + STOP)

**Telnyx account config (done via API, no deploy needed):**
- Created a `LOW_VOLUME` 10DLC campaign (`campaignId 4b30019e-b816-36a3-5727-0074e6af09bb`)
  against the verified "Nomad Karaoke" brand and set a $5/day messaging-profile
  spend cap. Number `+18038053750` will be assigned once the campaign is
  carrier-approved (~1-3 weeks). See `archive/2026-05-01-sms-notifications-design.md`.
- **Carrier hard-rejects unregistered sends** (`40010`) until then — no US delivery
  is possible, even self-tests.

**Code (v0.37.0 — needs deploy + restart to take effect):**
- New inbound webhook `POST /sing/telnyx/webhook` (`sing.py`), Ed25519
  signature-verified against `TELNYX_PUBLIC_KEY`. Handles delivery receipts
  (updates `sms_log.status` → delivered/delivery_failed) and inbound STOP/START
  (opt-out registry in `sms_store`). The KJ send path now refuses opted-out
  numbers (403).
- New dep: `cryptography` (already present transitively via pywebpush).

**Deploy steps (manual; kj-autodeploy is OFF):**
- `git pull` on NomadPC, then `sudo systemctl restart kj-controller` (interrupts playback).
- Point Telnyx at the webhook (only after deploy):
  `curl -X PATCH -H "Authorization: Bearer $TELNYX_API_KEY" -H "Content-Type: application/json" \`
  `-d '{"webhook_url":"https://sing.nomadkaraoke.com/telnyx/webhook"}' \`
  `https://api.telnyx.com/v2/messaging_profiles/40019e4e-d369-4bd2-b3bf-2ec80e0825f2`
- End-to-end webhook verification isn't possible until the 10DLC campaign is
  approved and real messages flow.

## 2026-06-11 - Overlay renderer v2: retire conky, single GTK transparent overlay

Replaced conky and the pygame-ce overlay engine with a single compositor-backed
**GTK3 + Cairo** overlay window (`desktop/overlay_engine.py` + `overlay_painters.py`
+ `rotation_source.py`). The window is RGBA (real per-pixel transparency),
always-on-top, click-through, and never takes focus — so it cannot hide or
de-stack the fullscreen VLC video (root cause of the recurring "video
backgrounded" incident, where the full-screen conky `dock` window rose above the
demoted fullscreen VLC). The rotation home screen is now the `rotation_list`
overlay type drawn over the desktop wallpaper; the `source='rotation'` ticker
composes its text directly from `/tmp/rotation_cache.json` (the push-based
`rotation_ticker_sync` is retired). A compositor guard refuses to map the window
if no compositor is running.

**Device deploy steps (manual; kj-autodeploy is OFF):**
- `git pull` on NomadPC
- disable the conky autostart (`~/.config/autostart/Conky.desktop`) and kill conky
- install the updated `overlay-display.service` (now GTK/X11; daemon-reload), restart it
- the desktop wallpaper (`/home/nomad/kjdata/wallpaper.jpg`) is unchanged and remains
  the between-songs background

kj-controller 0.35.1 -> 0.36.0.

## 2026-06-04 - Fix Scan-to-Sing QR overlay flicker

The Scan-to-Sing QR overlay flickered instead of displaying solidly whenever a
ticker overlay was also visible over video. The overlay engine's render loop
(`desktop/overlay_engine.py`) called `_restack_qr_above_ticker()` from
`update_visibility()` every frame (30 FPS); that helper destroys and recreates
each QR window to fix Z-order, so running it per-frame tore down and rebuilt the
QR window 30×/second. Fixed by only restacking when an overlay's visibility
actually changes that frame (config-change restacks are still handled by
`_reload_config()`). kj-controller 0.34.0 → 0.34.1.

## 2026-06-04 - Robust server-side rotation undo/redo

Fixes the 2026-05-28 incident where a KJ clicked **Undo** mid-show and lost
rotation history. The old undo was a per-browser snapshot stack that POSTed a
whole-rotation overwrite to `/rotation/restore`; it was blind to singer
self-submissions and other devices, survived a mid-show restart while going
stale, and reset every `created_at`. One click silently clobbered concurrent
changes. See `docs/archive/2026-06-04-server-side-undo-design.md`.

Undo/redo is now **server-side and shared across all KJ devices**:

- New `rotation_history` table + a monotonic `rotation_meta.rotation_rev`
  counter (bumped on every mutation). `RotationManager` checkpoints before each
  *meaningful* edit (add/edit/delete/move/status/paid/singer ops/link); noisy
  background tracking (download/gen status) is excluded.
- New `POST /rotation/undo` and `/rotation/redo` are **two-phase**: without
  `confirm` they return a preview diff (removed / added / changed) and apply
  nothing; with `confirm: true` they apply. The apply is **revision-guarded**
  (`expected_rev`) so a change between preview and confirm is rejected as
  `stale` and the KJ re-previews the real diff instead of applying a stale one.
- `restore_entries` now **preserves `created_at`** (no more timeline corruption)
  and, on undo, **preserves live file-link/download fields** so an unrelated
  undo never breaks a download that completed in the background.
- Archiving a night clears the undo history (session-scoped).
- `GET /rotation` now returns `rev` + `history` so the undo/redo buttons reflect
  the shared server state on every 2s poll. The legacy `/rotation/restore`
  snapshot path is retained only for Google-Sheet emergency recovery.

## 2026-06-02 - Fix: legacy Deflate64 CDG zips failed to play

Some older karaoke discs (e.g. "MP3+G Toolz .NET" authored zips like the `KST` Spanish collection) compress their `.cdg`/`.mp3` with **Deflate64** (compression method 9). Python's stdlib `zipfile` only supports STORED/DEFLATE, so `ZipPlayback.extract_and_get_mp3` raised an uncaught `NotImplementedError` and the `/play` request 500'd — the song silently failed to play while standard-deflate zips worked fine.

`zip_playback.py` now catches `NotImplementedError` from `extractall` and falls back to the system `unzip` binary (which handles Deflate64). Path-traversal validation still runs first via `zipfile.namelist()`; the unzip fallback returns `None` gracefully (with a logged error) if `unzip` is missing or exits non-zero. Bumped kj-controller to `0.33.1`.

## 2026-05-28 - Overlay system: rotation ticker + Scan-to-Sing preset

- Ticker overlays gained a `source: rotation` mode whose text is composed by the backend on every rotation mutation. New `prefix`, `count`, `separator`, `empty_text` config fields. The engine stays a dumb renderer of `config.text`.
- New `POST /overlays/presets/scan-to-sing` plus a "Scan to Sing" button in the overlay panel creates a small QR overlay (top-right, `follow_event_url=True`, `show_over_video=True`) ready for singers to scan.
- QR overlays gained `bg_opacity` (semi-transparent padding) and `corner_radius` (rounded card) for better appearance over video and ticker.
- Overlay engine restacks QR windows above any visible ticker by destroying+recreating the QR window after every reload / visibility change, so the QR reliably sits on top of an always-on-top ticker bar.
- Design + implementation plan: `docs/archive/2026-05-28-overlays-ticker-qr-design.md` and `docs/archive/2026-05-28-overlays-ticker-qr-plan.md`.

## 2026-05-28 - Feature: Simple KJ Mode (stand-in operator UI)

A toggle in the KJ controller's System section that shrinks both the singer SPA and the KJ UI to a "good enough" surface area for a novice stand-in. The singer side restricts requests to `local` / `divebar` / `kn` sources (no YouTube paste, no make-on-demand, no defer-to-KJ). The KJ side hides the right column (search panels, downloads, library browser), manual rotation entry, the overlay panel, and every System subsection except the Mode toggle itself. Designed for QR-only nights where the operator just approves → plays → marks done → announces.

**Persistent flag:** `kj_simple_mode` in `sing_meta` (default off). New `SingStore.is_simple_mode()` / `set_simple_mode()` mirror the existing `is_accepting_make_requests` pattern.

**API surface (no new routes):**
- `GET /rotation/requests/config` now returns `simple_mode`.
- `POST /rotation/requests/config` accepts `simple_mode`.
- `GET /status` carries `simple_mode` so the 2s heartbeat poll keeps the body class in lockstep with the server.
- `GET /sing/` template context includes `simple_mode` (forwarded as `data-simple-mode` on `#sing-root`).
- `GET /sing/search` response includes `simple_mode` so the singer SPA stays in sync mid-session.
- `POST /sing/submit` narrows the source allowlist to `{local, divebar, kn}` when the flag is on (returns 400 `simple_mode_disabled_source` otherwise) — defence-in-depth for stale singer PWAs.

**KJ UI (CSS-driven):** `app.js` sets `body.simple-mode` from each `/status` poll. A single CSS block in `style.css` hides panels, the rotation manual-add controls, the now-playing pitch buttons, and every `system-subsection:not(#kj-mode-section)`. A guidance banner above the rotation list reads "Simple Mode is ON · Approve incoming requests → tap a row to play → mark done → announce next singer."

**Singer SPA (vanilla JS):** Empty-state triage cards (paste YT / ask KJ / DIY-via-gen) are suppressed in favour of a single instructional message. Multi-version songs auto-expand to show the versions list directly (no `kj_pick` shortcut). Confirm-screen subtitle adapts. The submit-error handler shows a "Refresh the page" hint if a stale PWA hits the server's `simple_mode_disabled_source` 400.

**Tests:** 11 new automated tests (3 unit, 4 integration, 4 E2E). Manual smoke runbook added to `docs/TESTING.md` covering KJ-side toggle behaviour, singer SPA changes, server-side allowlist via curl, stale-PWA recovery copy, toggle isolation, and pre-existing pending requests.

**Spec:** [docs/archive/2026-05-22-simple-kj-mode-design.md](archive/2026-05-22-simple-kj-mode-design.md)
**Plan:** [docs/archive/2026-05-28-simple-kj-mode-plan.md](archive/2026-05-28-simple-kj-mode-plan.md)

## 2026-05-22 - Fix: Divebar GCS-mirror downloads use human-readable filenames

GCS-mirror divebar downloads were landing on disk as `divebar__divebar-{file_id}.mp4` — three enqueue paths dropped the artist/title metadata they already had. The smoking gun was `approve_sing_request` (sing-request approval), which hardcoded `title = f"divebar-{source_ref}.mp4"` despite `req.song_title` / `req.song_artist` being available on the request row.

**Backend changes:**
- `utils.build_divebar_filename(brand_code, artist, title)` — new pure helper. Returns `"WTF - Queen - Bohemian Rhapsody.mp4"` (or `"DB - …"` when brand_code is missing). Returns `None` when neither artist nor title is present, so callers can fall back to the old `divebar-{file_id}.mp4`.
- All three divebar enqueue sites in `routes.py` now call the helper with structured fields the call site already has:
  - `/divebar/download` (panel button) — accepts `{file_id, artist, title, brand_code}`.
  - `/rotation/download-and-link` (divebar branch) — same payload shape, replacing the previous client-supplied `filename`. Queue item also now carries `divebar_file_id`. YouTube branch unchanged.
  - `approve_sing_request` (divebar branch) — uses `req.song_artist` / `req.song_title`, and `brand_code` from `source_meta` when available (kj_pick path).

**UI changes:**
- `static/app.js` — Divebar search panel "Download" button (`downloadDivebarTrack`) and rotation-search divebar result now send `{file_id, artist, title, brand_code}` instead of a pre-built `filename`. Server is the single source of truth.

**One-off cleanup (live device):** Five existing `divebar__divebar-*.mp4` files on nomadpc renamed to `divebar__DB - <artist> - <title>.mp4`, with matching updates to `rotation_entries.file_path` and `rotation_archive.file_path`. Rotation DB backed up to `~/kjdata/rotation.db.bak-divebar-rename-20260522`.

**Test changes:**
- 8 unit tests for `build_divebar_filename` (`tests/unit/test_utils.py::test_build_divebar_filename_*`).
- 3 integration tests for `/divebar/download` (`tests/integration/test_routes.py::TestDivebarDownloadFilename`).
- 3 integration tests for `/rotation/download-and-link` divebar branch (`tests/integration/test_download_link_routes.py::TestDownloadAndLinkDivebarFilename`).
- 2 integration tests for sing-request approval (`tests/integration/test_sing_admin_routes.py::TestApprove::test_approve_divebar_*`).

**Spec / plan:** `docs/archive/2026-05-22-divebar-filename-design.md`, `docs/archive/2026-05-22-divebar-filename-plan.md`.

## 2026-05-22 - Feature: Brand-priority ranking for kj_pick approval + rotation search

Surfaces the KJ's in-head version-quality rules ("community always beats commercial; CC > LC > FBK …") in the two places where version selection happens. Backend now annotates every karaoke version with a `priority_rank` integer; frontend reads it to drive the new UX. Data-informed: alias map and unlisted-brand defaults seeded from analysis of 104 approved requests + 10 diverse song searches on the live show 2026-05-22.

**New module `kj-controller/version_priority.py`:**
- Canonical brand registry with two ordered lists (community / commercial), each entry has `(canonical_code, aliases, display_name)`. Defaults include the KJ-stated top brands (CC, LC, FBK, BELLY, NOMAD, FAKEY, PMK, OBSK for community; KV, SC, SBI, SF, CB, ZM for commercial) plus high-frequency unlisted brands (SDK, DBK; VS, SK, MR, PT, EK) appended at the end so they outrank truly unknown brands.
- Aliases collapse cross-source naming inconsistencies: `LEMMY`/`LC`/`Lemmy Caution` → LC; `KVD`/`KCD`/`Karaoke Cloud Digitrax`/`Karafun` → KV; `ZOOM` → ZM; `CCK`/`CCX`/`CC Karaoke X` → CC.
- `resolve_brand(...)` accepts disc_id, filename, brand_code, brand_name, is_community and returns `(canonical, classification)`. Local disc_id parsed by alpha-prefix regex; YouTube-download filename pattern `VIDEOID__BrandName__rest.ext` recognized so OBSK/SK YouTube rips classify correctly.
- `rank_version(version, cfg)` returns a sortable int with tier-based gaps (community 0–999, unrecognized community 1000s, commercial 2000s, unrecognized commercial 3000s, unknown 4000s); source tiebreaker `local < divebar < youtube` within the same brand slot.
- Config overrides via two new keys: `kn_priority_community` + `kn_priority_commercial` (lists of canonical codes). Legacy single `kn_preferred_brands` field is ignored (left untouched for rollback safety).

**Backend wiring (`routes.py`):**
- `_group_search_results` annotates + sorts versions in the kj_pick snapshot.
- `unified_search` flat-return path annotates local results + KN tracks.
- `/karaoke-nerds/search` annotates + sorts per-song tracks.
- `/karaoke-nerds/config` rewritten: GET returns `{priority_community, priority_commercial, aliases}`, POST validates canonicals and rejects unknown codes with a 400 listing valid options.

**Frontend (`static/app.js` + `templates/index.html` + `static/style.css`):**
- kj_pick approval card renders a hero card for the best version with prominent green CTA + collapsed `<details>` for alternates (auto-open if every option is tier-unknown). Legacy 4-bucket sort retained as fallback for pre-deploy snapshots.
- Rotation Add/Link dropdown does a global priority sort across local + KN results, emits section headers when class changes (⭐ Best — CC (community), ── Community ──, ── Commercial ──, ── Unknown ──), highlights top community rows with a gold left-border + ⭐ icon + "Best" pill on row 0. Default-selects row 0 so Enter picks the best.
- KN search panel reads `priority_rank` from backend; legacy `sortKNTracks` and `knPreferredBrands` removed.
- KN prefs settings panel grows from one input to two textareas (community + commercial) with alias hints + Reset to defaults button.
- New CSS for `.pr-version-hero`, `.pr-picker-alternates`, `.rs-best-pill`, `.rs-top-star`, `.kn-section-header`, `.kn-prefs-textarea`.

**Tests:** 53 new unit tests in `test_version_priority.py` covering alias resolution, disc_id parsing, YT filename parsing, tier ranges, priority order, source tiebreaker, config override, is_community semantics. New `test_karaoke_nerds_config.py` covers the two-list endpoint. `test_search_grouping.py` and `test_rotation_search.py` extended with annotation assertions. Existing integration test for `/karaoke-nerds/config` updated for the new shape. Total: 1673 backend tests pass.

**Out of scope (separate PRs):**
- Tracking `original_source_type` on `sing_requests` so kj_pick approval history is preserved (currently the source_type gets overwritten on approve).
- Auto-approving kj_pick on the singer side when confidence is high.
- Brand badges on the rotation table itself.

Design spec: `docs/archive/2026-05-22-choose-best-version-design.md`. Implementation plan: `docs/archive/2026-05-22-choose-best-version-plan.md`.

## 2026-05-21 - Feature: Active-download source visibility (GCS / Drive / YouTube)

The "DOWNLOADING" prep badge previously only hinted at source via colour (orange=youtube, green=other), so the KJ couldn't tell whether an active divebar download was hitting the fast GCS community mirror or falling back to slow Google Drive. Both surfaces now show the source explicitly.

**Backend changes:**
- `divebar.classify_download_url(url)` — new helper. Returns `'gcs'` for `storage.googleapis.com` (or `*.storage.googleapis.com`), `'drive'` for `drive.google.com` / `drive.usercontent.google.com` / `*.googleusercontent.com`, else `None`.
- All three divebar enqueue sites stamp `source_detail` on the queue item: `/download` (divebar), `/download-and-link` (divebar), `approve_sing_request` (divebar branch).
- `/status` `rotation_downloads` map now includes `source` + `source_detail` per active download (alongside the existing `status` / `progress` / `file_path`). The UI uses the live in-flight snapshot rather than only the persisted `download_source` field.

**UI changes:**
- `static/app.js` — `downloadSourceBadge(item)` maps (source, source_detail) to a label + class. `renderDownloadQueue` prepends a coloured pill before the spinner: `GCS` (green), `DRIVE` (amber), `YT` (red), `DIVEBAR` (blue, fallback for old/unknown). Rotation prep-badge reads `lastRotationDownloads[id].source_detail` and renders `GCS DL` / `DRIVE DL` / `YT DL` instead of plain `DOWNLOADING`. Pre-classification entries fall back to the original label.
- `static/style.css` — new `.dl-source-*` and `.prep-downloading-{gcs,drive}` rules.
- Inline fix: `escapeHtml` on URL + label in the download-queue HTML template (singers' pasted YouTube URLs reach this code path).

**Test changes:**
- 8 unit tests in `tests/test_divebar.py::TestClassifyDownloadUrl` covering every host variant (path-style GCS, virtual-host GCS, Drive, usercontent, googleusercontent, unknown, empty, malformed).
- 2 integration tests in `test_download_link_routes.py` round-trip the `/rotation/download-and-link` divebar path with mocked GCS and Drive URLs, asserting the queue item's `source_detail`.
- 1 integration test in `test_routes.py` asserts the `/status` `rotation_downloads` payload carries `source` + `source_detail` for in-flight items.

## 2026-05-21 - Feature: YouTube-request preview + approve-link-later + rotation file-paths toggle

Three additions that close the loop on singer-pasted YouTube URLs not always being karaoke versions. (1) The KJ admin pending-request card now shows a thumbnail + clickable "▶ Watch on YouTube" link (singer-pasted URL is sanitised — `http(s)` only; `javascript:`/`data:` get a manual-review warning). (2) For `source_type=youtube` only, a second "Approve, link later" button creates the rotation entry **without** queuing a download — the KJ then uses the existing rotation 🔗 button to attach a proper file. (3) New "📁 Paths" toggle in the Rotation header reveals each entry's filename (full path on hover); unlinked entries flagged in amber so the KJ can scan for ones that still need relinking. Toggle state persists in `localStorage`.

**Backend changes:**
- `approve_sing_request(app, req, skip_download=False)` — new kwarg. When `True` for `youtube|kn|divebar`, creates the rotation entry via `rotation.add_entry(...)` with no `file_path` and skips the download queue. Default `False` preserves existing behaviour (auto-approve callsite unchanged).
- `POST /rotation/requests/<id>/approve` — accepts `{skip_download: true}` in JSON body and threads it through. Unknown body fields ignored.

**UI changes:**
- `static/app.js` — `SingRequests.renderYouTubePreview(url)` renders the thumbnail (`i.ytimg.com/vi/{id}/default.jpg`) + link block for `source_type=youtube` rows; `extractYouTubeId` reused from existing helper. `approve(id, opts)` signature now takes an options object (`{versionIndex, skipDownload}`) to keep the signature extensible. YouTube rows get a two-button approve area; other source types unchanged. New `toggleRotationFilePaths()` + persisted state, with file-path elements always rendered (CSS-toggled via `.show-file-paths` class on `#rotation-list`).
- `static/style.css` — `.pr-youtube-preview` (full-width wrap inside the flex pending-req-row), `.pr-actions .btn-approve-skip`, `.rotation-file-path` (hidden by default; flex-basis 100% when shown), `.rotation-paths-btn` + active state.
- `templates/index.html` — new "📁 Paths" button in `.rotation-header-btns` between Refresh and `+ Add`.

**Test changes:**
- `test_youtube_request_exposes_url_for_kj_preview` — regression guard that `/rotation/requests` returns `source_ref` for `source_type=youtube` requests (the UI's data dependency for the preview block).
- `test_approve_youtube_skip_download_creates_unlinked_entry` — verifies `skip_download=true` on a youtube request: download worker never invoked, queue stays empty, rotation entry has `file_path is None` and `download_status is None` (so the existing 🔗 link button auto-appears).

## 2026-05-15 - Feature: Singer duet partners + multi-song done screen

Two papercuts in the singer UI fixed. (1) Singers can attach up to 3 duet partners (name + optional phone) on the confirm screen — partners surface in the KJ admin approval card with `sms:` links, then ride through `approve_sing_request` into `rotation_entries.singers_json` (joined `"Alice & Sarah & Mike"` in the legacy `singer` column). (2) The post-submit "done" screen lists every song the singer has submitted this event with live status, and a "+ Request another song" button that preserves identity. See [design](archive/2026-05-15-singer-duets-and-multi-song-design.md) and [plan](archive/2026-05-15-singer-duets-and-multi-song-plan.md).

**Backend changes:**
- `sing_requests.additional_singers TEXT NULL` — new column, additive idempotent ALTER, JSON array of `{name, phone}`.
- `POST /sing/submit` — validates `additional_singers` (max 3, name required, phone optional).
- `approve_sing_request` — passes `singers=[primary, …partner_names]` to `rotation.add_entry(...)` in all source-type branches.
- `GET /sing/my-requests?ids=…` — new endpoint, multi-id status feed (max 20 ids), returns `{now_playing, requests:[{request, estimate?}]}`. Filters foreign-token rows for cross-event safety.

**UI changes:**
- `static-sing/sing.js` — partners section on `renderConfirm`, new multi-song `renderDone` + `pollMyRequests` (15s tick), "+ Request another song" button, rules-footer copy, localStorage `sing_my_request_ids` scoped per token, test bridge globals (`window.__sing_state` / `__sing_render`).
- `static/app.js` — duet-partners block on the admin approval card, partner phones rendered as `sms:` links.

**Test changes:**
- 5 new unit tests covering `additional_singers` round-trip + sentinel-preserve behaviour on `update_request`.
- 14 new integration tests across `/sing/submit` validation, `/sing/my-requests`, and `approve_sing_request` (local + youtube duet paths, solo-unchanged, all-blank-names defensive, auto-approve+duet, admin list endpoint exposes partners).
- 6 new e2e tests (Playwright) covering the confirm-screen partners section, partner-row removal, multi-song done screen, and "Request another song" button.

## 2026-04-27 - Feature: Singer full-rotation view on landing page

Singers visiting `sing.nomadkaraoke.com/?t=<token>` now see a "See full rotation (N singers)" expander between the now-playing widget and the "Request a song" CTA. On expand, the body shows every active rotation entry with position, first name, song/artist, and a rough wait estimate (`on now` / `up next` / `~low–high min`), preceded by a caveat that order can change (new singers get bumped, paid spots jump, times are rough).

Decision-useful for the QR-scanning visitor's first question — *"how long is the line?"* — without forcing them to submit a request to find out. See [design](archive/2026-04-27-singer-rotation-view-design.md) and [plan](archive/2026-04-27-singer-rotation-view-plan.md).

**Backend changes:**
- `wait_estimate.compute_all_estimates(entries, cfg)` — new helper that computes cumulative estimates for every active entry in one pass, asserting parity with `compute_estimate` for any single target.
- `GET /sing/rotation` — new token-gated route returning `{entries: [...], spread_source}`. Each entry has `position`, `first_name`, `song_artist`, `status`, `now_singing`, `expected_s`, `range_low_s`, `range_high_s`. Done/left entries filtered out.

**UI changes:**
- `static-sing/sing.js` — `renderRotationExpander()` rendered inside `renderLanding()`. Lazy-fetches on first expand, caches for 30s on `state.rotationCache` so back-from-search renders instantly. No live polling — singers wanting live updates submit and get the done-screen status flow.
- `static-sing/sing.css` — `.rotation-expander` + grid-row layout with mobile breakpoint at 380px.

**Test changes:**
- `tests/unit/test_wait_estimate.py` — 10 new cases for `compute_all_estimates` including a parity test against `compute_estimate`.
- `tests/integration/test_sing_rotation_route.py` — new file, 7 cases for the new endpoint.
- `tests/integration/test_host_guard.py::test_rotation_blocked` — updated to expect 403 (token-gated singer endpoint) instead of 404 on the public host. Same security guarantee — admin data does not leak.

**Modified files:**
- `kj-controller/wait_estimate.py`, `kj-controller/sing.py`
- `kj-controller/static-sing/sing.js`, `kj-controller/static-sing/sing.css`
- `kj-controller/pyproject.toml` — `0.27.0` → `0.28.0`.

## 2026-04-23 - Feature: Song selection UX — empty-state triage for punks (Phase C)

Final phase of the song-selection-ux overhaul (see [master plan](archive/2026-04-23-song-selection-ux-master-plan.md), [phase C design](archive/2026-04-23-song-selection-phase-c-design.md)).

When a punk searches for their niche local band's song and gets zero hits, the singer UI used to show two tiny `<details>` fallbacks buried at the bottom. Phase C replaces that with a deliberate three-card triage:

1. **Paste a YouTube link** — fastest, quality varies.
2. **Ask the KJ to make it tonight** — free, 20 min to 1 hour, may be declined. *Only shown when the KJ has enabled the toggle.*
3. **Make it yourself on gen.nomadkaraoke.com** — ~5 min if you do the lyrics review. Has an inline "How it works" explainer with the full 6-step recipe.

Order is ascending singer-effort. The singer picks based on how much work they're willing to do; the KJ loses no agency (they still review + approve).

**New KJ toggle: "Accept 'make it' requests tonight"** — stored as `sing_accept_make_requests` in `rotation_meta` (default on). KJ flips it off when they're too busy for same-night lyrics reviews.

**Backend changes:**
- `SingStore.is_accepting_make_requests()` / `.set_accepting_make_requests()`.
- `GET /rotation/requests/config` exposes `accept_make_requests` (bool).
- `POST /rotation/requests/config` accepts `accept_make_requests` updates (partial-POST preserved; other flags untouched).
- `GET /sing/search` response carries `make_requests_enabled` alongside `songs[]` so the singer UI can show/hide card 2 without a second round-trip.
- `GET /sing/` landing template forwards the flag on `#sing-root` dataset so the UI has it before the first search.
- `POST /sing/submit` with `source_type=make` returns 400 `make_requests_disabled` when the flag is off — defence-in-depth against stale clients that cached `sing.js` from before the toggle flipped.

**UI changes:**
- Singer side (`static-sing/sing.js`): new `renderEmptyStateTriage()` renders the three cards when `songs.length === 0` and query length ≥ 3. Card 2 conditionally rendered from `state.makeRequestsEnabled` (updated on every `/sing/search` response). The always-visible bottom `<details>` fallbacks for "Paste a YouTube link" / "Ask the KJ to make this one" are retired — their functionality moves into the triage cards.
- Card 2 submit goes through a `confirm()` with the time-cost caveat ("this can take 20 min to 1 hour, or may not be possible tonight. Sure?").
- Card 3's "Open gen.nomadkaraoke.com" is a standard `<a target="_blank" rel="noopener">` — no backend, no tracking.
- Admin side (`static/app.js`, `templates/index.html`): Requests settings modal gains a "Accept 'make it' requests tonight" checkbox in the same style as the existing auto-approve toggle. `toggleSingAcceptMake` wires it to `POST /rotation/requests/config`.

**Codebase audit confirmed:** a gen-published YouTube URL pasted into card 1 flows through the existing `source_type=youtube` path with no special handling — yt-dlp treats it like any other YouTube URL. Zero backend changes needed for the DIY path.

**Modified files:**
- `kj-controller/sing_store.py`, `kj-controller/sing.py`, `kj-controller/routes.py`
- `kj-controller/static-sing/sing.js`, `kj-controller/static-sing/sing.css`
- `kj-controller/static/app.js`, `kj-controller/templates/index.html`, `kj-controller/templates/sing.html`
- Tests: `tests/unit/test_sing_store.py` (3 new cases), `tests/integration/test_sing_admin_routes.py` (3 new cases in TestConfig), `tests/integration/test_sing_public_routes.py` (3 new cases across search + submit), `tests/integration/test_sing_make_request_disable_e2e.py` (new, 2 cases).
- `kj-controller/pyproject.toml` — `0.26.0` → `0.27.0`.

**Manual ops steps required (post-deploy):** none. Frontend + backend changes land together; restart kj-controller as normal. The default for `sing_accept_make_requests` is `"1"` (on) so existing events behave identically to before until the KJ flips the new toggle.

## 2026-04-23 - Feature: Song selection UX — per-version expander for nerds (Phase B)

Builds on Phase A's one-tile-per-song grouping. A nerd who wants to pick a specific version now taps "N versions available →" on any multi-version tile and gets an inline expander listing every candidate categorized by source, with the metadata the codebase actually has — brand, format, quality (where known), filepath for local/divebar. A first-time expanded singer sees a one-time "Commercial vs Community" explainer that dismisses permanently.

**Phase B design:** [archive/2026-04-23-song-selection-phase-b-design.md](archive/2026-04-23-song-selection-phase-b-design.md).

**UX:**
- Grouped-result card now uses a column layout: title + artist + "In our library" badge + big primary "Let the KJ pick the best version →" CTA, then a secondary "N versions available →" toggle. Tapping the toggle expands inline (no modal, no navigation).
- Expander sections in fixed order, empties omitted:
  - **In our library** — `source: "local"` → brand+format, filename, expandable full path.
  - **Community karaoke (in our library)** — `source: "kn"` with divebar.file_id → brand + divebar format/quality/size, expandable drive_path.
  - **Online only (download needed)** — `source: "kn"`, non-community, no divebar → brand + "Commercial · YouTube".
  - **Community (AI vocal removal)** — `source: "kn"`, community, no divebar → brand + "Community · YouTube".
- Each version card has its own "Pick this version →" button. Submission is **not** `kj_pick`; it's a direct `local` / `divebar` / `kn` request with the chosen version baked in, so auto-approve still works and the admin sees a normal one-tap Approve.
- Long filepaths (local.path, divebar.drive_path) live inside a `<details>` block so they're hidden by default ("show full path" chevron) and expand in a mono-font line-break block when the singer taps.
- Primary "Let the KJ pick" CTA continues to work after interacting with the expander. Re-tapping the toggle re-collapses.

**Commercial vs Community explainer:**
- Soft info callout above the version list on first expand. Two bullets (commercial = pro track, cover band, classic; community = original recording, AI vocal removal).
- Dismissed with "Got it" — `localStorage['sing_rules_commercial_community_seen'] = "1"` persists across tabs and reloads. Private browsing (where localStorage throws) silently falls back to "reshow every visit".

**Architectural notes:**
- All changes are client-side — backend contract is unchanged since Phase A already snapshots `versions[]` into `/sing/search`.
- Pure-rendering helpers added inside `renderSearch` closure (not extracted to a module — sing.js is 1108 LOC vs the "split at 1000 LOC" guidance, but the closure state coupling argues for keeping it inline this PR; extraction is a follow-up).
- `_humanFileSize`, `_versionSection`, `_ccExplainerSeen`, `_markCcExplainerSeen` hoisted to module scope as pure utilities.

**Modified files:**
- `kj-controller/static-sing/sing.js` — `renderVersionsExpander`, `renderVersionRow`, `pickSpecificVersion`, `toggleExpanded`, `dismissCcExplainer`. renderResults now emits a div-not-button with primary CTA + toggle + optional expander.
- `kj-controller/static-sing/sing.css` — `.sing-versions-toggle`, `.sing-version-expander`, `.sing-version-section`, `.sing-version-card`, `.sing-version-path`, `.sing-cc-explainer` styles. Rewrote `.result-row.grouped` to flex-column so the expander flows below.

**Version:** `0.25.0` → `0.26.0` (minor — new visible singer UX, no API break).

**Manual ops steps required (post-deploy):** none. Frontend-only; auto-deploy picks it up on next browser refresh.

**Not yet shipped (final phase):**
- Phase C: empty-state triage when search returns nothing (YouTube link, ask KJ to make, DIY-via-gen.nomadkaraoke.com). Design: [phase-c-design.md](archive/2026-04-23-song-selection-phase-c-design.md).

## 2026-04-23 - Feature: Song selection UX — grouped search + KJ-picks-version (Phase A)

The "Pick your song" page now shows **one tile per unique song** instead of N tiles per N versions. The common-case singer — who wants "Bohemian Rhapsody" and doesn't care whether it's SoundChoice SC6523 or Karaoke Version's cover — taps once and submits a `kj_pick` request. The KJ sees the full candidate snapshot on the admin side and picks the best-quality version in one tap. Phase A of the three-phase song-selection-ux overhaul (see [master plan](archive/2026-04-23-song-selection-ux-master-plan.md)).

**Data shape changes:**
- `GET /sing/search` response now returns `{songs: [{key, artist, title, version_count, in_library, has_community_only, versions: [...]}]}`. The old flat `{local, karaoke_nerds}` keys are gone. `unified_search()` in `routes.py` gained a `grouped` kwarg; admin-side search callers still get the flat shape (kwarg default).
- Grouping is exact-match on a normalized `(artist, title)` key — `_normalize_song_key` strips "feat." / "ft.", parenthetical suffixes, apostrophes, punctuation, and collapses whitespace. No fuzzy matching; "Don't Stop Believin'" and "Dont Stop Believin" will still render as two tiles until we revisit.
- Each group's `versions[]` carries the full unchanged local / KN track objects (for KN: `{source:"kn", kn:{...}}`) so the admin picker can render richly from the snapshot — no re-query needed at approval time.

**New source_type: `kj_pick`:**
- `_ALLOWED_SOURCES` in `sing.py` gains `"kj_pick"`. A `kj_pick` submit stores the `versions[]` snapshot in `source_meta` verbatim (JSON TEXT column). `_validate_kj_pick_payload` rejects empty arrays + snapshots >50 versions.
- **Auto-approve is skipped for `kj_pick`** — the whole point is to defer binding to the KJ, so bypassing review would leave the rotation entry with no file attached. All other source types continue to auto-approve as before.

**Approval flow:**
- `POST /rotation/requests/<id>/approve` now accepts `{version_index: N}` in the JSON body. For `kj_pick` requests it's required — `_pick_version_from_kj_pick` in `routes.py` translates the picked version into concrete `source_type` / `source_ref` / `source_meta` fields (local path / divebar file_id / YouTube URL), writes them back via new `SingStore.update_request_source`, then hands off to the existing `approve_sing_request` dispatch.
- Post-approval the `sing_requests` row reflects what actually played (local / divebar / youtube) — the transient `kj_pick` placeholder is gone. Important for audit trails and the "now playing" history view.
- Missing / out-of-range index returns 400 and leaves the row pending so the admin can retry. On non-`kj_pick` requests `version_index` is ignored (backwards-compat).

**UI:**
- Singer side (`static-sing/sing.js`): `renderSearch()` rewritten to consume `results.songs` and produce one card per group with a "Let the KJ pick the best version →" CTA. Single-version groups short-circuit to today's per-version flow ("Add to queue" CTA, no `kj_pick` submission). "N versions available →" hint is present but inert — Phase B wires the real expander to it.
- Admin side (`static/app.js`): pending `kj_pick` rows grow a picker below the singer summary, one mini-card per candidate (`📁 Local file` / `💿 Divebar mirror` / `🎤 Community` / `📺 YouTube`). Candidates ranked locals first, then KN+divebar, then KN community, then KN YouTube-only. Each card has its own "Approve with this →" button that passes `version_index`.

**Modified files:**
- `kj-controller/routes.py` — `_normalize_song_key`, `_group_search_results`, `unified_search(grouped=True)` path, `_pick_version_from_kj_pick`, `approve_sing_request_route` kj_pick branch. Top-level `import json`.
- `kj-controller/sing.py` — `kj_pick` in `_ALLOWED_SOURCES`, `_validate_kj_pick_payload`, `/sing/submit` validation + auto-approve skip.
- `kj-controller/sing_store.py` — new `update_request_source()` method.
- `kj-controller/static-sing/sing.js` — grouped rendering + `pickKjChoice` + `pickSingleVersion`.
- `kj-controller/static-sing/sing.css` — `.result-row.grouped` grid layout.
- `kj-controller/static/app.js` — inline version picker for `kj_pick` rows + `approve(id, versionIndex)`.
- `kj-controller/static/style.css` — `.pr-picker` + `.pr-version` styles, amber `.pr-badge.pr-kj_pick`.
- Tests: `tests/unit/test_search_grouping.py` (29 cases), `tests/integration/test_sing_public_routes.py::TestSearch` (5 new), `tests/integration/test_sing_kj_pick.py` (23 cases), `tests/unit/test_sing_store.py::TestUpdateAndStatus` (3 new), `tests/integration/test_sing_admin_routes.py::TestApproveKjPick` (6 cases), `tests/integration/test_sing_kj_pick_e2e.py` (3 cases).

**Version:** `0.24.0` → `0.25.0` (minor — new response shape, new source_type).

**Manual ops steps required (post-deploy):** none. Frontend + backend changes land together; restart kj-controller as normal. No schema migration needed — `source_meta` JSON column already exists from sub-project #1.

**Not yet shipped (follow-ups):**
- Phase B: per-group version expander on the singer side, showing metadata (brand, format, filepath) + commercial-vs-community explainer. Design: [phase-b-design.md](archive/2026-04-23-song-selection-phase-b-design.md).
- Phase C: empty-state triage (YouTube / make-request / DIY-via-gen.nomadkaraoke.com). Design: [phase-c-design.md](archive/2026-04-23-song-selection-phase-c-design.md).

## 2026-04-22 - UX tweaks: 4-digit event codes, `/sing/` path hidden, rules inlined

Follow-up iteration on the singer UI that shipped earlier today. Three visible changes, one structural one.

**Event token is now a 4-digit numeric code.** Previously a 16-char `secrets.token_urlsafe` string — too long to read off the venue screen and awkward to type. Now a zero-padded `0000–9999` code generated via `secrets.randbelow`. `regenerate_token()` refuses to return the same code twice in a row. The 10 000-combo space is protected by a new per-IP rate limit (10 attempts per 5 min) on the code-validation endpoint.

**Public host serves the singer UI at the ROOT** — no more `/sing/` segment for singers to type. `sing.nomadkaraoke.com/?t=4321` now works. A tiny WSGI middleware (`install_public_host_rewriter` in `sing.py`) prepends `/sing` to the PATH_INFO on the public host so the blueprint stays mounted at `/sing/` internally while the admin host (`nomadpc.local`, `kjbox.nomadkaraoke.com`) keeps the KJ controller UI at `/`. Installed from both `create_app()` and `start_app()` — the duplication code-smell is still there, tracked as a follow-up.

**No-token visitors get a code-entry form.** Typing `sing.nomadkaraoke.com` into a browser now shows a 4-digit numeric input (autocomplete="one-time-code" so iOS / Android keyboards surface the code-entry UX) that auto-submits on the 4th digit, validates via new `POST /sing/validate`, and redirects to `/?t=XXXX`. The old "Requests aren't open right now" page is reserved for when the KJ has actually paused requests (`is_enabled() is False`).

**House rules are inlined on every page.** The separate `/sing/rules` route and `templates/sing_rules.html` are gone. Instead, `renderRulesFooter()` in `sing.js` populates a persistent `<div id="sing-rules-footer">` present in every template branch (closed / code_entry / main SPA). Short bullets are always visible; a `<details>` "Read the full rules" expands the long copy.

**Breaking changes** (all shipped an hour ago — no deployed clients yet):
- `sing_store.regenerate_token()` now emits 4 digits, not 16 URL-safe chars. `TOKEN_BYTES` constant renamed to `TOKEN_DIGITS`.
- `get_event_url(cfg, token, scope="public")` returns `{base}/?t=TOK` (no `/sing/`). `scope="local"` still returns `{base}/sing/?t=TOK` because the admin device serves its KJ controller UI at `/`.
- `GET /sing/` with no/invalid token no longer returns 403 — it returns 200 (missing token) or 400 (bad token) with a code-entry form.
- `/sing/rules` route removed; `sing_rules.html` deleted.
- Manifest `start_url` is host-aware: `/` on the public host, `/sing/` on the admin host.
- Service worker registration reads `window.location.pathname` to decide between `/sw.js` (scope `/`) and `/sing/sw.js` (scope `/sing/`).

**New endpoint:**
- `POST /sing/validate` — rate-limited (10/IP/5min) token-verify endpoint backing the code-entry form. Returns `{ok: true}` on match, 400 on miss, 429 when throttled.

**Modified files:**
- `kj-controller/sing_store.py` — token generator
- `kj-controller/sing.py` — new `/validate`, rewritten `landing()`, `get_event_url`, `manifest()`, `install_public_host_rewriter`; split validate rate-limit bucket
- `kj-controller/app.py` — wires `install_public_host_rewriter` in both `create_app()` and `start_app()`
- `kj-controller/templates/sing.html` — three-way branch (closed / code_entry / main)
- `kj-controller/static-sing/sing.js` — `BASE` detection, `initCodeEntry()`, `renderRulesFooter()`, removed inline-rules `<details>` and identity-screen house-rules link
- `kj-controller/static-sing/sing.css` — `.sing-enter-code` + `.rules-footer` styles, removed `.rules-inline` + `.sing-rules` + `.sing-footer-links`
- Tests: `test_sing_store.py` asserts 4-digit format; `test_sing_public_routes.py` new `TestValidateCode` class + rewritten `TestLanding`; `test_host_guard.py` new `TestPublicHostRootRewrite` class

**Manual ops steps required (post-deploy):** none. Frontend-only + Python route changes; restart kj-controller as normal. The in-flight event token (if any) is no longer in the expected 4-digit format but will keep working until the KJ rotates it via the admin UI — there's no live event right now and nobody has used yesterday's deployment yet, so no singer impact.

## 2026-04-22 - Feature: Singer expectations UI (push + wait estimates + rules page, sub-project 4/4)

Singers who scan the QR now get honest wait-time estimates, a rules page, a "what's playing now" widget, an offline banner, and — on Android + desktop Chrome + iOS-installed-as-PWA — Web Push notifications when they're "up in 2", "up next", and "now singing". Approve/reject decisions also push. The held-tab polling flow shipped in sub-project #1 remains the universal fallback — push is additive, not a replacement.

See the design + plan docs:
- [2026-04-22-singer-expectations-design.md](archive/2026-04-22-singer-expectations-design.md)
- [2026-04-22-singer-expectations-plan.md](archive/2026-04-22-singer-expectations-plan.md)

**New modules:**
- `kj-controller/push_dispatcher.py` — `PushDispatcher` class (subscription scan, ladder-step decision, dedup via `last_sent_state`, 500ms debounce, 2-worker send pool) + pure helpers `decide_ladder_step`, `next_entry_for_phone`, `render_payload`.
- `kj-controller/wait_estimate.py` — pure function `compute_estimate(entries, target_id, cfg)` returning position + honest range derived from tonight's sung-entry mean ± stdev (with a configurable fallback spread when <3 done entries).
- `kj-controller/static-sing/sw.js` — service worker handling `push` + `notificationclick`. Shell cache for offline render. `skipWaiting` + `clients.claim` for fast rollout.
- `kj-controller/templates/sing_rules.html` — standalone rules page template, public (no token gate), reuses the 5 rules from `desktop/rotation_rules_printable.html`.

**New endpoints:**
- Public: `GET /sing/now`, `GET /sing/rules`, `GET /sing/manifest.json` (dynamic — token-aware `start_url`), `GET /sing/sw.js` (served from `/sing/` for correct SW scope).
- Push: `POST /sing/push/subscribe`, `POST /sing/push/unsubscribe` (token-gated).

**Response shape change:**
- `GET /sing/status/<id>` now returns `estimate` and `now_playing` sub-objects. Legacy top-level `position`, `estimated_wait_s`, `queue` keys kept for the client rollout window.

**New DB table:**
- `sing_push_subscriptions` in `rotation.db` — (token, endpoint) unique, carries `last_sent_state` JSON for dedup, soft-disabled by 404/410 response from FCM.

**New config keys** (all defaulted in `config.py`):
- `sing_estimate_transition_s` (30), `sing_estimate_default_song_s` (240), `sing_estimate_min_spread_s` (120)
- `vapid_public_key`, `vapid_private_key`, `vapid_subject` — auto-generated on first boot by `_bootstrap_vapid_keys` in `app.py` and persisted to `config.json` (gitignored).

**Integration hooks:**
- `RotationManager._after_mutation()` now notifies `self.push_dispatcher` (debounced 500ms). No-op when the dispatcher isn't wired.
- `/rotation/requests/<id>/approve` and `/reject` fire `notify_request_decision(...)` for immediate singer feedback.
- `/rotation/requests/config` token regeneration calls `cleanup_stale_push_subscriptions` to garbage-collect subs on other tokens older than 7 days.

**Frontend additions (sing.js):**
- "What's playing now" widget polls `/sing/now` every 15s on landing; confirmation page consumes the `now_playing` sub-object from `/sing/status` polls.
- Offline banner: two-signal detection (`navigator.onLine` events + 2-poll-failure threshold) so captive-portal networks still surface it.
- Push opt-in button on confirmation page, 2s delay after "you're in!". Graceful degrade on iOS Safari non-standalone → instructional card explaining Share → Add to Home Screen.
- Wait-estimate rendering reads from `data.estimate.*` with 4 distinct UI states (now_singing, pos 1 "up next", pos 2 "1 song to go", pos 3+ honest minute range).

**New dependency:** `pywebpush>=2.0.0` (and its transitive `cryptography`).

**Test coverage:** 60+ new tests across `test_wait_estimate.py`, `test_sing_now_and_status.py`, `test_sing_public_routes.py` (rules/manifest/sw), `test_sing_push_routes.py`, `test_sing_store.py` (push subscriptions), `test_vapid_bootstrap.py`, `test_push_dispatcher.py` (27 tests), `test_rotation_push_hook.py`, `test_sing_admin_routes.py` (push hooks), and `test_sing_push_e2e.py` (2 full end-to-end flows). Full suite 1411+ tests pass.

**Manual ops steps required (post-deploy):**
- First service restart on NomadPC will generate VAPID keys into `config.json` (gitignored). No manual key management.
- Web Push on iOS requires the singer to Add-to-Home-Screen first — the confirmation page shows an inline instructional card explaining this when it detects iOS Safari outside a standalone PWA.
- No DNS / tunnel / Cloudflare changes needed (sing.nomadkaraoke.com from sub-project #1 is reused).

## 2026-04-18 - Feature: Public singer request form (MVP, sub-project 1/4)

Singers can now submit song requests from their phones by scanning a QR code, instead of handing the KJ a paper slip. The form is reachable over the internet via a new Cloudflare tunnel hostname (`sing.nomadkaraoke.com`, no Access rule) and over the venue wifi via the NomadPC's LAN IP when no internet is available. Requests land in a pending review queue on the KJ UI by default; an auto-approve toggle lets the KJ bypass review when they trust the crowd.

See the design + plan docs:
- [2026-04-18-public-request-form-design.md](archive/2026-04-18-public-request-form-design.md)
- [2026-04-18-public-request-form-plan.md](archive/2026-04-18-public-request-form-plan.md)

**New modules:**
- `kj-controller/sing.py` — public `/sing/*` blueprint, token gate, rate limiter (5/5min/IP), host-based route guard, QR-overlay auto-sync helper
- `kj-controller/sing_store.py` — SQLite CRUD for `sing_requests` (lives alongside `rotation_entries`) + event-token helpers on `rotation_meta`
- `kj-controller/templates/sing.html` + `static-sing/` — singer-facing mobile SPA

**New endpoints:**
- Public: `GET /sing/`, `GET /sing/search`, `POST /sing/submit`, `GET /sing/status/<id>`
- Admin: `GET /rotation/requests`, `GET|POST /rotation/requests/config`, `GET /rotation/requests/qr.svg`, `POST /rotation/requests/<id>/approve|edit|reject`

**Integration hooks:**
- `POST /rotation/archive` regenerates the event token + re-enables requests + syncs any `qr_code` overlay with `config.follow_event_url=True`
- `POST /system/sleep-mode` on entry disables requests; exit does **not** auto-re-enable (KJ flips back manually)

**Manual ops steps required (post-deploy):**
1. Add DNS CNAME `sing.nomadkaraoke.com` → `<tunnel-id>.cfargotunnel.com`
2. Add new `ingress` entry in `/etc/cloudflared/config.yml` on NomadPC (see MINIPC-SETUP § 2.6)
3. Confirm no Cloudflare Access policy attached to the new hostname
4. `sudo systemctl restart cloudflared` + `sudo systemctl restart kj-controller`

**New dependency:** `qrcode` (pure-Python SVG QR generation; no Pillow).

**Test coverage:** 1327 unit+integration tests pass (1232 prior + 95 new). Overall coverage 81%; `sing_store.py` 99%, `sing.py` 87%, `routes.py` 85%. Coverage includes sing_store CRUD + token helpers, public blueprint (landing, search, submit, rate limit, status), admin endpoints (all approval paths, edit, reject, config, QR), host-based route guard (blocks admin + static on public host; private hosts unaffected), and archive / sleep integration hooks.

## 2026-04-17 - Feature: Runtime-swappable karaoke renderer (mpv / VLC)

The KJ can now switch karaoke engines at runtime from the AV Output modal. mpv is the default (pitch-shift supported); VLC is the fallback if a specific file or quirk doesn't render on the current engine. Switching is rejected during active karaoke playback (HTTP 409). Filler music stays uninterrupted across the swap. See [AUDIO.md § Karaoke Renderer Toggle](AUDIO.md#karaoke-renderer-toggle).

**Architecture refactor** ([plan](archive/2026-04-17-renderer-toggle-plan.md)):
- Extracted ~110 lines of duplicated filler-VLC logic into a single `FillerVLC` class shared across renderer swaps — single owner of port-8081 VLC, its audio backend, and the auto-heal on broken aout.
- Added `KaraokePlayer` Protocol formalising the contract both backends satisfy.
- Added `PlaybackCoordinator` facade that owns the filler + one karaoke player at a time. `switch_renderer()` tears down the old player and builds the new; filler untouched.
- `audio_monitor.py` now talks to the coordinator instead of poking mpv internals directly.
- Fixed a latent crash in `routes.py`'s fadeout action that called mpv-only methods on what would be a `VLCManager` after the previous rollback.

**New endpoints:** `GET /renderer`, `POST /renderer {mode}`. `GET /status` now includes a `renderer` block with capability flags.

**UI:** renderer radios in the AV Output modal; small engine badge ("MPV"/"VLC") in the Now Playing bar; pitch controls auto-hide when the active engine doesn't support pitch.

**Version:** `kj-controller` bumped 0.19.3 → 0.20.0 (minor — new feature + facing API surface).

**Test coverage:** 1185 tests pass (874 unit + 311 integration). New modules: `test_filler.py` (36), `test_mpv_karaoke_player.py` (25), `test_vlc_karaoke_player.py` (20), `test_playback_coordinator.py` (30), `test_karaoke_player_protocol.py` (10 parametric), `test_renderer_routes.py` (6). Obsolete `test_vlc.py` / `test_mpv_manager.py` / `test_vlc_reconnect.py` removed; their value migrated to the new files.

## 2026-04-17 - Fix: Rotation search race when saving before results render

Fixed a UX bug where pressing Enter (or clicking Add) in the rotation add form before the search-as-you-type dropdown appeared would: save the entry successfully, then pop up a stale dropdown whose Link / DL & Link buttons silently did nothing. Cause: the pending `/rotation/search` fetch resolved after the form was reset, rendering a dropdown with no valid singer context; `selectRotSearchResult()` then returned early because `singerPillInput` was empty.

Fix: added a `rotSearchGen` generation counter bumped by `hideRotSearchDropdown()` (and called from `addRotationEntry()` after validation passes). In-flight fetches capture the generation on dispatch and discard their response if it changed.

- **Version:** `kj-controller` bumped 0.19.2 → 0.19.3

## 2026-04-16 - Fix: Filler music silent after every karaoke track (NomadPC)

Root-caused and fixed a race where VLC's filler music would go silent after every karaoke track played via the new mpv karaoke pipeline. See [AUDIO.md § Filler Audio Handoff](AUDIO.md#filler-audio-handoff-mpv--vlc) for the full story.

- **Race condition:** mpv emits its `end-file` IPC event ~350ms before it actually releases the ALSA device. The old handler called `fade_in_filler` → `pl_play` within 0.6ms — VLC's `snd_pcm_open` hit "Device or resource busy" and its `aout` module entered a permanent broken state (`state=playing` but `playedabuffers=0`, audio decoded into the void).
- **Fix:** Added `_wait_for_mpv_idle()` that sends mpv `stop` and polls `idle-active` before yielding to VLC. Eliminates the race.
- **Safety net:** Added `_verify_filler_playing()` auto-heal thread that samples VLC stats 4s after every fade-in; if `played=0` while `decoded>100`, calls `_relaunch_filler()` to restart only the VLC process (mpv untouched).
- **Version:** `kj-controller` bumped 0.19.0 → 0.19.1

## 2026-04-15 - Remote Audio Monitor

- **Audio Monitor:** Added remote audio monitoring via AV Output modal. Streams live audio over HTTP for dev/testing. Uses PipeWire HDMI capture + ffmpeg MP3 encoding. See [AUDIO.md](AUDIO.md#remote-audio-monitor).

## 2026-03-26 - Streamlined Rotation Link UX & Auto-Advance

Major improvements to the rotation song-linking workflow, search results, playback auto-advance, and edit mode isolation.

- **Link mode UI:** Visual "Linking song for: Singer — Song" banner with Cancel button replaces old prompt()-based flow
- **Singer name hidden in link mode:** Not needed when linking to an existing entry
- **Song_artist auto-updated:** When linking a search result, the rotation entry's song_artist is updated to match the selected result
- **Unlink Song option:** Added to rotation entry overflow menu for removing file links
- **Downloaded videos in search:** Local downloaded videos now included in rotation search results alongside catalog/KN/Divebar
- **Search result sorting:** Community tracks first, then karafun/preferred brands, then others
- **KN-style dropdown rendering:** Rotation search dropdown now renders identically to the Karaoke Nerds panel with community/preferred badges
- **Auto-advance on Play:** Play button sets the current entry to "Now Singing" and the next entry to "Up Next" automatically
- **File upload:** `POST /upload` route for uploading media files directly to the download folder (validates extension, sanitizes filename, triggers rescan)
- **Conky fix:** Removed `own_window_hints below` so rotation display stays visible after VLC exits fullscreen
- **Cache write on startup:** Prevents conky showing "Offline" status immediately after kj-controller restart
- **Pre-commit hook:** `.githooks/pre-commit` validates JS syntax via `node --check` before commits
- **"Update (Safe)" button:** Renamed with tooltip explaining VLC keeps playing during restart
- **Edit mode isolation:** Global keyboard shortcuts (Space, arrow keys) and click handlers disabled during inline editing
- **Polling protection:** 10-second rotation poll skips re-render when edit mode is active
- **Layout improvements:** 2:1 left/right column ratio, reduced page padding for better space utilization
- **Upload/Download widget:** Renamed with file upload picker for direct media uploads

## 2026-03-21 - SQLite-Primary Offline-First Rotation

Major architecture change: rotation system now uses local SQLite as source of truth instead of Google Sheets.

- **SQLite primary:** All rotation data stored in `~/kjdata/rotation.db` (WAL mode, busy_timeout)
- **Offline-first:** System works without internet; Google Sheets is an optional background backup
- **Stable IDs:** Entries use auto-increment SQLite IDs instead of fragile sheet row indices
- **Atomic moves:** Position updates use SQL UPDATE (not delete+insert), preventing data loss
- **File linking:** Rotation entries can link to catalog files (`POST /rotation/link`) with duration lookup
- **Time estimates:** Each entry shows estimated sing time based on cumulative durations
- **Sync indicator:** UI shows green/yellow/gray dot for Sheet sync status
- **Restore button:** Emergency restore from Sheet backup if local DB is corrupted
- **New endpoints:** `/rotation/link`, `/rotation/unlink`, `/rotation/sync-status`, `/rotation/restore`
- **API change:** All rotation endpoints now use `id` instead of `row_index`, move uses `{id, new_position}`
- **Conky simplified:** Display script reads local cache only (Sheet CSV fallback removed)
- **Modules:** `rotation_store.py` (SQLite CRUD), `rotation_sync.py` (Sheet backup), `rotation.py` (coordinator)

## 2026-03-21 - Browser Mode Orphan Detection

Fixed browser mode state getting out of sync after auto-deploy restarts. Chromium processes now survive service restarts as orphans but the server lost track of them — mode showed "VLC" while browser was visible, toggle didn't work, and playing a video left the browser on screen.

- `ChromiumManager` now detects orphan Chromium via `pgrep` (not just managed `self.process`)
- Orphans killed on startup; adopted by status endpoint if still running
- `/play` checks actual process state, not just `_browser_mode` flag
- PipeWire reset triggered for orphan cleanup (not just managed process)

## 2026-03-21 - Sleep Mode

Added Sleep Mode toggle to the System section of the KJ Controller UI for low-power state between weekly karaoke nights.

- Toggle in System panel stops VLC, overlays, rotation display, VNC, Dropbox, and unnecessary services
- Unmounts and spins down USB SSD, enables USB auto-suspend
- Blanks display via DPMS, switches to power-saver power profile
- Pre-sleep state captured to restore only previously-running services on wake
- Playback routes return 409 while sleeping; web UI and SSH remain accessible
- Reboot during sleep auto-clears flag — system boots normally
- Shell scripts (`sleep-enter.sh`, `sleep-exit.sh`) can also be run manually via SSH
- Installed `uhubctl` on NomadPC (USB hubs don't support per-port power, but available for future hardware)

## 2026-03-06 - Drag-and-Drop Rotation Reordering

Added drag handles (≡) to rotation entries in the KJ Controller UI for reordering singers.

- Drag handle on the left of each entry, HTML5 drag-and-drop with visual feedback
- Backend `POST /rotation/move` endpoint: deletes source row and re-inserts at target position
- `RotationManager.move_entry()` handles row index shifting after deletion

## 2026-03-05 - Exact Status Text on Rotation Display

Conky rotation display now shows the exact status text from the Google Sheet (e.g. "Now Singing", "Being Made (!)") instead of abbreviated badge labels ("NOW", "MAKING"). Color coding preserved, "Waiting" status hidden (no badge).

## 2026-03-05 - Instant Rotation Display Updates

Rotation display (conky) now updates within ~3 seconds of changes made in KJ Controller, down from up to 60 seconds.

- KJ Controller writes `/tmp/rotation_cache.json` after every rotation mutation (add, update, delete, mark singing, etc.)
- `rotation_data.py` reads from local cache first, falls back to Google Sheet CSV if cache is missing or >120s old
- Conky polling interval reduced from 30s to 3s (reading a local file is effectively free)

## 2026-03-05 - Faster Filler Music Fade

Reduced filler music fade time from 3s to 1.5s, and post-fade buffer from 0.5s to 0.3s. Karaoke playback now starts ~1.8s after pressing Play (was ~3.5s).

## 2026-03-05 - Consistent Button Styling, System Stats & Format Filter

**UI overhaul:** Unified all ~33 button types to consistent outlined style (was: 3 conflicting paradigms).

- Base buttons: dark outlined (`#222` bg, `#444` border, `#ccc` text) with hover glow
- New `.btn-primary` class: pink-hinted outline for primary actions (Play, Download, Search, Save)
- All secondary buttons (filler, overlay, rotation, system) updated to match
- Delete buttons: outlined red instead of solid red fill

**System section reorganized** into logical subsections:
- Media & Output (AV Output, Filler Music, Audio Device)
- Maintenance (Auto-Deploy, Update, Restart, Reboot)
- Stats (CPU, Memory, Disk — live sparkline graphs with hover tooltips)

**System stats** (`GET /system/stats`):
- CPU %, memory (used/total GB), disk (used/total GB) via `psutil`
- Frontend: bar charts + 30-point sparkline history, polled every 5s
- Hover tooltips show value and time offset (e.g., "45% (30s ago)")

**3-state format filter** replaces MP4 Only toggle:
- Cycles: All → MP4 Only → CDG+ZIP Only
- Persisted in localStorage with migration from old boolean setting

**Dependency:** Added `psutil` to `requirements.txt`

## 2026-03-05 - VLC Process Lifecycle Decoupling

**Zero-downtime deploys:** VLC playback now survives kj-controller restarts.

- VLC launched in its own process group (`start_new_session=True`) so it's not killed when the Python process exits
- On startup, kj-controller probes VLC HTTP ports and reconnects to existing instances
- Playback state (current song, filler track) persisted to `/tmp/kj-vlc-state.json` and recovered on restart
- `restart_instances` handles orphan VLC processes (kills by port when we don't own the PID)
- Auto-deploy skips service restart for frontend-only changes (JS/CSS/HTML)
- systemd unit updated: `KillMode=process` so only Python is killed, not VLC children

## 2026-03-05 - UI Polish & System Management

**Rotation improvements:**
- "New Rotation" button: archives all entries to "Past events" sheet, clears rotation for a fresh night
- Edit and delete rotation entries: pencil button, Shift+click to edit inline, Ctrl/Cmd+click to delete
- Ctrl/Cmd+hover shows red strikethrough delete preview, Shift+hover shows purple edit preview
- Exclusive statuses: only one "Now Singing" and one "Up Next" at a time (others reset to "Waiting")
- New entries default to "Waiting" status
- `POST /rotation/archive`, `/rotation/edit`, `/rotation/delete` endpoints
- Local dev server (`dev_server.py`) with mock rotation data for UI iteration
- Replaced "Updating..."/"Updated!" text with spinner/tick indicator in section header
- Compact row layout (smaller fonts, tighter padding) to show more singers at once
- Advanced status dropdown ("...") button with all 7 Google Sheet statuses
- Click-to-copy on singer names and song text

**System section:**
- Auto-deploy toggle (start/stop + enable/disable for reboot persistence)
- Graceful restart/reboot/update: spinner overlay, polls backend, shows success when back online
- Update button always restarts service; auto-reloads browser when backend recovers

**YouTube settings:**
- yt-dlp version check against PyPI (cached 24h), yellow dot + "Update" button when outdated
- One-click yt-dlp upgrade from UI with graceful restart polling
- Normalized version comparison (2026.03.03 vs 2026.3.3)

**Screen Preview:**
- Hide button disconnects VNC and collapses section; clicking a size button reconnects
- Hidden state persists via localStorage; VNC doesn't auto-connect when hidden

**Overlay management:**
- Backup/Restore buttons: download config as JSON, restore from file
- `POST /overlays/import` endpoint for bulk import
- Untracked `data/overlays.json` from git to prevent auto-deploy wiping device config

---

## 2026-03-05 - Rotation Sheet Integration & System Update Button

**Motivation:** The singer rotation was managed entirely via a Google Sheet, which meant the KJ had to alt-tab to the browser to update singer status. This led to forgetting to update the rotation until several songs late.

**New module: `rotation.py`**
- `RotationManager` class using `gspread` + GCP service account for Google Sheets API
- Auto-detects header row and column positions (handles metadata rows, extra columns)
- Read: fetches non-done entries with 10s cache to avoid API hammering
- Write: update status, mark singing (auto-clears other "Singing Now"), add new entries
- Portable timestamp formatting (no platform-specific strftime)

**New UI: Rotation panel (below Playback Controls)**
- Shows all non-done rotation entries with singer name, song, and status badges (NOW/NEXT/WIP)
- Per-row action buttons: Singing, Done, Next
- Inline "Add Singer" form
- Auto-refreshes every 10s, manual Refresh button
- Gracefully hidden when rotation is not configured (no service account set up)

**New UI: System Update button**
- `POST /system/update` runs `git pull origin main` on the device
- If Python files changed: auto-restarts the service and reloads the page after 5s
- If only static files changed: prompts to refresh the browser
- Reports git pull output and errors in the UI

**Config additions** (both optional):
- `rotation_sheet_id` — Google Sheet ID for singer rotation
- `rotation_credentials_file` — path to GCP service account JSON key

**Setup on NomadPC:**
- Created GCP service account `kjbox-138@nomadkaraoke.iam.gserviceaccount.com`
- Shared rotation Google Sheet with service account (Editor access)
- SA key deployed to `~/kjdata/rotation-sa-key.json`
- Config updated, service restarted, verified working

**Dependencies added:** `gspread`, `google-auth` (already installed in venv)

**Version:** 0.8.3 → 0.9.0

## 2026-02-26 - YouTube Download Resilience & Async Downloads

**Motivation:** YouTube downloads via yt-dlp would fail after several tracks in quick succession during a live karaoke show (YouTube rate limiting/bot detection). Also, refreshing the page during a download lost the completion notification since the download was synchronous (blocking 25+ seconds).

**New module: `youtube_health.py`**
- Health checks: yt-dlp version, EJS solver (yt-dlp-ejs) installed/version, Deno runtime available/version, cookie file status and validation
- Cookie management: Netscape-format validation, atomic file writes with 0o600 permissions

**Anti-detection settings in `media.py`**
- New `_ytdlp_base_opts(config)` helper used by both `download_video()` and `youtube_search.py`
- Sleep intervals between requests (`sleep_interval: 1`, `max_sleep_interval: 5`, `sleep_interval_requests: 1`) — main mitigation for rapid successive downloads
- Retries (`retries: 3`, `fragment_retries: 3`, `extractor_retries: 3`)
- Cookie support via `youtube_cookies_file` config key

**Async downloads**
- `POST /download` now starts download in a background thread, returns immediately
- Server-side `download_state` tracking: `idle → downloading → completed/error`
- Frontend detects completion via existing 2-second `/status` poll — survives page refresh
- `POST /download/ack` resets state after frontend handles notification
- Concurrent download protection (409 if already downloading)

**YouTube Settings modal (web UI)**
- Health dot next to "Download Song" header (green/yellow/red)
- Modal shows yt-dlp version, EJS solver status, Deno runtime status, cookie status
- Paste Netscape-format cookies from browser extension → Upload → validates and saves
- Delete cookies button with confirmation

**New API endpoints:** `GET /youtube/status`, `POST /youtube/cookies`, `DELETE /youtube/cookies`, `POST /download/ack`

**Dependencies:** Changed `yt-dlp` → `yt-dlp[default]` in requirements.txt (includes yt-dlp-ejs solver plugin). Deno runtime installed on NomadPC for EJS solver.

**NomadPC setup:** Installed yt-dlp-ejs 0.5.0, Deno 2.7.1 (symlinked to `/usr/local/bin/deno`), verified via `/youtube/status` endpoint.

## 2026-02-26 - Fix: AV Reset button failed with Permission denied on /etc/asound.conf

**Root cause:** `POST /av/reset` calls `fix-hdmi-audio.sh` from within the Flask process (running as user `nomad`). The script needs to write `/etc/asound.conf` and call `amixer`, both requiring root. The `ExecStartPre=+` mechanism that gives root at service start doesn't apply to this in-process call.

**Fix:**
- `routes.py`: Changed subprocess call from `['/bin/bash', script_path]` to `['sudo', script_path]`
- Added `/etc/sudoers.d/kj-fix-hdmi` on NomadPC: `nomad ALL=(root) NOPASSWD: /opt/nomad/kjbox/kj-controller/fix-hdmi-audio.sh`
- Updated `docs/MINIPC-SETUP.md` to document this sudoers requirement (needed for fresh installs)

## 2026-02-25 - AV Output Modal (replaces Audio/Display dropdowns)

**Motivation:** The old Audio Output and Display Resolution dropdowns in the System section were a liability — changing them from their known-good values could undo the hard-won HDMI/audio configuration, and changes persisted to `config.json` without a clear "reset to safe state" path.

**Changes:**
- Replaced Audio Output dropdown + Display Resolution dropdown + Scan HDMI button with a single **AV Output** button (opens a modal)
- Modal shows full AV status: video connectors (connected/resolution/EDID name), HDMI PCM devices (jack state, IEC958 switch, ELD monitor name), PipeWire profile, VLC device, ALSA alias, and overall health indicators
- **Reset All** button runs `POST /av/reset` → `fix-hdmi-audio.sh` → restores the full known-good AV state (ALSA, IEC958, PipeWire, display 1920x1080) then restarts VLC
- AV settings no longer persisted to `config.json` — `fix-hdmi-audio.sh` is the single source of truth for the known-good state
- `fix-hdmi-audio.sh` extended: now also resets PipeWire to `output:analog-stereo+input:analog-stereo` and xrandr to 1920x1080 after fixing ALSA/IEC958. This means service restart always fully restores AV state.
- New routes: `GET /av/status`, `POST /av/reset`, `POST /av/vlc-device`

## 2026-02-25 - Fix: HDMI audio silent at boot (missing ExecStartPre)

**Root cause:** `fix-hdmi-audio.sh` was never being called at service start. The `ExecStartPre` line was documented in `HDMI.md` but was missing from `MINIPC-SETUP.md` (the actual setup guide used to configure the device). As a result, every boot left the IEC958 Playback Switch `off` (its hardware default), silencing all HDMI audio.

**What the IEC958 switch does:** It's the digital audio enable/disable at the HDA codec level. When `off`, the ALSA PCM stream runs normally (state: RUNNING, data flowing) but no audio packets are transmitted over HDMI. This is an HDA hardware default that must be explicitly enabled — it doesn't survive reboots.

**Fix:**
- Added `ExecStartPre=+/opt/nomad/kjbox/kj-controller/fix-hdmi-audio.sh` to `/etc/systemd/system/kj-controller.service` on NomadPC
- The `+` prefix makes it run as root (needed to write `/etc/asound.conf`), even though the main service runs as `nomad`
- Updated `MINIPC-SETUP.md` to include `ExecStartPre` so future reinstalls are correct

**Also confirmed at first venue test (2026-02-25):**
- OREI splitter in STD mode presenting "HDMI Splitter" EDID to NomadPC — correct 1920x1080
- Denon AVR on splitter Out 1 (50ft cable) — video and audio working after IEC958 fix
- 7" touchscreen on another output — working simultaneously

## 2026-02-24 - Power-Loss Hardening (SSD reformat + system config)

NomadPC gets unplugged at venues without clean shutdown. Applied four layers of hardening so power loss never prevents healthy startup.

**1. SSD reformatted: exFAT → ext4**
- exFAT has no journal — power loss can silently corrupt data
- Reformatted `/dev/sda1` (4TB SanDisk SSD) to ext4 with journaling
- Restored 413,670 files (3.44 TB) from verified HDD backup via rsync
- Updated fstab: `UUID=b5ec3a27-4477-467e-a002-fd7ab8b3b755`, `ext4`, `noatime,nofail`
- `noatime` reduces unnecessary metadata writes (fewer things to journal)

**2. Atomic JSON writes (code change)**
- `config.py:save_config_value()` and `media.py:MediaIndex.save()` previously used `open(path, 'w')` + `json.dump()` — power loss mid-write would truncate/empty the file
- Now use atomic write pattern: write to temp file → fsync → `os.replace()` (rename is atomic on ext4)
- `overlay.py` already used this pattern — no change needed
- Added 10 tests in `tests/test_atomic_writes.py` verifying crash safety

**3. Kernel panic auto-reboot**
- `/etc/sysctl.d/99-power-loss.conf`: `kernel.panic = 10`
- Default was 0 (hang forever on panic) — now reboots after 10 seconds

**4. Journal size cap**
- `/etc/systemd/journald.conf.d/size-limit.conf`: `SystemMaxUse=200M`
- Was unbounded (890MB and growing) — faster flush after unclean shutdown

**Docs updated:** `MINIPC-SETUP.md` (Phase 1.7 rewritten, Phase 6.1-6.2 updated for ext4, checklist updated)

## 2026-02-24 - Fix: 5 VLC Management Bugs (v0.8.2)

Follow-up to the ALSA contention fix (v0.8.1). Comprehensive audit found 5 additional bugs in VLC state management where the code didn't properly account for ALSA device exclusivity or made incorrect assumptions about state.

**Bug fixes:**

1. **Fade cancel (concurrent fade-in/fade-out race)** — If `fade_in_filler` and `fade_out_filler` ran close together, both fade threads would compete to set volume simultaneously. Added `_fade_cancel` event that each fade operation sets before starting, causing any in-progress fade to abort. `fade_out_filler` now also reads actual VLC volume instead of assuming `filler_volume`.

2. **Pause no longer starts filler** — Pausing karaoke was calling `fade_in_filler()`, but the paused karaoke VLC still holds the exclusive ALSA device. Filler would get "Device or resource busy". Removed filler fade-in/out from pause_resume — the KJ should just hear silence during pause.

3. **Stop uses ensure_karaoke_released** — The stop action was sending raw `pl_stop`/`pl_empty` without verifying the device was actually released before starting filler. Replaced with `ensure_karaoke_released()` which retries up to 5 times with status verification.

4. **Filler music change during karaoke** — `set_filler_music` unconditionally called `pl_play`, which would fail with "Device or resource busy" when karaoke was active. Now enqueues the track but skips playback — the track will start when karaoke ends and `fade_in_filler()` is called.

5. **Play state set atomically** — `current_playing_path` and overlay state were set in the route handler *before* `play_video` acquired the lock, creating a race where status could show song B's name while song A was still playing. Moved state-setting inside `play_video`'s `_play_lock` via new `display_path` and `overlay_manager` parameters.

## 2026-02-24 - Fix: Filler Music Audio Device Contention

Filler music stopped playing after karaoke songs ended. Root cause: the karaoke VLC held the exclusive ALSA device (`hw:0,3` via `hdmiout`) even after reaching "stopped" state, so the filler VLC got "Device or resource busy" when trying to resume.

**Fix:**
- Added `ensure_karaoke_released()` — explicitly sends `pl_stop` + `pl_empty` to karaoke VLC before filler resumes, forcing ALSA device release
- Added `_play_lock` to serialize concurrent `play_video()` calls (prevents race conditions when rapidly clicking different tracks)
- Added `last_play_time` grace period to prevent the monitor thread from falsely detecting "stopped" during song transitions
- Skipped the 3s filler fade-out when switching between karaoke songs (filler is already stopped), making song switches near-instant

## 2026-02-22 - NomadPC: Remote SSH Access (Tailscale + Cloudflare Tunnel)

Enabled SSH access to NomadPC from outside the LAN via two paths.

**What was done:**
- Confirmed Tailscale is already installed and running on NomadPC — IP `100.82.90.111`
- Added SSH ingress to the Cloudflare tunnel config (`/etc/cloudflared/config.yml`): `kjssh.nomadkaraoke.com → ssh://localhost:22`
- Created DNS CNAME for `kjssh.nomadkaraoke.com` in Cloudflare
- Restarted cloudflared service to pick up the new config
- Added `nomadpcts` (Tailscale) and `nomadpctunnel` (Cloudflare) SSH aliases to `~/.ssh/config` on Mac

**How to SSH remotely:**
- `ssh nomadpcts` — via Tailscale (Mac Tailscale must be running)
- `ssh nomadpctunnel` — via Cloudflare tunnel (browser auth on first use, `cloudflared` must be installed)

**Docs updated:** `MINIPC-SETUP.md` (sections 2.5, 2.6, 2.8), `TROUBLESHOOTING.md`

## 2026-02-19 - NomadPC: Fix HDMI Audio After Reboot

HDMI audio stopped working after reboot. Root cause: VLC was configured to use ALSA device `default`, which PipeWire redirects to the analog stereo output — not HDMI.

**Investigation:**
- PipeWire 1.0.5 defaults to analog stereo profile on boot
- Even after switching PipeWire to the HDMI profile, audio flowed through PipeWire (confirmed via `pw-top`) but produced no sound at the TV
- Direct ALSA access to `hw:0,7` (bypassing PipeWire) worked reliably

**Fix applied:**
- Created `/etc/asound.conf` defining `hdmiout` as `plug` → `hw:0,7` (direct ALSA, bypasses PipeWire)
- Updated `config.json`: `default_audio_device: "hdmiout"`, `audio_devices: {"hdmiout": "HDMI Output (TV)"}`
- PipeWire left on analog profile so it doesn't lock the HDMI device
- VLC now launches with `--alsa-audio-device hdmiout`

**Docs updated:** `AUDIO.md` (added NomadPC section), `MINIPC-SETUP.md` (corrected audio config and instructions).

## 2026-02-19 - NomadPC: TLS, Cloudflare Tunnel, Remote Access & Code Fixes

Set up HTTPS, Cloudflare tunnel for remote access, Zero Trust authentication, and committed several code fixes to the repo.

**TLS/HTTPS:**
- Generated mkcert certificates for `nomadpc.local`, `nomadpc`, `192.168.8.170`, `localhost`, `127.0.0.1`
- Deployed to `/opt/nomad/kjbox/kj-controller/certs/` on device
- Flask auto-switches to port 443 (HTTPS) when certs are present
- Websockify also uses certs for WSS on port 6080
- Config keys added: `tls_cert`, `tls_key`

**Cloudflare tunnel reconfigured:**
- Changed from SSH-only tunnel to web UI + VNC WebSocket
- `kjbox.nomadkaraoke.com` → `https://localhost:443` (KJ Controller web UI, `noTLSVerify: true` for mkcert)
- `kjvnc.nomadkaraoke.com` → `http://localhost:6080` (websockify for VNC preview)
- Two hostnames needed because Cloudflare tunnels don't support path-based routing

**Cloudflare Access (Zero Trust):**
- Configured via Cloudflare Zero Trust dashboard
- Email OTP authentication on both `kjbox` and `kjvnc` hostnames
- 24-hour session duration

**Code committed to repo:**
- **`vlc.py`**: Platform detection — `self.enabled` checks `config.get('enable_vlc', False)` alongside `is_pi()`
- **`app.py`**: Restructured platform setup — Pi-specific (xhost, dietpi) separate from shared (websockify). Websockify starts on any device with `enable_vlc: true`, with configurable host/port and TLS support
- **`auto-deploy.sh`**: Added `sudo` prefix to all `systemctl restart` commands (non-root `nomad` user needs it). Fixed catalog rebuild URL to try HTTPS first
- **`templates/index.html`**: Smart websockify routing — detects LAN vs tunnel from `location.hostname`. `.local`/`localhost`/IP → direct `hostname:6080`; anything else → `websockify_host` config value (`kjvnc.nomadkaraoke.com`)
- **`routes.py`**: Pass `config` dict to template for websockify settings

**Config keys added:** `websockify_host` (tunnel hostname for VNC WebSocket)

## 2026-02-19 - NomadPC: Media Setup & External Catalog

Set up the USB external drive, migrated legacy video files, and built the full karaoke catalog.

**USB SSD mounted:**
- SanDisk Extreme Pro 4TB (`/dev/sda1`, exFAT, label "Nomad4TBOne")
- Mounted at `/media/nomad/Nomad4TBOne` with fstab persistence (`nofail,uid=1000,gid=1000`)
- Contains HyperMule karaoke catalog (~415K files)

**Legacy video migration:**
- Migrated 697 MP4 files from `/home/nomad/kjdata/videos/` (old KJ software) to `/opt/nomad/YTDownloads/`
- Renamed from legacy format (`{random_id}.mp4` + JSON sidecar) to new convention (`{youtube_id}__Unknown__{safe_title}.mp4`)
- YouTube IDs extracted from `original_url` in JSON metadata; channel set to "Unknown" (not in legacy data)
- 6 files skipped (no YouTube ID), 1 error (malformed JSON)

**External catalog built:**
- 414,933 entries indexed into SQLite FTS5 database (`external_media.db`)
- Manifest file: `/media/nomad/Nomad4TBOne/HyperMule/all-karaoke-files-2025.02.28.txt`
- Path rewriting: `/Volumes/Nomad4TBOne/` → `/media/nomad/Nomad4TBOne/` (macOS → Linux)
- Search verified working (e.g., "bohemian rhapsody" returns Queen results from multiple publishers)
- Config keys added: `external_file_list`, `external_media_mount`

**Filler music:** Copied from legacy KJ data folder, playing successfully through HDMI.

**HDMI audio verified:** `speaker-test` and VLC both produce sound via HDMI. Later found to require direct ALSA config (see 2026-02-19 audio fix entry).

**HDMI display:** Set to 1920x1080@60Hz via `xrandr`, persisted with XFCE autostart entry.

**x11vnc fixes:**
- Added `-shared` flag (without it, new connections kick existing ones)
- Changed to `After=display-manager.service` + `WantedBy=multi-user.target` (avoids ordering cycle on shutdown)

**Documentation:** Updated MINIPC-SETUP.md with new Phase 6 (USB drive, filler music, legacy migration, external catalog), corrected x11vnc service definition, and updated checklist.

## 2026-02-18 - NomadPC: Initial Hardware Audit

Performed initial audit of the x86 mini PC that will serve as a more powerful replacement/companion for the Raspberry Pi at live events.

**Hardware discovered:**
- **CPU:** Intel N97 (4 cores, up to 3.6GHz, x86_64)
- **RAM:** 16GB
- **Storage:** 476GB NVMe SSD (ext4, 411GB free)
- **GPU:** Intel Alder Lake-N UHD Graphics
- **Display outputs:** 2x HDMI + 2x DisplayPort (HDMI-1 connected at 1920x1080)
- **Audio:** HDA Intel PCH, HDMI stereo via PipeWire (verified working)
- **Ethernet:** `enp2s0` (MAC: `84:47:09:5a:1d:13`)
- **WiFi:** `wlp1s0` (MAC: `9c:12:21:3f:39:43`)

**Software state:**
- **OS:** Linux Mint 22.1 Xia (Ubuntu 24.04 Noble), kernel 6.8.0-71-generic
- **Desktop:** XFCE via LightDM (autologin as `nomad` user)
- **Audio:** PipeWire 1.0.5 (not raw ALSA like the Pi)
- **Pre-installed:** VLC 3.0.20, conky 1.19.6, yt-dlp 2025.07.21, git 2.43.0, avahi-daemon
- **Cloudflared:** Running with SSH tunnel to `kjbox.nomadkaraoke.com`
- **Hostname:** `nomad-karaoke` (to be renamed to `nomadpc`)
- **User:** `nomad` (UID 1000, zsh shell)
- **SSH key:** `andrew@beveridge.uk` already authorized

**Not yet done:**
- Hostname rename to `nomadpc`
- Sleep/screensaver not disabled (lock=true, idle=900s)
- Tailscale not installed
- KJ Controller not deployed (/opt is empty)
- Avahi not restricted to ethernet interface
- BIOS "Power On After Power Loss" not verified

**Key differences from Pi that affect setup:**
1. PipeWire audio (not raw ALSA) — VLC needs `XDG_RUNTIME_DIR` for PipeWire socket access
2. XFCE desktop (not LXDE) — screensaver/power commands differ, conky `own_window_type` may need adjustment
3. VLC runs directly as `nomad` user — no root wrapper or `sudo -u dietpi` needed
4. `enable_vlc: true` config flag needed (no `/boot/dietpi.txt` sentinel)
5. x11vnc instead of RealVNC for VNC preview

Updated `docs/MINIPC-SETUP.md` with all verified details. Updated `README.md` and `CLAUDE.md` to reference both devices.

## 2026-02-17 - KJ Controller: VNC Screen Preview

Added a live VNC screen preview thumbnail to the KJ Controller web UI. The KJ can now see what's on the Pi's HDMI output directly in the browser without a direct line of sight to the display.

**Architecture:**
- **websockify** (Python package) runs on the Pi as a WebSocket-to-TCP proxy, listening on port 6080 and forwarding to RealVNC on port 5900
- **noVNC** v1.6.0 (vendored ES6 library) runs in the browser, connecting via WebSocket to render the VNC framebuffer into a canvas element
- The thumbnail is 200px wide, view-only, positioned in the left column of the web UI

**Changes Made:**
1. **websockify subprocess** — started during app startup on Pi only (`is_pi()` = true); resolves the binary from the venv's bin directory (`sys.executable` parent), falling back to system PATH
2. **noVNC vendored** — ~56 ES6 module files in `static/novnc/` (core library + pako compression vendor)
3. **VNC preview UI** — password input (stored in `localStorage`), connect/disconnect controls, auto-reconnect on disconnect (5-second delay)
4. **TLS/HTTPS support** — Flask and websockify serve over HTTPS/WSS when TLS certs are present. Required because RealVNC's RA2ne authentication uses `crypto.subtle` which is only available in secure contexts (HTTPS). Certs generated via `mkcert` (locally-trusted CA). When certs are present, Flask auto-switches from port 80 to 443.
5. **RA2ne auth handling** — noVNC's `serververification` event is auto-approved (similar to SSH host key acceptance) since this is a trusted local Pi. Without this handler, the RA2ne handshake hangs indefinitely.
6. **New config keys** — `websockify_port` (default: 6080), `vnc_target` (default: `localhost:5900`), `websockify_enabled` (default: true), `tls_cert` (default: `certs/cert.pem`), `tls_key` (default: `certs/key.pem`)
7. **New dependency** — `websockify` added to `requirements.txt`

**TLS certificate setup (one-time per dev machine):**
```bash
brew install mkcert && mkcert -install  # install local CA
mkcert nomadpi.local nomadpi 192.168.8.106 localhost 127.0.0.1
# Copy cert.pem and key.pem to kj-controller/certs/ on the Pi
```

**RealVNC device configuration applied** (`/root/.vnc/config.d/vncserver-x11`):
- Added `Encryption=PreferOff` — allows unencrypted connections (websockify handles TLS termination)
- Restarted `vncserver-x11-serviced` to apply changes

## 2026-02-17 - KJ Controller: Dynamic Overlay System

Added a configurable overlay system for the NomadPi display, managed entirely from the KJ Controller web UI.

**New Components:**
1. **Overlay Engine** (`desktop/overlay_engine.py`, `overlay_types.py`, `overlay_config.py`) — standalone pygame-ce process that renders overlays as borderless always-on-top X11 windows at 30fps. Supports 5 overlay types: scrolling ticker, static text, image/logo, countdown timer, and QR code.
2. **Overlay Manager** (`kj-controller/overlay.py`) — CRUD operations and state persistence for overlay configurations via `data/overlays.json`.
3. **Overlay REST API** — 7 new routes (`GET/POST /overlays`, `GET/PUT/DELETE /overlays/<id>`, `POST /overlays/<id>/toggle`, `POST /overlays/<id>/toggle-video`)
4. **Web UI panel** — "Overlays" panel in the KJ Controller interface with add/edit/delete forms, toggle switches, type-specific config fields
5. **Systemd service** (`desktop/overlay-display.service`) — runs the overlay engine as `overlay-display.service`

**Architecture:**
- KJ Controller backend writes overlay configuration to `data/overlays.json`
- Overlay engine polls the JSON file (mtime check every ~1s) and syncs overlay windows
- Each overlay has an independent `show_over_video` toggle: when off, overlays auto-hide during karaoke video playback
- `karaoke_playing` state is set by the play/control/stop routes and the `VLCManager.on_karaoke_end` callback

**Dependencies:** `pygame-ce`, `qrcode` (pip, overlay engine only)

## 2026-02-17 - KJ Controller: UI Redesign with Nomad Branding

Redesigned the KJ Controller web interface with Nomad brand identity, responsive layout, and modular file structure.

**Changes Made:**
1. **Brand Identity** — Applied Nomad color palette: pink (#ff5bb8/#ff7acc), gold (#ffdf6b), purple (#8b5cf6) on dark backgrounds (#0f0f0f/#1a1a1a) with ambient radial gradients
2. **Static Asset Extraction** — Separated inline CSS/JS into `static/style.css` and `static/app.js`; Jinja2 variable bridged via `window.KJ_CONFIG`
3. **Favicons** — Added favicon.ico, 16x16, 32x32, apple-touch-icon (from karaoke-gen)
4. **Responsive Design** — Three breakpoints: 1024px (tablet), 768px (single-column mobile), 480px (compact mobile)
5. **Title** — Changed from "KJ Remote" to "Nomad KJ Control"
6. **E2E Tests** — 44 Playwright browser automation tests covering layout, controls, interactions, responsive behavior, and brand colors

## 2026-02-17 - KJ Controller: Port 5000 → 80

Changed the KJ Controller Flask server default port from 5000 to 80 so it's accessible at `http://nomadpi.local` without specifying a port number.

**Changes Made:**
1. Updated default `flask_port` from 5000 → 80 in `config.py` and `app.py`
2. Updated Pi's `config.json` (which had an explicit `flask_port: 5000` override)
3. Restarted `kj-controller` service — confirmed responding on port 80

**Why:** With mDNS now broadcasting `nomadpi.local`, using the standard HTTP port means `http://nomadpi.local` just works — no need to remember `:5000`.

**Note:** The service runs as root, so binding to port 80 (privileged port) works without extra configuration.

## 2026-02-17 - mDNS / Avahi: `nomadpi.local` Hostname

Installed `avahi-daemon` and `libnss-mdns` so the Pi broadcasts its hostname via mDNS (multicast DNS). Any device on the same LAN can now reach the Pi at `nomadpi.local` without any DNS configuration — works automatically via Bonjour on macOS.

**Changes Made:**
1. `apt-get install -y avahi-daemon libnss-mdns`
2. Restricted Avahi to `eth0` only (`allow-interfaces=eth0` in `/etc/avahi/avahi-daemon.conf`) to avoid advertising Docker bridge IPs
3. Service enabled and starts on boot automatically

**Usage:** `ssh root@nomadpi.local`, `http://nomadpi.local`, `ping nomadpi.local`

**Why:** Provides reliable hostname-based access that survives IP changes — no need to know the current DHCP IP. Works without internet (pure LAN multicast). Complements static DHCP reservation (Layer 1) and Tailscale (Layer 3) as the middle layer of the connectivity strategy.

## 2026-02-17 - DietPi Upgrade: Debian 12 (Bookworm) → Debian 13 (Trixie)

Upgraded DietPi to the latest Debian release following the [official upgrade guide](https://dietpi.com/blog/?p=4014). The upgrade completed successfully but required several post-upgrade fixes.

**Upgrade process:**
- Ran `dietpi-update` which handled the Bookworm → Trixie transition
- Hit a dependency blocker: `chromium` and other GTK3 packages depended on `libgtk-3-0` which was renamed to `libgtk-3-0t64` in Trixie (64-bit time_t transition)
- Resolved by removing blocking packages (`apt-get remove -y lxde chromium chromium-browser galculator libgspell-1-2 libgtksourceview-4-0 libmousepad0 libvte-2.91-0 lxterminal mousepad xarchiver zenity zenoty chromium-common`) then retrying the upgrade
- Upgrade completed, system rebooted, ran `apt autopurge`

**Post-upgrade fixes required:**

1. **Reinstalled LXDE** — the desktop meta-package and all its components were removed during the GTK3 dependency cleanup
   ```bash
   apt-get install -y lxde
   ```

2. **LightDM autologin** — the upgrade switched from startx-based autologin to LightDM, but autologin wasn't configured
   ```bash
   # /etc/lightdm/lightdm.conf
   [Seat:*]
   autologin-user=root
   autologin-session=LXDE
   user-session=LXDE
   ```

3. **PAM root autologin** — Trixie's default `/etc/pam.d/lightdm-autologin` blocks root from auto-login. Commented out the blocking line:
   ```
   # Was: auth required pam_succeed_if.so user != root quiet_success
   ```

4. **LXDE autostart** — re-added `@xhost +SI:localuser:dietpi` (lost during LXDE reinstall)

5. **Python venv rebuilt** — Python upgraded from 3.11 to 3.13, breaking the kj-controller venv
   ```bash
   apt-get install -y python3.13-venv
   cd /opt/nomad/kjbox/kj-controller && rm -rf venv && python3 -m venv venv
   venv/bin/pip install -r requirements.txt
   ```

6. **auto-deploy.sh execute permission** — git didn't preserve the execute bit (was `100644`, fixed to `100755` in git index)

7. **kj-controller service boot ordering** — changed `WantedBy=multi-user.target` to `WantedBy=graphical.target` in `/etc/systemd/system/kj-controller.service`. The service has `After=graphical.target` ordering, so it needs to be pulled in by `graphical.target` (not `multi-user.target` which starts earlier). This matches `rotation-display.service` which already used `WantedBy=graphical.target`.

**Post-upgrade state:**
- OS: Debian 13 (Trixie), DietPi v10.0.1
- Kernel: 6.12.62+rpt-rpi-v8
- Python: 3.13.5
- Display manager: LightDM (was startx/xinit)
- All services boot correctly: kj-controller, rotation-display, kj-autodeploy

**Known issue — USB touchscreen flapping:**
The Goodix touchscreen controller (WingCool Inc., VID `27c6` PID `0818`) on USB port 1-1.4 disconnects and reconnects every ~5 seconds under kernel 6.12. This was initially mistaken for an HDMI issue (the screen would blank during USB reconnect events). Likely a `hid-multitouch` driver regression or power management change in the new kernel. Workaround: use USB power-only cable (no data) for the touchscreen display. Touch input is not currently needed.

**Power supply issue:**
The Pi was also experiencing instability (crashes, unreachable via SSH) due to the power supply being shared with too many peripherals. Resolved by adding dedicated power supplies for peripherals.

## 2026-02-17 - WiFi Disabled

Disabled WiFi to save power and avoid confusion about which network interface is active. The Pi now connects exclusively via Ethernet.

**What was done:**
- `nmcli radio wifi off` — disables WiFi radio via NetworkManager (persists across reboots)
- `nmcli connection modify "Moominvalley" connection.autoconnect no` — prevents auto-connecting
- `systemctl disable wpa_supplicant` — prevents wpa_supplicant starting on boot
- Commented out wlan0 in `/etc/network/interfaces`

**Note:** NetworkManager manages wlan0 on this system, not ifupdown. Commenting out wlan0 in `/etc/network/interfaces` and disabling `wpa_supplicant` alone was NOT sufficient — NM brought WiFi back up on every reboot. The key command is `nmcli radio wifi off`.

**To re-enable:**
```bash
ssh nomadpi 'nmcli radio wifi on && nmcli connection modify "Moominvalley" connection.autoconnect yes'
```

## 2026-02-17 - Network Reconfiguration: Dual-Interface with Ethernet Priority

**Problem:** Pi was configured with Ethernet disabled (`AUTO_SETUP_NET_ETHERNET_ENABLED=0` in dietpi.txt) and WiFi as the sole network interface. The `/etc/network/interfaces` file had contradictory config — `iface eth0 inet dhcp` with stale static IP lines (`address 192.168.0.100`, `gateway 192.168.0.1`) that overrode DHCP. When connecting the Pi via Ethernet to a new GL.inet karaoke router (192.168.8.0/24), it couldn't obtain a DHCP lease on the new subnet.

**Root Cause:**
1. Ethernet was disabled in DietPi config (`AUTO_SETUP_NET_ETHERNET_ENABLED=0`)
2. `/etc/network/interfaces` had orphaned static IP lines under the `dhcp` stanza (leftover from original FoxTag device config), which interfered with DHCP
3. No metric was configured, so there was no defined priority between interfaces

**Changes Made:**
1. **Enabled Ethernet** — set `AUTO_SETUP_NET_ETHERNET_ENABLED=1` in `/boot/dietpi.txt`
2. **Cleaned `/etc/network/interfaces`** — removed stale static IP/gateway/netmask lines from both eth0 and wlan0 stanzas, leaving pure DHCP
3. **Added routing metrics** — eth0 gets metric 100 (preferred), wlan0 gets metric 200 (fallback)
4. **DHCP reservation** — configured GL.inet router to reserve `192.168.8.106` for Pi's Ethernet MAC (`E4:5F:01:B5:5D:C0`)

**Current Network State:**
- **eth0:** 192.168.8.106/24 via DHCP (GL.inet router, metric 100 — preferred)
- **wlan0:** 192.168.1.84/24 via DHCP (Ubiquiti home network, SSID: Moominvalley, metric 200 — fallback)
- **Tailscale:** 100.66.53.104 (reconnects automatically once Pi has internet)

**SSH config updated:** `nomadpi` alias now points to `192.168.8.106`, `nomadpihomewifi` alias points to `192.168.1.84`.

**Troubleshooting technique learned:** When a Pi has a static/stale IP on a different subnet, you can add a temporary IP alias on your Mac to reach it across the same physical switch:
```bash
sudo ifconfig en10 alias 192.168.1.100 netmask 255.255.255.0  # Add alias
# ... SSH in and fix config ...
sudo ifconfig en10 -alias 192.168.1.100                        # Remove alias
```

## 2026-02-16 - Rotation Display Rewrite: tkinter → Conky

**Problem:** tkinter cannot render a transparent background on X11 — every widget has a solid fill. The `-alpha` attribute makes the entire window (text included) uniformly transparent, washing out text readability.

**Solution:** Rewrote the rotation display using **conky** with a faux-transparency approach — a full-screen window with a scaled copy of the desktop wallpaper as the background image, so the overlay blends seamlessly with the desktop.

**Changes Made:**
1. **Created `desktop/rotation_data.py`** — standalone data-fetching script (extracted from old tkinter app). Called by conky via `${execpi}` (parsed exec), outputs conky markup to stdout. Supports `--stats` flag for header stats.
2. **Created `desktop/rotation.conkyrc`** — full-screen conky window (1920x1080) with wallpaper background image, XFT anti-aliased fonts, 30-second refresh.
3. **Created `desktop/rotation-bg.png`** — 1920x1080 background image generated from the 4K wallpaper source.
4. **Deleted `desktop/rotation_display.py`** — old tkinter app fully replaced.

**Display features:**
- Header stats: `Started: M/D HH:MM  N singers | N sung | N queued`
- Up to 10 queue entries with gold singer names and light gray song text
- Color-coded badges: NOW (green), NEXT (orange), WIP (red)
- Faux-transparent background using cropped wallpaper (full ARGB transparency doesn't work reliably on the Pi's physical display)

**Key decisions / lessons learned:**
- `${execpi}` not `${execi}` — the "p" variant parses conky `${color}`/`${font}` tags in script output
- `own_window_type = 'dock'` not `'override'` — PCManFM's desktop window in LXDE sits above override-type windows
- `DejaVu Sans` not `Helvetica` — Helvetica is not installed on DietPi
- ARGB transparency (`own_window_argb_visual`) doesn't work on the Pi's physical display even with xcompmgr compositor — faux transparency with a wallpaper background image is more reliable
- Full-screen window (1920x1080 at gap 0,0) avoids background alignment issues vs. a smaller positioned window

**Dependencies changed:**
- Added: `conky-all` (apt)
- Removed: `python3-tk` (no longer needed)

**Deployment:** See [archive/NOMADPI-DETAILS.md](archive/NOMADPI-DETAILS.md) § Rotation Display for full setup and troubleshooting.

## 2026-02-16 - Karaoke Rotation Display Overlay (initial)

**Changes Made:**
1. **Created rotation display** — fetches singer rotation from a public Google Sheet and displays the next 10 singers as a persistent overlay on the left side of the screen. No pip dependencies (stdlib only).
2. **Auto-deploy restart** — `kj-controller/auto-deploy.sh` now restarts the `rotation-display` systemd service on deploy (no-op if service isn't set up yet).

**Features:**
- Fetches Google Sheet data as CSV via `gviz/tq?tqx=out:csv` endpoint
- Filters out "Done" entries, shows current singer + next 9 in queue
- Color-coded status: red (Now Singing), gold (Up Next), gray (queued)
- 30-second auto-refresh with offline fallback (shows cached data)

**Setup on a new device:** See [archive/NOMADPI-DETAILS.md](archive/NOMADPI-DETAILS.md) § Rotation Display for full setup instructions.

## 2026-02-16 - Search UI: Full Filename & Folder Path

**Problem:** Catalog search results showed only parsed `Artist - Title` which was identical for popular songs with versions from many producers (e.g., 15+ "Queen - Killer Queen" entries).

**Fix:** Search results now show the full filename (preserving disc ID prefix like `SC8231-07`) and an abbreviated folder path below each result. Mount prefix (`/mnt/...`) is stripped for brevity; full path available on hover.

## 2026-02-16 - ZIP Playback Fix (MP3 + Permissions)

**Problem:** CDG+MP3 ZIP playback failed with two issues:
1. **Permission denied** — VLC runs as `dietpi` user but temp extraction dir was created by root with restrictive permissions
2. **Played wrong file** — VLC was given the `.cdg` file (no audio, instant "finish") instead of the `.mp3`

**Fix:**
1. Extracted files are now chmod'd world-readable (`S_IROTH | S_IXOTH | S_IRGRP | S_IXGRP` on dirs, `S_IROTH | S_IRGRP` on files)
2. `extract_and_get_mp3()` now returns the `.mp3` path — VLC plays it and auto-discovers the matching `.cdg` for lyrics overlay

## 2026-02-16 - External Media Catalog & Search

**Changes Made:**
1. **SQLite FTS5 catalog** (`catalog.py`) — indexes ~415K karaoke files from a text file list into a searchable SQLite database on the SD card. Full-text search across artist, title, and disc_id fields with prefix matching.
2. **CDG+MP3 ZIP playback** (`zip_playback.py`) — extracts CDG+MP3 ZIP files to a temp directory for VLC playback. Validates against path traversal attacks.
3. **Search UI** — added search input to the web UI with 300ms debounce, result rendering with artist (purple) + title + format badge (zip=yellow, mp4=blue), and click-to-play.
4. **New routes** — `GET /search`, `GET /catalog/stats`, `POST /catalog/build`
5. **Extended `/play`** — now accepts external media mount paths and handles ZIP file extraction

**New config keys** (in `config.json`):
- `external_file_list` — path to text file listing external media
- `external_media_mount` — mount point for external media drive

**Catalog build (one-time):**
```bash
curl -X POST http://localhost:5000/catalog/build \
  -H 'Content-Type: application/json' \
  -d '{"file_list_path": "/mnt/Nomad4TBOne/HyperMule/all-karaoke-files-2025.02.28.txt"}'
```

## 2026-02-16 - Directory Restructure

**Changes Made:**
1. **Consolidated to single directory** - App now runs directly from git clone at `/opt/nomad/kjbox/kj-controller/`
2. **Eliminated file-copying deploy** - Auto-deploy now just does `git pull` + restart (no separate deploy dir)
3. **Moved git clone** from `/opt/kjbox/` to `/opt/nomad/kjbox/` (everything under `/opt/nomad/`)
4. **Moved venv + config** into git clone directory (venv and config.json are gitignored)
5. **Removed old directories** - `/opt/nomad/KJController/` and `/opt/kjbox/` deleted
6. **Updated systemd services** - Both `kj-controller.service` and `kj-autodeploy.service` point to new paths
7. **Updated config.json paths** - media_index_path, log_file, youtube_cookies_file now under `/opt/nomad/kjbox/kj-controller/`

**Directory structure:**
```
/opt/nomad/
├── kjbox/                    # Git clone (app runs from here)
│   └── kj-controller/
│       ├── app.py
│       ├── templates/
│       ├── config.json       # gitignored
│       ├── media_index.json  # gitignored
│       ├── venv/             # gitignored
│       └── auto-deploy.sh
├── YTDownloads/
├── Tracks-PublicShare/
├── FillerMusic/
└── NomadBranding/
```

## 2026-02-15 - HDMI Audio Configuration

**Issue:** VLC and all ALSA apps could not play audio via HDMI. Error: `cannot open ALSA device "default": Unknown error 524` (-ENOTSUPP).

**Root Cause (multi-layered):**
1. The 7" touchscreen provides corrupt EDID data (invalid checksum), so the kernel couldn't detect HDMI audio capabilities
2. Created custom EDID override, but initial version was missing the HDMI Vendor Specific Data Block (VSDB)
3. Without VSDB, kernel treated the output as DVI mode (no audio), even though ELD data was populated
4. The `VC4_HDMI_RAM_PACKET_ENABLE` bit (bit 16 of `HDMI_RAM_PACKET_CONFIG`) was not set in DVI mode
5. On kernel 6.12+, the vc4-hdmi PCM device only exposes `IEC958_SUBFRAME_LE` format, requiring the `iec958` ALSA plugin

**Solution Implemented:**
1. Generated custom EDID at `/lib/firmware/edid/nomadpi-hdmi.bin` with HDMI VSDB (IEEE OUI 0x000C03)
2. Added `drm.edid_firmware=HDMI-A-2:edid/nomadpi-hdmi.bin` to `/boot/cmdline.txt`
3. Configured `/etc/asound.conf` with `iec958` plugin chain for HDMI audio
4. Set HDMI audio as default ALSA output

**Result:** HDMI audio works. VLC plays karaoke videos with audio via HDMI. USB mixer (Yamaha MG-XU) also available as `usbmixer` device.

## 2026-02-15 - VLC Media Player Configuration

**Issue:** VLC launcher icon wasn't working when clicked from desktop.

**Root Cause:** VLC refuses to run as root user for security reasons. Desktop environment runs as root on NomadPi.

**Solution Implemented:**
1. Created wrapper script at `/usr/local/bin/vlc-root-wrapper` that runs VLC as `dietpi` user
2. Added `dietpi` user to `video`, `audio`, and `render` groups
3. Used `xhost +SI:localuser:dietpi` for X11 access (added to LXDE autostart)
4. Modified `/usr/share/applications/vlc.desktop` launcher to use wrapper
5. Wrapper uses `sg render` for GPU access and creates `/run/user/1000` for XDG runtime

**Result:** VLC now launches successfully from desktop icon with video (hardware-accelerated) and audio.

## 2026-02-15 - Device Repurposed for Nomad Karaoke

**Changes Made:**

1. **System Configuration**
   - Changed hostname from `FoxTag1` to `nomadpi` (in /etc/hostname and /etc/hosts)
   - Updated Bluetooth device name from "FoxTag1" to "NomadPi" (via /etc/machine-info)
   - Updated device purpose from FoxTag sticker printing kiosk to Nomad Karaoke live events
   - Device now used for video playback and AV equipment connection at karaoke events

2. **FoxTag Application Removal**
   - Stopped and removed all FoxTag Docker containers (backend, frontend, cloudflared, watchtower)
   - Removed all FoxTag Docker volumes
   - Deleted /opt/foxtag directory (736KB)
   - Removed auto-cd to /opt/foxtag from ~/.bashrc
   - Removed disabled watchdog cron file

3. **Network Configuration Preserved**
   - Tailscale: Continues running (system-level, unaffected by cleanup)
   - Cloudflare Tunnel: Token saved in NETWORK-CONFIG-BACKUP.md for potential reuse
   - WiFi and local network access maintained

4. **Documentation Updated**
   - Created NETWORK-CONFIG-BACKUP.md with Tailscale and Cloudflare tunnel information
   - Renamed FOXTAG1-DETAILS.md to NOMADPI-DETAILS.md
   - Updated CLAUDE.md with new device name and purpose
   - Removed all FoxTag application-specific sections from documentation

5. **Retained Configuration**
   - All hardware specifications remain unchanged
   - Bluetooth, VNC, desktop environment configuration preserved
   - DietPi system configuration unchanged
   - /opt/nomad directory (19GB) untouched - contains NomadBranding and Tracks-PublicShare

**Current State:**
- Clean system with no running Docker containers
- Ready for Nomad Karaoke application installation
- All remote access methods working (Tailscale at 100.66.53.104, local at 192.168.1.84)

## 2026-02-15 - Auto-Deploy from GitHub

**Changes Made:**
1. **Created auto-deploy script** at `/opt/nomad/kjbox/kj-controller/auto-deploy.sh`
   - Polls `origin/main` every 60 seconds via `git fetch`
   - Compares local HEAD to remote; on difference: `git pull` + restart kj-controller
   - Auto-installs new pip dependencies if requirements.txt changes
2. **Created systemd service** `kj-autodeploy.service` (enabled, starts on boot)

**Workflow:** Edit code on Mac > `git push` > Pi auto-deploys within ~60 seconds

## 2026-02-15 - Multi-Folder Media Scanning & Descriptive Downloads

**Changes Made:**
1. **New YouTube download naming** - Files now saved as `{youtube_id}__{channel}__{title}.mp4` instead of random 8-char IDs
2. **Central media index** - Single `media_index.json` replaces per-video `.json` sidecar files
3. **Config file** - `config.json` defines download folder and media folders to scan
4. **Multi-folder recursive scanning** - Scans `/opt/nomad/YTDownloads/`, `/opt/nomad/Tracks-PublicShare/`, and `/root/kjdata/videos/`
5. **Path-based playback** - Play/delete by file path instead of opaque video ID
6. **Rescan button** - UI button to rescan all media folders
7. **Delete restrictions** - Only files in download folder can be deleted from UI
8. **Folder grouping** - Media list shows folder headers when files come from multiple folders
9. **New download location** - YouTube downloads now go to `/opt/nomad/YTDownloads/`

**Media count after initial scan:** 2,434 files from Tracks-PublicShare

## 2026-02-15 - KJ Controller Deployed

**Changes Made:**
1. **Deployed KJ Controller** to `/opt/kj-controller/`
   - Simplified app.py: removed SocketIO/external screen sync (no longer needed)
   - Added audio device switching (HDMI <> USB mixer) via dropdown in web UI
   - VLC instances run as `dietpi` user via `sudo -u dietpi env DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/1000`
   - Flask server on port 5000, karaoke VLC on 8080, filler VLC on 8081

2. **Created systemd service** (`kj-controller.service`)
   - Runs as root, VLC subprocesses as dietpi
   - ExecStartPre grants X11 access (`xhost +SI:localuser:dietpi`) and creates `/run/user/1000`
   - After=graphical.target ensures X11 display is available
   - Restart=always with 5-second delay

3. **Installed dependencies**
   - Installed `python3.11-venv` package (was missing)
   - Created venv at `/opt/kj-controller/venv/`
   - Installed Flask, requests, yt-dlp

4. **Set file permissions**
   - Made `/root/kjdata/` readable by dietpi user (VLC needs access to video/music files)

**Verification:**
- Service running: `systemctl status kj-controller` shows active
- Two VLC processes running as dietpi user
- Flask API responding at `http://192.168.1.84:5000/`
- Web UI accessible from browser on local network

## 2026-02-15 - Bluetooth Configuration

**Changes Made:**
1. **Enabled Bluetooth Pairing**
   - Set `AlwaysPairable = true` in `/etc/bluetooth/main.conf`
   - Device now accepts pairing requests at all times

2. **Permanent Discovery Mode**
   - Set `DiscoverableTimeout = 0` in `/etc/bluetooth/main.conf`
   - Device stays discoverable indefinitely (no 3-minute timeout)
   - "NomadPi" is always visible to nearby Bluetooth devices

3. **Enabled Bluetooth Services**
   - Bluetooth service running and enabled on boot
   - Controller hci0 (Cypress Semiconductor) configured and active

**Current Bluetooth Configuration:**
- Name: NomadPi (updated 2026-02-15)
- Address: E4:5F:01:B5:5D:C3
- Always discoverable and pairable
- Bluetooth 5.0 support

## 2026-02-15 - Display Management & Watchdog Fix

**Issues Resolved:**
- Desktop environment was crashing every 60 seconds
- Multiple X sessions causing display inconsistencies between physical screen, HDMI, and VNC
- Chromium kiosk watchdog running inappropriately in desktop mode

**Changes Made:**
1. **Disabled Chromium Kiosk Watchdog**
   - Removed the kiosk watchdog cron file (previously at `/etc/cron.d/foxtag-watchdog`)
   - Watchdog was designed for kiosk mode only; incompatible with desktop mode

2. **Implemented Single X Session Enforcement**
   - Created `/usr/local/bin/startx-single` wrapper script
   - Modified `/boot/dietpi/dietpi-login` to use wrapper
   - Automatically prevents multiple X servers from running
   - Ensures all displays (physical, HDMI, VNC) stay synchronized

3. **Installed Additional Tools**
   - Installed `scrot` for remote screenshot capability

**Current Configuration:**
- Autostart Mode: 2 (Desktop autologin with LXDE)
- Single X server on `:0`
- All video outputs mirrored/synchronized
- VNC Service Mode shares physical HDMI display
- 7" touchscreen connected via HDMI-2 at 1920x1080 (via custom EDID override)

---

**Note:** This change log was initially generated on 2026-02-15 and is updated as the system configuration changes.
