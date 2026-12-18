# night-clips

Turns the short clips Andrew films on his phone during the Thursday show into one Instagram
carousel (up to 20 clips) on @nomadkaraoke. It honours each singer's media consent and leaves him
to review the result before anything is posted.

The tool runs on the Mac only, never on NomadPC. Spec:
`docs/superpowers/specs/2026-10-14-instagram-night-clips-design.md` (PR 2).

## Setup (once)

```bash
cd tools/night-clips
uv sync                              # installs night-clips + Playwright into .venv
uv run playwright install chromium   # browser used by the publisher
```

Requirements: `ssh nomadpctunnel` works, `dbx-materialize` and `ffmpeg`/`ffprobe` are on PATH.

## Friday workflow

```bash
cd tools/night-clips
uv run night-clips              # last Thursday whose show has ended (Friday → yesterday)
uv run night-clips 2026-10-08   # any night (the show's start date)
```

Options:

| Flag | Effect |
|---|---|
| `--no-open` | Don't open the review page in the browser |
| `--auto-share` | Also click **Share** on Instagram. By default it stops before Share |
| `--port N` | Review server port (default 8765; the next free port is used if it's taken) |
| `--skip-materialize` | Don't download Dropbox placeholders; only clips already on disk are usable |

What it does:

1. **Fetches the night** from the kjbox with `ssh nomadpctunnel curl localhost:5001/history/night-media?night=…`.
   If the kjbox can't be reached it exits, because it never uses cached consent.
2. **Finds the clips** in `~/AB Dropbox/Andrew Beveridge/Camera Uploads`. It picks the `.mp4`/`.mov`
   files whose filename timestamp (the phone's local recording start) falls between 2 hours
   before the first song and 2 hours after the last one (so arrivals, ceremonies and goodbyes are included).
3. **Downloads only those clips** with `dbx-materialize -j 8 -q`. Any failures are listed and the
   rest carry on. Afterwards, free the space in Finder (Dropbox → Make Online-Only).
4. **Probes and thumbnails** each clip. Thumbnails go into `~/.night-clips/<night>/thumbs/`.
5. **Matches each clip** to the song whose play started most recently before the clip. The start is
   `started_at`, when the kjbox began playing the song. `sung_at` is when the KJ marked it Done,
   which is the song's *end*, so it's only used as the start for older nights that have no
   `started_at`. Songs marked Done without ever being played are ignored. A clip is flagged
   **check singer** when it starts within 15s after a song change, when the song started more than
   8 minutes before the clip, or when it starts more than 30s after the song was marked Done
   (something unlogged was on stage). Clips from before the first song are left unassigned.
6. **Pre-selects up to 20 clips** in show order. First it takes the earliest unflagged clip for
   each consenting singer, then fills the remaining slots spread across the night (songs not yet
   shown come first).
7. **Prints a summary** and serves the review page at `http://127.0.0.1:8765/`.

On the review page:

- Click a thumbnail to play the clip inline.
- **Select** toggles a clip. You can't select more than 20. Reorder clips by dragging them in the
  Carousel panel, or with ↑ ↓.
- **Wrong song?** The dropdown on every clip lists the songs either side of it first, then **every song played
  that night**. That includes songs you played straight from the library without a rotation entry
  (marked "▶ played directly"; the kjbox logs them, kjbox v0.152.4+). Nobody is logged on those, so their clips
  are consent unknown until you **+ Add singer**; consent then follows the people you add. A replay of a logged
  song within 15 minutes (e.g. a restart) is not listed separately.
- On a flagged clip, use the dropdown to reassign it to an adjacent song, or to "not a
  performance". Its consent is re-evaluated straight away.
- **Two people singing but only one logged?** Click **+ Add singer** under the card's singers and pick
  or type a name. The list suggests tonight's singers (with their consent) and the names in `[handles]`.
  **×** on a name takes that person out of the clip (shown when there are two or more).
- **Wrong singer on a clip?** Click ✎ next to the singers (on the card or the Carousel row) and type
  who is really in it, separated by `&`. Consent follows the people you add or type: someone who sang that
  night brings their own answer and handle, someone who said no takes the clip out, and anyone else is
  consent unknown (you confirm before publishing) and gets their `[handles]` handle if there is one.
  Empty goes back to the logged singers; changing the clip's song also resets it. Saved in the draft.
  Click **Regenerate** afterwards if you've edited the caption.
- **Other (not singing)**: the dropdown on any clip has "✎ Other…". Write a label (e.g. "Costume contest winners 🏆")
  and the clip becomes selectable regardless of consent data (your call), with the label as its caption line.
  Other clips are never pre-selected and must have a label to publish.
- **The player** has its own seek bar, ⏯ and −5/−1/+1/+5 second buttons (Chrome hides the native timeline on a player
  this narrow). The pink strip under the seek bar is the part that gets posted. Play stays inside that part and loops
  back to its start; seeking by hand can go anywhere, so you can find a new start or end.
- **Cutting any clip**: in the player, **⟦ Start here** cuts off everything before the playhead and **End here ⟧** everything
  after it. Or type **Cut first N s** and **Length N s** on the card. Clips over a minute are capped at 59s from the start
  you choose. **Reset** goes back to the whole clip (or its first 59s). The cut is saved in the draft. A cut from the start of
  the clip is a quick stream copy; a cut from a later start is re-encoded (a few seconds per clip) so it matches the preview exactly.
- **Singers' consent** (side panel) lists everyone logged tonight (and anyone you added to a clip) with the kjbox's
  answer and how many clips they're in. If someone told you in person they're happy to be posted (or not), pick
  **✓ OK to post (told me)** or **✗ Don't post**; **As logged** goes back to the kjbox's answer. Your call covers all of
  that singer's songs tonight, including per-song answers. Turning a logged "no" into OK asks you to confirm. Then click
  **Save & re-select clips**: every clip is re-checked and the pre-selection is rebuilt (Cancel on the prompt keeps your
  picks and order and only drops clips that can no longer be posted). A hand-edited caption is kept; click
  **Regenerate** to pick up the new singers. A "yes" picks up their `[handles]` handle. Saved in the draft
  (`consent_overrides`) for this night only; it never writes back to the kjbox.
- **Instagram handles**: click **+@** (or ✎ next to a handle) on a singer who said yes, on a card or in **Clips per singer**,
  and type their handle. It's saved to `[handles]` in `config.toml` straight away, so future nights get it too. That line is
  updated in place and its comment kept; a new name is added at the end of the table. Tonight's clips and the caption
  use it at once. On this night your edit wins over a handle the singer typed. Empty forgets it. If you've edited the
  caption by hand, click **Regenerate** to pick it up.
- **Singers not yet covered** lists the consenting singers who have a clip but none selected.
- **Clips per singer** counts how many selected clips each singer is in (a duet counts for both), most first, with their @handle. "Other" clips count under their label.
- The **Caption** follows the selection until you edit it by hand. **Regenerate** resets it.
- **Save draft** writes `~/.night-clips/<night>/draft.json`. A rerun restores it.
- **Publish to Instagram…** saves the draft and launches the publisher (see below). Instagram
  refuses a multi-video post if any video is over a minute, so clips longer than 59s are posted as
  a 59s cut (from the start you chose, default the beginning). The cut (stream copy from the start, re-encoded from a later start) is saved to `~/.night-clips/<night>/trimmed/`,
  and the original in Camera Uploads is left alone. The page shows these as `1:03 → 0:59`.
- **Mark as posted** writes `posted.json`. If you then rerun or publish that night again, the tool
  warns you and asks you to confirm.

## How consent is applied

The kjbox resolves every performer on every song to `yes`, `no` or `unknown`. It checks for a
per-song override first (set by the singer or the KJ). If there isn't one, it uses the singer's
answer for the night. If there's no answer either, the result is unknown. A singer the KJ marked
**Film privately, don't post** is always `no`, whatever the per-song answers say; the Singers' consent panel shows
them as "send privately", and **Show excluded** lists their clips so you can find the ones to send. This tool then sorts
each clip into one of four groups:

| Clip state | Rule | On the page |
|---|---|---|
| **eligible** | every performer is `yes` (`postable`) | normal, and can be pre-selected |
| **unknown** | nobody said no, but at least one performer is unknown | greyed. You can select it after a confirm, but it's never pre-selected |
| **excluded** | any performer said `no` (for the night or for this song) | hidden by default ("Show excluded"), and can't be selected |
| **unassigned** | no song matched | can't be selected until it's reassigned |

Flagged clips are never pre-selected, so an uncertain attribution can't slip a non-consenting
singer into the draft. The server checks the selection again on Publish: no excluded or
unassigned clips, at most 20, and unknown clips only with confirmation.

**Fallback (before the per-song consent PR is deployed):** if `/history/night-media` returns 404,
the tool falls back to the Night Log (`/history/night`). Every singer is then treated as consent
**unknown**, and a loud warning is printed and shown on the page. Nothing is pre-selected. Anything
you select there is your own call.

## Publishing (Playwright)

- The publisher uses a persistent Chromium profile at `~/.night-clips/ig-profile`.
- **Login:** the saved session in the profile normally means you're already logged in. When it
  has expired, the tool logs in by itself using `NOMAD_INSTAGRAM_USERNAME`,
  `NOMAD_INSTAGRAM_PASSWORD` and `NOMAD_INSTAGRAM_2FA_SECRET` (the authenticator-app secret; the
  6-digit code is generated with `nightclips/totp.py`). These are set in the nomadkaraoke
  workspace `.envrc` and loaded by direnv. Nothing is ever printed. If they aren't set, or
  Instagram asks for anything else (a suspicious-login check, a captcha, an emailed code), the
  terminal asks you to finish logging in by hand and waits up to 15 minutes.
- **Steps:** Create → Post → upload the selected files in order → "Original" crop → Next → Next →
  caption. It **stops before Share**. Check the order, crop and caption, then click Share
  yourself.
- If anything unexpected happens, it saves a screenshot as `~/.night-clips/<night>/publish-*.png`,
  prints which step failed and leaves the browser where it stopped so you can finish by hand.
  Nothing is retried silently.
- `--auto-share` also clicks Share and waits for Instagram's "shared" confirmation.
- Instagram's web UI changes often. If a step breaks, update the selectors in
  `nightclips/publish.py`. Each step tries the role/accessible name first and an aria-label or text
  fallback after that.

## Publishing to Facebook (Playwright)

The review page has an **Also stage on the Facebook Page** checkbox (on by default). Publish then
opens a second Chromium window (its own profile at `~/.night-clips/fb-profile`) that stages the
**same files, order and caption** on https://www.facebook.com/nomadkaraoke as a photo/video post.

- **Login:** always manual, once. Log in to Facebook in that window. The session is saved in the profile.
  If Facebook shows "Switch Now" for the Page, the tool clicks it so you post as the Page.
  Take your time with any captcha / 2FA / checkpoint: the tool waits (up to 15 minutes) while the window is
  on a login, `two_step_verification` or `checkpoint` page and never navigates away from one mid-login.
- **Steps:** Photo/video -> upload -> caption -> optional location -> Next. It **stops before Post**;
  check the audience, then click Post yourself. `--auto-share` also clicks Post.
- **Location:** set `facebook_location = "The Babylon Kino"` (search text) in `config.toml` and it tries
  "Check in", taking the first result. It is best-effort and never fatal; check the place it picked.
- **Why not rely on Instagram's cross-posting?** Instagram posts made from the web don't reliably carry
  the "also share to Facebook" setting (the Page's Aug-Sep carousels were cross-posted; the October ones weren't).
- `@handles` in the caption are plain text on Facebook (they don't tag). Edit them on the Facebook post if you want tags.
- Failures save `facebook-*.png` in the night's work dir and leave the browser open, like the Instagram step.
- Because it is a normal Page post, it can be boosted straight from Facebook afterwards.

## Config: `~/.night-clips/config.toml`

The tool creates this file with defaults on its first run:

```toml
camera_uploads = "~/AB Dropbox/Andrew Beveridge/Camera Uploads"
kjbox_host = "nomadpctunnel"
max_clips = 20
facebook_location = ""   # search text for Facebook "Check in"; empty = skip

[caption]
header = "Thursday night karaoke 🎤 {date_pretty}"   # {date_pretty} {date} {weekday}
line = "{performers} — {song}"                       # @handle, or the name; duets joined with " & "
footer = "#karaoke #nomadkaraoke"

[handles]                                            # regulars' handles you already know
"Big Dave" = "davethevoice"
```

`[handles]` fills in an Instagram handle for a singer who didn't give one in the singer UI. Names
match the way consent does (case and extra spaces are ignored), so use the name they sign up with.
A handle the singer gave on the night always wins, and nobody is tagged unless they said yes to
photos. An empty `""` means no handle yet. `@name` and `instagram.com/name` links are accepted; an invalid handle stops the run with
an error. Handles set on the review page are written here for you. If you edit the file by hand while the review page is
open, restart `night-clips` and click **Regenerate** on the caption.

## Files

```
~/.night-clips/
  config.toml
  ig-profile/                 # Instagram login (Chromium profile)
  <night>/
    thumbs/*.jpg
    draft.json                # selection, order, caption, manual reassignments
    trimmed/*.mp4             # cut copies: first 59s of long clips, or the start/end you chose
    publish_request.json      # what the publisher was asked to upload
    publish-*.png             # screenshots when a publish step fails
    posted.json               # written by "Mark as posted"
```

## Development

```bash
cd tools/night-clips
uv run pytest
```

The tests use the real 2026-10-08 Night Log (`tests/fixtures/night_2026-10-08.json`) and the 23
Camera Uploads filenames from that night. All 23 clips must match the song in progress at the
moment recording started. The night-media fixture is generated from the Night Log, with a
deterministic yes/no/unknown consent mix.

Modules:

| Module | Job |
|---|---|
| `kjbox.py` | ssh + curl fetch, with the Night Log fallback |
| `clips.py` | scan, window, materialise, probe, thumbnail |
| `match.py` | clip → song matching and flags |
| `select.py` | eligibility, pre-selection, caption |
| `server.py` | review page and JSON API |
| `publish.py` | Playwright publisher (Instagram) |
| `facebook.py` | Playwright publisher (Facebook Page) |
| `cli.py` | the `night-clips` command |
