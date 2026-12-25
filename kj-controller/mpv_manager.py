"""MpvKaraokePlayer: mpv karaoke backend with rubberband pitch shifting.

Implements the `KaraokePlayer` protocol. Filler music is owned by a
shared `FillerVLC` instance (see `filler.py`) that this player does NOT
manage — the coordinator wires it in.

Why mpv: the rubberband audio filter enables glitch-free real-time pitch
shifting (±6 semitones) via IPC. `--ao=alsa` is the default audio path.
When the audio monitor is active, the coordinator flips the audio backend
to 'pipewire' which routes through PulseAudio compat for parec capture.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time

from config import APP_DIR, is_pi
from filler import FillerVLC
from karaoke_player import fade_steps
from mediainfo import probe_media_info
from utils import log_message

STATE_FILE = '/tmp/kj-mpv-state.json'
MPV_SOCKET_PATH = '/tmp/mpv-karaoke.sock'
PITCH_MIN = -6
PITCH_MAX = 6

# Playback-progress verification. A cold 4K file (or slow decode init) can
# leave time-pos at 0 for a few seconds even though audio is fine, so a single
# 3s sample produced false "audio device issue" alarms mid-show. Poll instead:
# succeed the instant time-pos advances, and only flag a problem if it is STILL
# stuck after the full window.
PLAYBACK_VERIFY_TIMEOUT = 10.0   # seconds to wait for time-pos to advance
PLAYBACK_VERIFY_INTERVAL = 0.5   # poll cadence


class MpvKaraokePlayer:
    """Karaoke backend that uses mpv + rubberband via IPC."""

    name = 'mpv'
    supports_pitch = True
    supports_cdg = True  # mpv#3027 closed; may still need per-file testing

    def __init__(self, config, filler: FillerVLC, enabled=None, audio_backend='alsa'):
        self.config = config
        self.enabled = enabled if enabled is not None else (is_pi() or config.get('enable_vlc', False))
        self.filler = filler
        self.process = None
        self.current_path = None
        self.karaoke_volume = config.get('karaoke_volume', 200)
        self.active = False
        self.last_seek_time = 0
        self.last_play_time = 0
        self.audio_error = False
        self.audio_device = config.get('default_audio_device', 'hdmiout')
        self.audio_backend = audio_backend
        self._play_lock = threading.Lock()
        self.on_karaoke_end = None
        # Fired once (with {engine, returncode, song}) when the mpv process is
        # found to have exited unexpectedly, so the coordinator can auto-restart
        # and notify the operator. Reset on each launch().
        self.on_engine_died = None
        self._death_notified = False
        self._socket_dead_count = 0   # debounce for reconnected-mpv liveness checks
        self._last_file_path = None  # actual path of the last play() — for crash Retry
        self._pitch_semitones = 0
        # Original-vocals guide: an isolated-vocals track mixed UNDER the karaoke
        # audio via --lavfi-complex amix, so the existing @rb rubberband (in --af)
        # pitches the combined output. Default 0 = OFF. See docs/AUDIO.md.
        self._vocals_file = None      # resolved guide path for the current song
        self._vocals_volume = 0       # vlc scale 0-256 (0 = off); guide gain = /256
        self._lavfi_active = False    # is a lavfi-complex mix currently set in mpv
        # Master switch for ALL mpv audio processing (rubberband pitch shift AND
        # the original-vocals guide mix). When False (the default) mpv is launched
        # WITHOUT the rubberband filter and the guide is never attached, so the
        # ONLY thing that plays is the raw selected audio track — no mixing or
        # pitch is even possible. Both features share this flag because they both
        # manipulate the mpv audio graph; re-enable by setting
        # `audio_processing_enabled: true` in config.json. supports_pitch (read by
        # describe_renderer → frontend) tracks the flag so the pitch UI hides when
        # off; the vocals slider hides via has_vocals_track (see routes).
        self._audio_processing = bool(config.get('audio_processing_enabled', False))
        self.supports_pitch = self._audio_processing
        # CDG+MP3: mpv's `duration` is the .cdg GRAPHICS stream, which can end
        # before the attached .mp3 audio, making time-pos overshoot the reported
        # total. Remember the external audio path and its probed length so
        # get_status can report the (longer) audible duration instead. The probe
        # runs on a daemon thread; `_song_gen` (bumped on every playback
        # transition, under `_audio_state_lock`) lets a late probe from a prior
        # song detect it is stale and skip writing.
        self._audio_file = None       # external .mp3 attached for a CDG zip
        self._audio_duration = None   # probed audio length in seconds
        self._song_gen = 0            # monotonic playback-transition counter
        self._audio_state_lock = threading.Lock()
        self.ipc_socket_path = MPV_SOCKET_PATH
        self._ipc_lock = threading.Lock()
        self._ipc_request_id = 0
        self._monitor_stop = threading.Event()

    # Protocol surface
    @property
    def volume(self) -> int:
        return self.karaoke_volume

    @property
    def pitch_semitones(self) -> int:
        return self._pitch_semitones

    @property
    def vocals_volume(self) -> int:
        return self._vocals_volume

    @property
    def has_vocals_track(self) -> bool:
        """True when an original-vocals guide is mixed into the current song."""
        return self._vocals_file is not None

    # ── IPC ────────────────────────────────────────────────────────────

    def _send_ipc(self, command):
        """Send a JSON command to mpv's IPC socket and return the parsed reply.

        mpv broadcasts asynchronous event lines (playback-restart, property
        changes, end-file, …) on every client connection, interleaved with
        command replies. We tag each command with a unique request_id and keep
        reading whole lines until the reply carrying THAT id arrives, skipping
        events. The old "read until the first newline" logic could return an
        event by mistake, which surfaced as a spurious None — and the progress
        check misread that as a stalled/silent player. Bounded by the 5s socket
        timeout; returns None on any socket error or timeout.
        """
        with self._ipc_lock:
            self._ipc_request_id += 1
            req_id = self._ipc_request_id
            s = None
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(5)
                s.connect(self.ipc_socket_path)
                msg = json.dumps({"command": command, "request_id": req_id}) + "\n"
                s.sendall(msg.encode())
                buf = b""
                while True:
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            parsed = json.loads(line)
                        except json.JSONDecodeError:
                            continue  # skip a malformed line, keep reading
                        if parsed.get("request_id") == req_id:
                            return parsed
                        # else: async event or stale reply — ignore, read on
                    chunk = s.recv(4096)
                    if not chunk:
                        return None  # socket closed before our reply arrived
                    buf += chunk
            except OSError:
                # socket.timeout is an OSError subclass — treat as no reply
                return None
            finally:
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def _get_property(self, name):
        resp = self._send_ipc(["get_property", name])
        if resp and resp.get("error") == "success":
            return resp.get("data")
        return None

    def _set_property(self, name, value):
        resp = self._send_ipc(["set_property", name, value])
        return resp is not None and resp.get("error") == "success"

    def _audio_add(self, audio_file, mode, timeout=3.0):
        """Attach an external audio track, retrying while the file is still loading.

        A `loadfile ... replace` returns success as soon as the entry is queued,
        NOT when the new file has been demuxed. When we replace a still-actively-
        playing song (e.g. the "Try Another" hot-swap), mpv is mid core-reinit and
        rejects an immediately-following `audio-add` with `error running command`.
        A fresh play from idle (mpv not decoding anything) settles instantly, so
        this only bit the swap path. Poll-retry until the load settles and the add
        takes, bounded by `timeout`. Returns the final IPC reply (or None).
        """
        deadline = time.time() + timeout
        resp = None
        while True:
            resp = self._send_ipc(["audio-add", audio_file, mode])
            if resp is not None and resp.get("error") == "success":
                return resp
            # `error running command` == file not loaded yet; anything else
            # (missing file, bad path) won't fix itself, but a short retry is
            # cheap and still bounded, so treat all failures the same.
            if time.time() >= deadline:
                return resp
            time.sleep(0.1)

    def _mpv_is_running(self):
        return self._get_property("idle-active") is not None

    # ── Volume scale conversion ────────────────────────────────────────

    @staticmethod
    def _vlc_to_mpv_volume(vlc_vol):
        """Convert VLC volume (0-512, 256=100%) to mpv volume (0-200, 100=100%)."""
        return (vlc_vol / 256) * 100

    # ── Video window geometry ──────────────────────────────────────────

    @staticmethod
    def _video_window_args(margin_px, screen_w, screen_h):
        """mpv args placing the karaoke video BELOW a reserved top strip.

        ``margin_px > 0`` reserves a top strip of that height for the scrolling
        ticker and renders the video in a borderless window filling the area
        beneath it, so the ticker no longer composites over the changing 4K
        frame (the measured 4K frame-drop lever). ``margin_px <= 0`` keeps the
        old fullscreen behaviour — a clean rollback path. Validated on device:
        ``mpv --no-border --geometry=1920x1000+0+80`` keeps hwdec=vaapi with 0
        drops (see docs/archive/2026-07-07-perf-layout-fix-plan.md).
        """
        if margin_px and margin_px > 0:
            video_h = max(1, screen_h - margin_px)
            return ['--no-border', f'--geometry={screen_w}x{video_h}+0+{margin_px}']
        return ['--fs']

    # ── State persistence ──────────────────────────────────────────────

    def _save_state(self):
        state = {
            'current_playing_path': self.current_path,
            # Persisted so try_reconnect() can rehydrate the CDG audio-length
            # cache after a controller restart mid-song (else status would fall
            # back to mpv's shorter graphics duration and overshoot again).
            'audio_file': self._audio_file,
        }
        try:
            with open(STATE_FILE, 'w') as f:
                json.dump(state, f)
        except OSError:
            pass

    def _load_state(self):
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}

    # ── Lifecycle ──────────────────────────────────────────────────────

    def launch(self):
        """Start mpv in idle mode with rubberband filter and IPC socket."""
        if not self.enabled:
            return

        if self.process and self.process.poll() is None:
            log_message("mpv karaoke already running.", self.config)
            return

        try:
            os.unlink(self.ipc_socket_path)
        except FileNotFoundError:
            pass

        # Fullscreen, or a borderless window below the reserved ticker strip.
        video_args = self._video_window_args(
            int(self.config.get('video_top_margin_px', 0) or 0),
            int(self.config.get('screen_width', 1920) or 1920),
            int(self.config.get('screen_height', 1080) or 1080),
        )

        # The rubberband filter is only added when audio processing is enabled.
        # With it absent, mpv's audio graph is a straight passthrough of the
        # selected track — no pitch shift or guide mix is possible at all.
        af_args = ['--af=@rb:rubberband'] if self._audio_processing else []

        if self.audio_backend == 'pipewire':
            log_message("Launching mpv karaoke with PulseAudio/PipeWire audio...", self.config)
            command = [
                'mpv', '--idle',
                *video_args,
                '--ao=pulse',
                *af_args,
                f'--input-ipc-server={self.ipc_socket_path}',
                '--really-quiet',
                '--keep-open=no',
                '--no-input-default-bindings',
                '--no-osc',
            ]
        else:
            log_message(
                f"Launching mpv karaoke with audio device 'alsa/{self.audio_device}'...",
                self.config,
            )
            command = [
                'mpv', '--idle',
                *video_args,
                '--ao=alsa',
                f'--audio-device=alsa/{self.audio_device}',
                *af_args,
                f'--input-ipc-server={self.ipc_socket_path}',
                '--really-quiet',
                '--keep-open=no',
                '--no-input-default-bindings',
                '--no-osc',
            ]

        mpv_log = None
        try:
            log_dir = os.path.dirname(self.config.get('log_file', '')) or APP_DIR
            mpv_log = open(os.path.join(log_dir, 'mpv-karaoke.log'), 'a')
            mpv_log.write(f"\n--- mpv karaoke starting at {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
            mpv_log.flush()
            process = subprocess.Popen(
                command, stdout=mpv_log, stderr=mpv_log, start_new_session=True,
            )
            self.process = process
            self._death_notified = False  # re-arm crash detection for this process
            self._socket_dead_count = 0
            log_message(f"mpv karaoke launched with PID {process.pid}.", self.config)
            for _ in range(20):
                time.sleep(0.25)
                if os.path.exists(self.ipc_socket_path):
                    if self._mpv_is_running():
                        break
            else:
                log_message("WARNING: mpv IPC socket not ready after 5 seconds.", self.config)
        except FileNotFoundError:
            log_message("mpv not found — karaoke instance not launched.", self.config)
            if mpv_log:
                mpv_log.close()

    def try_reconnect(self) -> bool:
        """Reattach to an mpv that survived a kj-controller restart.

        Only a *playing* instance is preserved (never cut a singer off mid-song).
        An *idle* instance is torn down so the coordinator launches a fresh one:
        a long-lived mpv can carry audio-graph state (a leftover `lavfi-complex`
        guide mix, an @rb rubberband filter) that this new Python object has no
        record of. A stale `lavfi-complex` referencing an absent `[aid2]` makes
        the next normal `loadfile` abort to idle ("not progressing"), and mpv
        0.37's af/lavfi state cannot be reset in place via IPC once torn down
        (clearing lavfi while no audio track is loaded orphans @rb → silent
        playback; verified on device). Respawning an idle instance costs nothing
        (nothing is playing) and starts every session from a clean graph — the
        same known-good state as a cold boot.
        """
        if not self.enabled:
            return False
        if not os.path.exists(self.ipc_socket_path):
            return False
        idle = self._get_property("idle-active")
        if idle is None:
            return False
        is_idle = idle is True
        if not is_idle:
            saved = self._load_state()
            self.active = True
            self.current_path = saved.get('current_playing_path')
            self.last_play_time = time.time()
            # Reconcile in-memory graph state with mpv's ACTUAL state. A fresh
            # object defaults _lavfi_active=False, but the surviving mpv may be
            # mid-guide-song with a lavfi-complex mix set. Without this, when the
            # guide song ends the next song's play() would skip clearing the
            # stale [aid2] graph and fail to load.
            self._lavfi_active = bool(self._get_property("lavfi-complex"))
            # Rehydrate the CDG audio-length cache. The surviving mpv keeps
            # playing the .cdg graphics + external .mp3, but this fresh object
            # lost the audio path, so get_status would fall back to the shorter
            # graphics `duration` and overshoot. Re-probe in the background if a
            # CDG audio track was active at save time.
            saved_audio = saved.get('audio_file')
            if saved_audio:
                self._begin_audio_probe(saved_audio)
            log_message("Reconnected to existing mpv karaoke (playing).", self.config)
            return True
        log_message(
            "Found idle mpv karaoke on reconnect — respawning fresh for a clean "
            "audio graph (avoids stale lavfi-complex/@rb state).",
            self.config,
        )
        self._teardown_reconnected_idle()
        return False

    def _teardown_reconnected_idle(self):
        """Kill a reconnected (no Popen handle) idle mpv so launch() can replace
        it. Unlike shutdown(), does NOT set the monitor-stop event — no monitor
        runs yet at reconnect time, and launch() + _start_monitor() bring one up
        on the fresh process."""
        self._send_ipc(["quit"])
        time.sleep(0.5)
        # Fallback: if mpv ignored the IPC quit, SIGTERM it by its unique socket
        # arg so we never end up with two mpv instances contending for the audio
        # device / IPC socket path. Best-effort; matches only this mpv.
        try:
            subprocess.run(
                # `--` ends pkill's option parsing so the pattern (which starts
                # with "--") isn't mistaken for flags.
                ["pkill", "-TERM", "-f", "--",
                 f"--input-ipc-server={self.ipc_socket_path}"],
                check=False,
            )
        except Exception as e:
            log_message(f"pkill fallback during idle mpv teardown failed: {e}", self.config)
        time.sleep(0.3)
        try:
            os.unlink(self.ipc_socket_path)
        except FileNotFoundError:
            pass
        self.process = None

    def _reset_audio_length_state(self):
        """Clear the CDG audio-length cache and advance the song generation.

        Called on every playback transition (new song, natural end, stop,
        shutdown). Advancing `_song_gen` lets a late-arriving probe from a prior
        song see its captured generation no longer matches and skip writing.
        """
        with self._audio_state_lock:
            self._audio_file = None
            self._audio_duration = None
            self._song_gen += 1

    def _begin_audio_probe(self, audio_file):
        """Record an attached CDG .mp3 and probe its true length off the hot path.

        Advances the song generation, commits `_audio_file` (so get_status
        prefers the audio length over mpv's graphics `duration`), and spawns the
        background probe under the captured generation. Best-effort — a slow or
        failed probe just leaves the cache unset and get_status falls back.
        """
        with self._audio_state_lock:
            self._audio_file = audio_file
            self._audio_duration = None
            self._song_gen += 1
            gen = self._song_gen
        threading.Thread(
            target=self._probe_audio_duration_async, args=(audio_file, gen),
            daemon=True).start()

    def shutdown(self):
        """Terminate mpv. Used during renderer swap."""
        self._monitor_stop.set()
        self._send_ipc(["quit"])
        time.sleep(0.5)
        proc = self.process
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            log_message("Terminated mpv karaoke.", self.config)
        self.process = None
        self.active = False
        self.current_path = None
        self._pitch_semitones = 0
        self._reset_audio_length_state()
        try:
            os.unlink(self.ipc_socket_path)
        except FileNotFoundError:
            pass

    # ── Pitch control ──────────────────────────────────────────────────

    def set_pitch(self, semitones):
        """Set pitch in semitones. Real-time; no interruption during playback.

        No-op when audio processing is disabled: the rubberband filter isn't in
        mpv's graph, so there is nothing to command and pitch stays at 0."""
        if not self._audio_processing:
            return
        semitones = max(PITCH_MIN, min(PITCH_MAX, int(semitones)))
        self._pitch_semitones = semitones
        if self.active:
            pitch_scale = 2 ** (semitones / 12)
            self._send_ipc(["af-command", "rb", "set-pitch", str(pitch_scale)])

    def _apply_pitch(self):
        """Re-apply current pitch_semitones to the rubberband filter."""
        if not self._audio_processing:
            return
        pitch_scale = 2 ** (self._pitch_semitones / 12)
        self._send_ipc(["af-command", "rb", "set-pitch", str(pitch_scale)])

    # ── Playback control ───────────────────────────────────────────────

    def play(self, file_path, display_path=None, overlay_manager=None, audio_file=None,
             vocals_file=None):
        if not os.path.exists(file_path):
            log_message(f"ERROR: File not found: {file_path}", self.config)
            return

        if not self.enabled:
            log_message(f"mpv disabled — cannot play {os.path.basename(file_path)}", self.config)
            return

        with self._play_lock:
            self.last_play_time = time.time()
            self._last_file_path = file_path  # remembered for crash-Retry
            self.audio_error = False
            self._pitch_semitones = 0  # reset for each new song
            self._vocals_volume = 0    # guide starts OFF each song; KJ raises it live
            self._vocals_file = None
            # Clear any prior song's CDG audio-length cache up front. `_audio_file`
            # is only committed AFTER the external track actually attaches (below),
            # so an aborted loadfile/audio-add never leaves stale audio state.
            self._reset_audio_length_state()

            if display_path is not None:
                self.current_path = display_path
            if overlay_manager is not None:
                overlay_manager.set_karaoke_playing(True)

            # If the previous song had an original-vocals mix, clear it BEFORE
            # loading the next file. Clearing while the old graph's aid2 still
            # exists keeps the @rb audio filter healthy; clearing AFTER loadfile
            # (aid2 gone) breaks af-command rb -> pitch (verified on mpv 0.37).
            # Only touched when a guide was active, so normal->normal playback is
            # unchanged.
            if self._lavfi_active:
                self._send_ipc(["set_property", "lavfi-complex", ""])
                self._lavfi_active = False

            resp = self._send_ipc(["loadfile", file_path, "replace"])
            if resp is None or resp.get("error") != "success":
                log_message(f"ERROR: mpv failed to load {file_path}", self.config)
                self.audio_error = True
                if overlay_manager is not None:
                    overlay_manager.set_karaoke_playing(False)
                self.current_path = None
                return

            # For a CDG zip, file_path is the .cdg (graphics); attach the matching
            # .mp3 as an external audio track. `audio-add` is used rather than a
            # loadfile option because the loadfile options-arg position differs
            # between mpv 0.37 and 0.38+, whereas `audio-add` is stable across
            # versions and needs no value escaping (path is a discrete IPC arg).
            if audio_file:
                aresp = self._audio_add(audio_file, "select")
                if aresp is None or aresp.get("error") != "success":
                    # A CDG .cdg has no audio of its own, so without the mp3 this
                    # would play silent video. Abort rather than start a song the
                    # singer can't hear.
                    log_message(
                        f"ERROR: mpv failed to attach audio {audio_file}", self.config)
                    self._send_ipc(["stop"])
                    self.audio_error = True
                    if overlay_manager is not None:
                        overlay_manager.set_karaoke_playing(False)
                    self.current_path = None
                    return
                # Attach succeeded — safe to record the audio path and probe its
                # real length so get_status prefers it over mpv's graphics duration.
                self._begin_audio_probe(audio_file)
            elif self._audio_processing and vocals_file and os.path.exists(vocals_file):
                # Original-vocals guide (NOMAD masters): attach the isolated-vocals
                # track WITHOUT selecting it (the video's own audio stays aid1, the
                # guide becomes aid2), then mix them via lavfi-complex. The @rb
                # rubberband in --af pitches the combined [ao] output, so pitch
                # control is unchanged. Best-effort: a failed attach falls back to
                # normal playback (guide simply absent), never aborts the song.
                # Gated on _audio_processing so that when audio processing is
                # disabled the guide is NEVER attached — mpv plays only the raw
                # selected track (see __init__ / audio_processing_enabled).
                gresp = self._audio_add(vocals_file, "auto")
                if gresp is not None and gresp.get("error") == "success":
                    self._vocals_file = vocals_file
                    self._apply_vocals_mix()
                else:
                    log_message(
                        f"WARNING: could not attach vocals guide "
                        f"{os.path.basename(vocals_file)} — normal playback",
                        self.config)

            time.sleep(0.5)
            mpv_vol = self._vlc_to_mpv_volume(self.karaoke_volume)
            self._set_property("volume", mpv_vol)

            self.active = True
            self._save_state()
            log_message(f"Playback started for {os.path.basename(file_path)}.", self.config)

        threading.Thread(target=self._verify_playback_progress, daemon=True).start()

    def _probe_audio_duration_async(self, audio_file, gen):
        """Probe the attached .mp3's real length and cache it for get_status.

        For a CDG zip mpv's `duration` is the .cdg graphics stream, which often
        ends before the audio (a lyric-free outro), so time-pos overshoots the
        reported total. ffprobe gives the true audible length. Runs in a daemon
        thread; a slow/failed probe simply leaves the cache unset. The result is
        applied only if `gen` still matches the current song generation, so a
        probe that finishes after the song was replaced/stopped is discarded.
        """
        try:
            info = probe_media_info(audio_file)
            dur = info.get("duration") if info else None
        except Exception as exc:  # ffprobe missing/hung/garbled — never fatal
            log_message(f"WARNING: could not probe audio length for "
                        f"{os.path.basename(audio_file)}: {exc}", self.config)
            return
        if not dur or dur <= 0:
            return
        # Atomic compare-and-store: reject a stale probe from a prior song.
        with self._audio_state_lock:
            if self._song_gen == gen:
                self._audio_duration = int(dur)

    def _verify_playback_progress(self):
        """Confirm playback is actually advancing after a play().

        Polls time-pos rather than taking a single 3s sample: a cold 4K file or
        a slow decode init can leave time-pos at 0 for a few seconds even though
        audio is fine, and the one-shot check turned that into false "audio
        device issue" banners mid-show. Succeeds the moment time-pos advances;
        only flags a problem if it is STILL stuck after the full window. Runs in
        a daemon thread; exits quietly if the song was stopped/replaced.
        """
        deadline = time.time() + PLAYBACK_VERIFY_TIMEOUT
        while time.time() < deadline:
            time.sleep(PLAYBACK_VERIFY_INTERVAL)
            if not self.active:
                return
            time_pos = self._get_property("time-pos")
            if time_pos is not None and time_pos > 0:
                self.audio_error = False
                return
            # mpv drops back to idle when it can't open the file at all (e.g.
            # "Failed to recognize file format"). The song will never start, so
            # say so now instead of after the full window: the KJ is staring at
            # a blank screen and needs to pick another version.
            if time_pos is None and self._get_property("idle-active") is True:
                log_message(
                    f"ERROR: mpv could not open {os.path.basename(self._last_file_path or '')}"
                    " — nothing is playing; pick another version",
                    self.config,
                )
                self.audio_error = True
                return
        if not self.active:
            return
        log_message(
            f"WARNING: mpv not progressing after {PLAYBACK_VERIFY_TIMEOUT:.0f}s "
            "— possible playback/audio issue",
            self.config,
        )
        self.audio_error = True

    def stop(self):
        # Serialize against play() (which holds _play_lock across its whole
        # loadfile→audio-add→commit sequence). Without this, a stop() that lands
        # mid-startup of the NEXT song (double-click skip, client retry, or a
        # stop racing auto-advance) could blank the audio-length state that
        # play() just committed for a genuinely-active song — silently
        # reintroducing the CDG overshoot for that song. stop() is never called
        # while _play_lock is already held (fadeout's stop() runs on its own
        # thread), so this cannot deadlock. Lock order matches play():
        # _play_lock → _audio_state_lock (inside _reset_audio_length_state).
        with self._play_lock:
            self._send_ipc(["stop"])
            self.active = False
            self.current_path = None
            self.audio_error = False
            self._vocals_file = None
            self._vocals_volume = 0
            self._reset_audio_length_state()
            self._save_state()

    def set_vocals_volume(self, vlc_level):
        """Set the original-vocals guide level (vlc scale 0-256; 0 = off).
        Rebuilds the lavfi-complex mix live when a guide is active; otherwise
        just remembers the level for the next guide song.

        No-op when audio processing is disabled — no guide is ever attached, so
        the level stays 0 and no filter graph is built."""
        if not self._audio_processing:
            return
        self._vocals_volume = max(0, min(256, int(vlc_level)))
        if self.active and self._vocals_file:
            self._apply_vocals_mix()

    def _resolve_mix_track_ids(self):
        """Resolve (instrumental_aid, guide_aid) from mpv's live track-list.

        The instrumental is the master's own EMBEDDED audio (external=False);
        the guide is the EXTERNAL track we attached via audio-add. mpv does NOT
        guarantee embedded audio gets a lower ``id`` than an external track —
        on a "replace" loadfile the prior song's external track can retain aid1
        and the new embedded audio becomes aid2. Hardcoding [aid1]=instrumental
        / [aid2]=guide therefore muted the WRONG track (only vocals audible),
        so we read the actual IDs each time we build the graph. Either may be
        None if a track isn't present yet. See docs/AUDIO.md."""
        tl = self._get_property("track-list") or []
        instrumental_aid = guide_aid = None
        for t in tl:
            if t.get("type") != "audio":
                continue
            if t.get("external"):
                if guide_aid is None:
                    guide_aid = t.get("id")
            elif instrumental_aid is None:
                instrumental_aid = t.get("id")
        return instrumental_aid, guide_aid

    def _apply_vocals_mix(self):
        """(Re)build the lavfi-complex graph mixing the guide under the karaoke
        (instrumental) audio. Track IDs are resolved live (NOT assumed aid1/aid2
        — mpv's numbering is non-deterministic across replaces). Guide gain
        0..1 from _vocals_volume/256. Rubberband is NOT in the graph — the
        global @rb filter in --af pitches the mixed [ao] output, so pitch stays
        shared and its control path is unchanged."""
        if not self._audio_processing or not self._vocals_file:
            return
        instrumental_aid, guide_aid = self._resolve_mix_track_ids()
        if instrumental_aid is None or guide_aid is None:
            # Can't safely build the mix without both tracks. Clear any stale
            # graph so the instrumental is never left muted, and fall back to
            # normal playback (guide simply absent) rather than risk silence.
            log_message(
                f"WARNING: vocals-mix skipped — could not resolve both tracks "
                f"(instrumental={instrumental_aid}, guide={guide_aid}); "
                f"normal playback", self.config)
            if self._lavfi_active:
                self._set_property("lavfi-complex", "")
                self._lavfi_active = False
            return
        gain = max(0.0, min(1.0, self._vocals_volume / 256.0))
        graph = (f"[aid{guide_aid}]volume={gain:.4f}[gv];"
                 f"[aid{instrumental_aid}][gv]amix=inputs=2:normalize=0[ao]")
        self._set_property("lavfi-complex", graph)
        self._lavfi_active = True

    def seek(self, seconds):
        self.last_seek_time = time.time()
        self._send_ipc(["seek", int(seconds), "absolute"])

    def pause_resume(self):
        current = self._get_property("pause")
        if current is None:
            return None
        new_state = not current
        self._set_property("pause", new_state)
        return new_state

    def set_volume(self, vlc_level):
        self.karaoke_volume = int(vlc_level)
        mpv_vol = self._vlc_to_mpv_volume(vlc_level)
        self._set_property("volume", mpv_vol)

    def fadeout(self, duration_s=3.0):
        """Fade mpv volume to 0 over duration_s, stop, restore configured volume."""
        saved_volume = self.karaoke_volume
        steps = fade_steps(duration_s)
        delay = duration_s / steps
        mpv_start = self._vlc_to_mpv_volume(saved_volume)

        def _do():
            for i in range(steps + 1):
                vol = mpv_start * (1 - i / steps)
                self._set_property("volume", vol)
                time.sleep(delay)
            self.stop()
            self.karaoke_volume = saved_volume
            log_message(f"Fadeout complete, volume restored to {saved_volume}.", self.config)

        threading.Thread(target=_do, daemon=True).start()

    def get_status(self):
        if not self.active:
            return {"state": "stopped", "time": 0, "length": 0}

        paused = self._get_property("pause")
        time_pos = self._get_property("time-pos")
        duration = self._get_property("duration")

        if paused is None and time_pos is None:
            return {"state": "stopped", "time": 0, "length": 0}

        length = int(duration or 0)
        # CDG+MP3: mpv's `duration` is the .cdg graphics stream, which can be
        # shorter than the attached .mp3 audio (making time-pos overshoot the
        # total). Prefer the probed audio length so the readout never exceeds
        # its own duration. Falls back to mpv's value until the probe resolves.
        if self._audio_file and self._audio_duration and self._audio_duration > length:
            length = self._audio_duration

        return {
            "state": "paused" if paused else "playing",
            "time": int(time_pos or 0),
            "length": length,
        }

    # Properties the perf monitor reads each tick (fetched in ONE round-trip).
    _PERF_PROPS = (
        "estimated-vf-fps", "container-fps", "estimated-display-fps",
        "frame-drop-count", "decoder-frame-drop-count", "vo-delayed-frame-count",
        "hwdec-current", "video-codec", "width", "height",
    )

    def _get_properties(self, names):
        """Fetch several properties over a SINGLE socket round-trip.

        Returns {name: value_or_None}. This is the cheap path for the 1 Hz perf
        sampler: one connect + one lock acquisition for the whole set, instead of
        N separate `_get_property` calls each taking `_ipc_lock`. Never raises.
        """
        out = {n: None for n in names}
        # Reserve a contiguous block of request ids UNDER the lock, then do all
        # socket I/O OUTSIDE it. Holding _ipc_lock across the recv loop (up to the
        # 3s timeout) would block real-time playback commands — seek/pause/volume/
        # pitch — that share the same lock, defeating the point of the monitor.
        # Each call opens its own mpv client socket, so replies never interleave
        # across callers; only the shared _ipc_request_id needs protection.
        with self._ipc_lock:
            base = self._ipc_request_id
            self._ipc_request_id += len(names)
        id_to_name = {base + 1 + i: n for i, n in enumerate(names)}
        s = None
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(3)
            s.connect(self.ipc_socket_path)
            for rid, n in id_to_name.items():
                s.sendall((json.dumps(
                    {"command": ["get_property", n], "request_id": rid}) + "\n").encode())
            pending = set(id_to_name)
            buf = b""
            deadline = time.time() + 3
            while pending and time.time() < deadline:
                try:
                    chunk = s.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    rid = msg.get("request_id")
                    if rid in id_to_name:
                        if msg.get("error") == "success":
                            out[id_to_name[rid]] = msg.get("data")
                        pending.discard(rid)
        except OSError:
            pass
        finally:
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        return out

    def get_perf(self):
        """Perf snapshot for the monitor. Idle-shaped dict when nothing plays.

        Never raises — a dead socket just yields None fields.
        """
        if not self.active:
            return {"playing": False}
        p = self._get_properties(self._PERF_PROPS)
        return {
            "playing": True,
            "render_fps": p.get("estimated-vf-fps"),
            "container_fps": p.get("container-fps"),
            "display_fps": p.get("estimated-display-fps"),
            "hwdec": p.get("hwdec-current"),
            "codec": p.get("video-codec"),
            "width": p.get("width"),
            "height": p.get("height"),
            "vo_drops": p.get("frame-drop-count"),
            "decoder_drops": p.get("decoder-frame-drop-count"),
            "delayed": p.get("vo-delayed-frame-count"),
            "vlc_displayed": None,
            "vlc_lost": None,
        }

    def ensure_released(self) -> bool:
        """Force mpv to fully idle and release the ALSA device.

        mpv emits end-file ~350ms before it actually closes ALSA. Callers
        reclaiming the audio device (e.g. filler fade_in) must wait for
        this. See docs/AUDIO.md § Filler Audio Handoff.
        """
        self._send_ipc(["stop"])
        deadline = time.time() + 1.0
        while time.time() < deadline:
            if self._get_property("idle-active") is True:
                break
            time.sleep(0.02)
        # idle-active flips true slightly before ALSA draining completes
        time.sleep(0.15)
        return True

    # ── Monitor ────────────────────────────────────────────────────────

    def _notify_if_dead(self):
        """Detect an unexpected mpv exit (crash) and fire on_engine_died once.

        Uses the Popen exit code as the unambiguous signal: `poll()` is None
        while alive, an int once the process has exited (negative = killed by
        that signal, e.g. -11 SIGSEGV). A death during an intentional
        shutdown/restart (`_monitor_stop` set) is expected and ignored, so this
        only fires for genuine crashes — not normal song-end (an event on a
        live socket) or a transient IPC blip (process still alive).

        Returns True if a fresh death was detected (the caller should stop
        monitoring — recovery will start a new player + monitor).
        """
        if self._monitor_stop.is_set() or self._death_notified:
            return False
        proc = self.process
        if proc is not None:
            if proc.poll() is None:
                self._socket_dead_count = 0
                return False
            code = proc.returncode            # spawned process exited → dead
        else:
            # Reconnected (no Popen handle, e.g. mpv survived a service
            # restart): use socket liveness, debounced so a transient IPC blip
            # during a restart isn't mistaken for a crash.
            if self._mpv_is_running():
                self._socket_dead_count = 0
                return False
            self._socket_dead_count += 1
            if self._socket_dead_count < 2:
                return False
            code = None
        self._death_notified = True
        # The engine is gone — it isn't playing anything. Clear playing-state so
        # /status doesn't report a stale song during recovery, and only offer a
        # Retry song if it actually died mid-playback (not an idle crash).
        was_active = self.active
        self.active = False
        song = self.current_path if was_active else None
        file_path = self._last_file_path if was_active else None
        log_message(
            f"mpv engine died unexpectedly (exit {code}) — signalling recovery.",
            self.config,
        )
        cb = self.on_engine_died
        if cb:
            try:
                cb({'engine': self.name, 'returncode': code,
                    'song': song, 'file_path': file_path})
            except Exception as e:
                log_message(f"on_engine_died callback error: {e}", self.config)
        return True

    def monitor(self):
        """Listen for mpv IPC events; fire on_karaoke_end on EOF.

        Uses a persistent socket connection. Falls back to polling if the
        socket can't be established. Exits cleanly when _monitor_stop is set.
        """
        while not self._monitor_stop.is_set():
            try:
                self._monitor_via_events()
            except Exception as e:
                log_message(
                    f"mpv monitor event loop error: {e}, falling back to polling",
                    self.config,
                )
                self._monitor_via_polling()
            if self._monitor_stop.is_set():
                return

    def _monitor_via_events(self):
        while not self._monitor_stop.is_set():
            # A dead mpv process surfaces here as a missing/refused socket or a
            # recv EOF; confirm via the exit code and hand off to recovery.
            if self._notify_if_dead():
                return
            if not os.path.exists(self.ipc_socket_path):
                time.sleep(2)
                continue

            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(5)
                s.connect(self.ipc_socket_path)
                s.settimeout(None)
            except OSError:
                time.sleep(2)
                continue

            log_message("mpv monitor connected to IPC socket.", self.config)
            buf = b""
            try:
                while not self._monitor_stop.is_set():
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            msg = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("event") == "end-file" and msg.get("reason") == "eof":
                            self._handle_karaoke_ended()
            except OSError:
                pass
            finally:
                s.close()
                time.sleep(1)

    def _monitor_via_polling(self):
        while not self._monitor_stop.is_set():
            if self._notify_if_dead():
                return
            time.sleep(2)
            if not self.active:
                continue

            if time.time() - self.last_seek_time < 5:
                continue
            if time.time() - self.last_play_time < 5:
                continue

            idle = self._get_property("idle-active")
            if idle is True:
                self._handle_karaoke_ended()

    def _handle_karaoke_ended(self):
        if not self.active:
            return
        log_message("Karaoke video finished playing.", self.config)
        self.active = False
        self.current_path = None
        self._pitch_semitones = 0
        self._reset_audio_length_state()
        self._save_state()
        # Ensure ALSA is released BEFORE filler reclaims it (mpv race fix)
        self.ensure_released()
        if self.on_karaoke_end:
            try:
                self.on_karaoke_end()
            except Exception:
                pass
