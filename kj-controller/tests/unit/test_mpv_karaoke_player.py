"""Tests for MpvKaraokePlayer: IPC, pitch, playback, ensure_released race fix."""

import pytest

from filler import FillerVLC
from mpv_manager import MpvKaraokePlayer, PITCH_MIN, PITCH_MAX


@pytest.fixture
def player(mock_config, mocker):
    """Fresh MpvKaraokePlayer with its FillerVLC (disabled — no real processes)."""
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=False)
    return p


# --- Identity & capabilities ---

def test_name(player):
    assert player.name == 'mpv'


def test_supports_pitch(player):
    assert player.supports_pitch is True


def test_supports_cdg(player):
    assert player.supports_cdg is True


# --- Initial state ---

def test_initial_state(player):
    assert player.current_path is None
    assert player.active is False
    assert player.karaoke_volume == 200
    assert player.pitch_semitones == 0
    assert player.audio_error is False
    assert player.audio_device == 'hdmiout'
    assert player.audio_backend == 'alsa'


def test_karaoke_volume_from_config(mock_config):
    mock_config['karaoke_volume'] = 150
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=False)
    assert p.karaoke_volume == 150


# --- Volume scale conversion ---

def test_vlc_to_mpv_volume_100():
    assert MpvKaraokePlayer._vlc_to_mpv_volume(256) == 100.0


def test_vlc_to_mpv_volume_0():
    assert MpvKaraokePlayer._vlc_to_mpv_volume(0) == 0.0


def test_vlc_to_mpv_volume_200():
    assert MpvKaraokePlayer._vlc_to_mpv_volume(512) == 200.0


def test_vlc_to_mpv_volume_50():
    assert MpvKaraokePlayer._vlc_to_mpv_volume(128) == 50.0


# --- Pitch ---

def test_set_pitch_stores_value(player):
    player.set_pitch(3)
    assert player.pitch_semitones == 3


def test_set_pitch_clamps_max(player):
    player.set_pitch(10)
    assert player.pitch_semitones == PITCH_MAX


def test_set_pitch_clamps_min(player):
    player.set_pitch(-10)
    assert player.pitch_semitones == PITCH_MIN


def test_set_pitch_sends_ipc_only_if_active(player, mocker):
    send = mocker.patch.object(player, '_send_ipc')
    player.active = False
    player.set_pitch(2)
    send.assert_not_called()

    player.active = True
    player.set_pitch(3)
    send.assert_called_once()


# --- ensure_released (mpv race fix) ---

def test_ensure_released_sends_stop_and_polls(player, mocker):
    send = mocker.patch.object(player, '_send_ipc', return_value={'error': 'success'})
    # idle-active becomes true on 3rd poll
    mocker.patch.object(player, '_get_property', side_effect=[False, False, True])
    sleep = mocker.patch('mpv_manager.time.sleep')

    player.ensure_released()

    send.assert_called_with(["stop"])
    # final 150ms buffer sleep
    sleep_args = [c.args[0] for c in sleep.call_args_list]
    assert 0.15 in sleep_args


def test_ensure_released_respects_timeout(player, mocker):
    mocker.patch.object(player, '_send_ipc')
    mocker.patch.object(player, '_get_property', return_value=False)
    fake_time = [100.0]
    mocker.patch('mpv_manager.time.sleep', side_effect=lambda _: fake_time.__setitem__(0, fake_time[0] + 0.02))
    mocker.patch('mpv_manager.time.time', side_effect=lambda: fake_time[0])
    # Should bail out after ~1s even if idle never true
    assert player.ensure_released() is True


# --- pause_resume ---

def test_pause_resume_toggles(player, mocker):
    mocker.patch.object(player, '_get_property', return_value=False)
    set_prop = mocker.patch.object(player, '_set_property')
    result = player.pause_resume()
    assert result is True  # now paused
    set_prop.assert_called_with("pause", True)


def test_pause_resume_returns_none_on_error(player, mocker):
    mocker.patch.object(player, '_get_property', return_value=None)
    assert player.pause_resume() is None


# --- seek ---

def test_seek_updates_timestamp(player, mocker):
    import time as real_time
    mocker.patch.object(player, '_send_ipc')
    before = real_time.time()
    player.seek(42)
    assert player.last_seek_time >= before


# --- stop ---

def test_stop_clears_state(player, mocker):
    send = mocker.patch.object(player, '_send_ipc')
    player.active = True
    player.current_path = '/some/song.mp4'
    player._audio_file = '/some/song.mp3'
    player._audio_duration = 252
    gen_before = player._song_gen
    player.stop()
    send.assert_called_with(["stop"])
    assert player.active is False
    assert player.current_path is None
    # CDG audio-length cache is cleared and the generation advances so any
    # in-flight probe is discarded.
    assert player._audio_file is None
    assert player._audio_duration is None
    assert player._song_gen == gen_before + 1


# --- play ---

def test_play_missing_file_no_op(player, mocker):
    send = mocker.patch.object(player, '_send_ipc')
    player.enabled = True
    player.play('/does/not/exist.mp4')
    send.assert_not_called()


def test_play_disabled_no_op(player, mocker, tmp_path):
    f = tmp_path / "song.mp4"
    f.write_text("")
    send = mocker.patch.object(player, '_send_ipc')
    player.enabled = False
    player.play(str(f))
    send.assert_not_called()


def test_play_loadfile_failure_rollback(player, mocker, tmp_path):
    f = tmp_path / "song.mp4"
    f.write_text("")
    player.enabled = True
    overlay = mocker.Mock()
    mocker.patch.object(
        player, '_send_ipc', return_value={'error': 'loading failed'},
    )
    player.play(str(f), display_path=str(f), overlay_manager=overlay)
    # Must mark audio_error and clear overlay
    assert player.audio_error is True
    overlay.set_karaoke_playing.assert_any_call(False)


def test_play_without_audio_file_sends_plain_loadfile(player, mocker, tmp_path):
    f = tmp_path / "song.mp4"
    f.write_text("")
    player.enabled = True
    send = mocker.patch.object(player, '_send_ipc', return_value={'error': 'success'})
    player.play(str(f))
    calls = [c.args[0] for c in send.call_args_list]
    assert calls[0] == ["loadfile", str(f), "replace"]
    # No external audio is attached for an ordinary (non-CDG) file.
    assert not any(c and c[0] == "audio-add" for c in calls)


def test_play_aborts_when_audio_add_fails(player, mocker, tmp_path):
    # A CDG .cdg has no audio; if the mp3 can't attach, don't start a silent song.
    cdg = tmp_path / "song.cdg"
    cdg.write_text("")
    mp3 = tmp_path / "song.mp3"
    mp3.write_text("")
    player.enabled = True
    overlay = mocker.Mock()
    import itertools
    mocker.patch("mpv_manager.time.sleep")  # don't burn the retry backoff for real
    # Advance the clock each call so the bounded retry deadline trips quickly
    # instead of busy-looping for the full real 3s.
    mocker.patch("mpv_manager.time.time", side_effect=itertools.count().__next__)

    def fake_ipc(cmd):
        if cmd and cmd[0] == "audio-add":
            return {"error": "no audio track"}
        return {"error": "success"}

    mocker.patch.object(player, '_send_ipc', side_effect=fake_ipc)
    player.play(str(cdg), audio_file=str(mp3), overlay_manager=overlay)
    assert player.audio_error is True
    overlay.set_karaoke_playing.assert_any_call(False)
    assert player.current_path is None


def test_audio_add_retries_until_file_loaded(player, mocker):
    # A `loadfile replace` on a still-playing song leaves mpv mid-reinit; the
    # first few `audio-add` calls come back "error running command" until the
    # new file settles. The retry must ride that out rather than abort (the
    # "Try Another" hot-swap bug that killed playback completely).
    mocker.patch("mpv_manager.time.sleep")  # no real backoff in the test
    attempts = []

    def fake_ipc(cmd):
        attempts.append(cmd)
        # Fail the first two audio-adds, succeed on the third.
        n = sum(1 for c in attempts if c and c[0] == "audio-add")
        if cmd and cmd[0] == "audio-add" and n < 3:
            return {"error": "running command"}
        return {"error": "success"}

    mocker.patch.object(player, '_send_ipc', side_effect=fake_ipc)
    resp = player._audio_add("/tmp/song.mp3", "select")
    assert resp["error"] == "success"
    assert sum(1 for c in attempts if c and c[0] == "audio-add") == 3


def test_audio_add_gives_up_after_timeout(player, mocker):
    # A genuinely unattachable file must still return the failure (bounded retry),
    # so play() can abort instead of starting a silent song.
    mocker.patch("mpv_manager.time.sleep")
    # Advance the clock deterministically so the deadline is hit after a few tries.
    mocker.patch("mpv_manager.time.time", side_effect=[0.0, 0.1, 0.2, 0.3, 0.4, 0.5])
    send = mocker.patch.object(player, '_send_ipc',
                               return_value={"error": "running command"})
    resp = player._audio_add("/tmp/missing.mp3", "select", timeout=0.3)
    assert resp["error"] == "running command"
    assert send.call_count >= 2  # retried before giving up


def test_play_with_audio_file_attaches_external_audio(player, mocker, tmp_path):
    # mpv renders CDG graphics only when handed the .cdg directly; the matching
    # mp3 is attached afterwards as an external audio track via `audio-add`
    # (stable across mpv versions; the loadfile options-arg position is not).
    cdg = tmp_path / "song.cdg"
    cdg.write_text("")
    mp3 = tmp_path / "song.mp3"
    mp3.write_text("")
    player.enabled = True
    send = mocker.patch.object(player, '_send_ipc', return_value={'error': 'success'})
    player.play(str(cdg), audio_file=str(mp3))
    calls = [c.args[0] for c in send.call_args_list]
    # The .cdg is loaded with a plain loadfile (no options string)...
    assert calls[0] == ["loadfile", str(cdg), "replace"]
    # ...then the mp3 is attached and selected as an external audio track.
    assert ["audio-add", str(mp3), "select"] in calls
    assert calls.index(["audio-add", str(mp3), "select"]) > 0


# --- _handle_karaoke_ended: race fix wired up ---

def test_handle_karaoke_ended_calls_ensure_released_before_callback(player, mocker):
    player.active = True
    ensure_released = mocker.patch.object(player, 'ensure_released')
    mocker.patch.object(player, '_save_state')
    call_order = []
    ensure_released.side_effect = lambda: call_order.append('ensure_released')
    player.on_karaoke_end = lambda: call_order.append('callback')
    player._audio_file = '/some/song.mp3'
    player._audio_duration = 201
    player._handle_karaoke_ended()
    # ensure_released must run BEFORE on_karaoke_end, else filler reclaims ALSA
    # while mpv is still draining
    assert call_order == ['ensure_released', 'callback']
    # natural EOF clears the CDG audio-length cache so _save_state does not
    # persist a stale audio path
    assert player._audio_file is None
    assert player._audio_duration is None


def test_handle_karaoke_ended_noop_when_inactive(player, mocker):
    player.active = False
    ensure = mocker.patch.object(player, 'ensure_released')
    cb = mocker.Mock()
    player.on_karaoke_end = cb
    player._handle_karaoke_ended()
    ensure.assert_not_called()
    cb.assert_not_called()


# --- Audio backend ---

def test_launch_alsa_command(mock_config, mocker):
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True, audio_backend='alsa')
    p.audio_device = 'hdmiout'
    mocker.patch('os.unlink', side_effect=FileNotFoundError)
    mocker.patch('builtins.open', mocker.mock_open())
    mock_popen = mocker.patch('subprocess.Popen')
    mock_popen.return_value.pid = 12345
    mocker.patch('os.path.exists', return_value=False)
    mocker.patch('mpv_manager.time.sleep')
    p.launch()
    args = mock_popen.call_args[0][0]
    assert '--ao=alsa' in args
    assert '--audio-device=alsa/hdmiout' in args
    assert '--ao=pulse' not in args


def test_launch_pipewire_command(mock_config, mocker):
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True, audio_backend='pipewire')
    mocker.patch('os.unlink', side_effect=FileNotFoundError)
    mocker.patch('builtins.open', mocker.mock_open())
    mock_popen = mocker.patch('subprocess.Popen')
    mock_popen.return_value.pid = 12345
    mocker.patch('os.path.exists', return_value=False)
    mocker.patch('mpv_manager.time.sleep')
    p.launch()
    args = mock_popen.call_args[0][0]
    assert '--ao=pulse' in args
    assert '--ao=alsa' not in args


# --- Reserved-strip video geometry (4K frame-drop lever) ---

def test_video_window_args_fullscreen_when_no_margin():
    # margin 0 => old fullscreen behaviour (clean rollback path).
    assert MpvKaraokePlayer._video_window_args(0, 1920, 1080) == ['--fs']


def test_video_window_args_windowed_with_margin():
    # margin>0 => borderless window BELOW a reserved top strip.
    assert MpvKaraokePlayer._video_window_args(80, 1920, 1080) == \
        ['--no-border', '--geometry=1920x1000+0+80']


def test_video_window_args_negative_margin_is_fullscreen():
    assert MpvKaraokePlayer._video_window_args(-5, 1920, 1080) == ['--fs']


def _patch_launch(mocker):
    mocker.patch('os.unlink', side_effect=FileNotFoundError)
    mocker.patch('builtins.open', mocker.mock_open())
    mock_popen = mocker.patch('subprocess.Popen')
    mock_popen.return_value.pid = 12345
    mocker.patch('os.path.exists', return_value=False)
    mocker.patch('mpv_manager.time.sleep')
    return mock_popen


def test_launch_windowed_when_margin_configured(mock_config, mocker):
    mock_config['video_top_margin_px'] = 80
    mock_config['screen_width'] = 1920
    mock_config['screen_height'] = 1080
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True, audio_backend='alsa')
    mock_popen = _patch_launch(mocker)
    p.launch()
    args = mock_popen.call_args[0][0]
    assert '--no-border' in args
    assert '--geometry=1920x1000+0+80' in args
    assert '--fs' not in args


def test_launch_fullscreen_when_margin_zero(mock_config, mocker):
    mock_config['video_top_margin_px'] = 0
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True, audio_backend='pipewire')
    mock_popen = _patch_launch(mocker)
    p.launch()
    args = mock_popen.call_args[0][0]
    assert '--fs' in args
    assert '--no-border' not in args
    assert not any(str(a).startswith('--geometry=') for a in args)


# --- shutdown ---

def test_shutdown_sends_quit_and_terminates(player, mocker):
    send = mocker.patch.object(player, '_send_ipc')
    mock_proc = mocker.Mock()
    mock_proc.poll.return_value = None  # running
    player.process = mock_proc
    player._audio_file = '/some/song.mp3'
    player._audio_duration = 201
    mocker.patch('mpv_manager.time.sleep')
    mocker.patch('os.unlink', side_effect=FileNotFoundError)
    player.shutdown()
    send.assert_called_with(["quit"])
    mock_proc.terminate.assert_called_once()
    assert player.process is None
    assert player.active is False
    assert player._monitor_stop.is_set()
    assert player._audio_file is None
    assert player._audio_duration is None


# --- try_reconnect ---

def test_try_reconnect_disabled(mock_config):
    filler = FillerVLC(mock_config, enabled=False)
    p = MpvKaraokePlayer(mock_config, filler, enabled=False)
    assert p.try_reconnect() is False


def test_try_reconnect_no_socket(mock_config, mocker):
    filler = FillerVLC(mock_config, enabled=True)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True)
    mocker.patch('os.path.exists', return_value=False)
    assert p.try_reconnect() is False


def test_try_reconnect_idle_respawns(mock_config, mocker):
    # A long-lived idle mpv can carry stale lavfi-complex/@rb state that breaks
    # the next loadfile, and that state can't be reset in place. So an idle
    # reconnect is torn down and reported "not found" — the coordinator then
    # launches a fresh, clean instance (cold-boot-equivalent).
    filler = FillerVLC(mock_config, enabled=True)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True)
    mocker.patch('os.path.exists', return_value=True)
    mocker.patch.object(p, '_get_property', return_value=True)  # idle
    send = mocker.patch.object(p, '_send_ipc', return_value={'error': 'success'})
    run = mocker.patch('mpv_manager.subprocess.run')
    unlink = mocker.patch('os.unlink')
    mocker.patch('mpv_manager.time.sleep')
    assert p.try_reconnect() is False          # -> coordinator launches fresh
    assert p.active is False
    assert p.process is None
    send.assert_any_call(['quit'])             # stale instance told to quit
    assert run.called                          # pkill fallback attempted
    assert unlink.called                       # stale socket removed


def test_try_reconnect_finds_playing(mock_config, mocker):
    filler = FillerVLC(mock_config, enabled=True)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True)
    mocker.patch('os.path.exists', return_value=True)
    # idle-active -> False (playing); lavfi-complex -> '' (normal song)
    mocker.patch.object(
        p, '_get_property',
        side_effect=lambda prop: {'idle-active': False, 'lavfi-complex': ''}.get(prop),
    )
    mocker.patch.object(p, '_load_state', return_value={'current_playing_path': '/s.mp4'})
    assert p.try_reconnect() is True
    assert p.active is True
    assert p.current_path == '/s.mp4'
    assert p._lavfi_active is False


def test_try_reconnect_playing_reconciles_lavfi_active(mock_config, mocker):
    # Restart WHILE a guide song plays: mpv still has a lavfi-complex mix. The
    # fresh object must relearn _lavfi_active=True so the NEXT song's play()
    # clears the graph (while the guide's aid2 is still loaded — the safe path).
    filler = FillerVLC(mock_config, enabled=True)
    p = MpvKaraokePlayer(mock_config, filler, enabled=True)
    assert p._lavfi_active is False
    mocker.patch('os.path.exists', return_value=True)
    graph = '[aid2]volume=0.0000[gv];[aid1][gv]amix=inputs=2:normalize=0[ao]'
    mocker.patch.object(
        p, '_get_property',
        side_effect=lambda prop: {'idle-active': False, 'lavfi-complex': graph}.get(prop),
    )
    mocker.patch.object(p, '_load_state', return_value={'current_playing_path': '/guide.mp4'})
    assert p.try_reconnect() is True
    assert p.active is True
    assert p.current_path == '/guide.mp4'
    assert p._lavfi_active is True


# --- _send_ipc: reply matching skips interleaved async events ---

import json as _json  # noqa: E402 — local alias to build fake mpv IPC frames


class _FakeMpvSocket:
    """Minimal AF_UNIX socket stand-in that speaks mpv's JSON IPC.

    mpv broadcasts async event lines on every client connection, interleaved
    with command replies. This fake emits the given event lines FIRST (in one
    recv chunk), then the matching command reply in a SEPARATE later chunk —
    reproducing the ordering that made the old "read until first newline"
    logic return an event instead of the reply.
    """

    def __init__(self, event_lines, data):
        self._event_lines = list(event_lines)
        self._data = data
        self._chunks = []

    def settimeout(self, _):
        pass

    def connect(self, _):
        pass

    def sendall(self, payload):
        sent = _json.loads(payload.decode().strip())
        # mpv echoes the request_id in the reply (defaults to 0 if none sent).
        reply = {"request_id": sent.get("request_id", 0),
                 "error": "success", "data": self._data}
        events_blob = "".join(line + "\n" for line in self._event_lines).encode()
        reply_blob = (_json.dumps(reply) + "\n").encode()
        # Two separate recv chunks: the events arrive before the reply.
        self._chunks = [events_blob, reply_blob]

    def recv(self, _):
        return self._chunks.pop(0) if self._chunks else b""

    def close(self):
        pass


def test_send_ipc_returns_matching_reply_after_async_events(player, mocker):
    events = [
        _json.dumps({"event": "property-change", "name": "time-pos"}),
        _json.dumps({"event": "playback-restart"}),
    ]
    mocker.patch('mpv_manager.socket.socket',
                 return_value=_FakeMpvSocket(events, data=42))
    resp = player._send_ipc(["get_property", "time-pos"])
    assert resp is not None
    assert resp.get("error") == "success"
    assert resp.get("data") == 42


def test_get_property_survives_async_event_burst(player, mocker):
    # Regression: an event line arriving before the reply used to make
    # _get_property() return None, which the progress check misread as a
    # stalled/silent player and raised the "audio device issue" banner.
    events = [_json.dumps({"event": "playback-restart"})]
    mocker.patch('mpv_manager.socket.socket',
                 return_value=_FakeMpvSocket(events, data=12.5))
    assert player._get_property("time-pos") == 12.5


def test_send_ipc_returns_none_on_timeout(player, mocker):
    import socket as _socket

    class _TimeoutSocket:
        def settimeout(self, _):
            pass

        def connect(self, _):
            pass

        def sendall(self, _):
            pass

        def recv(self, _):
            raise _socket.timeout()

        def close(self):
            pass

    mocker.patch('mpv_manager.socket.socket', return_value=_TimeoutSocket())
    assert player._send_ipc(["get_property", "time-pos"]) is None


# --- _verify_playback_progress: poll, don't single-sample ---

def test_verify_playback_progress_tolerates_slow_start(player, mocker):
    # A cold 4K file can sit at time-pos 0 for a couple of seconds before it
    # advances; that must NOT be reported as an audio device issue.
    player.active = True
    player.audio_error = False
    mocker.patch.object(player, '_get_property', side_effect=[0, 0, 0.4])
    mocker.patch('mpv_manager.time.sleep')
    player._verify_playback_progress()
    assert player.audio_error is False


def test_verify_playback_progress_flags_persistent_stall(player, mocker):
    # If time-pos never advances across the whole window, it's a real stall.
    player.active = True
    player.audio_error = False  # start from a clean state → assert the transition
    mocker.patch.object(player, '_get_property', return_value=0)
    mocker.patch('mpv_manager.time.sleep')
    clock = [1000.0]
    mocker.patch('mpv_manager.time.time',
                 side_effect=lambda: clock.__setitem__(0, clock[0] + 1) or clock[0])
    player._verify_playback_progress()
    assert player.audio_error is True


def test_verify_playback_progress_flags_unopenable_file_immediately(player, mocker):
    # mpv couldn't open the file ("Failed to recognize file format") and went
    # back to idle: flag it on the first poll, not after the full window.
    player.active = True
    player.audio_error = False
    player._last_file_path = '/tmp/x/Song.cdg'
    props = mocker.patch.object(
        player, '_get_property',
        side_effect=lambda prop: {'time-pos': None, 'idle-active': True}[prop])
    sleep = mocker.patch('mpv_manager.time.sleep')
    log = mocker.patch('mpv_manager.log_message')

    player._verify_playback_progress()

    assert player.audio_error is True
    assert sleep.call_count == 1
    assert 'could not open Song.cdg' in log.call_args.args[0]
    assert props.call_count == 2


def test_verify_playback_progress_slow_open_is_not_a_failure(player, mocker):
    # Still opening (no time-pos yet, but not idle) → keep waiting.
    player.active = True
    player.audio_error = False
    seq = iter([(None, False), (None, False), (0.3, False)])
    state = {}

    def prop(name):
        if name == 'time-pos':
            state['cur'] = next(seq)
            return state['cur'][0]
        return state['cur'][1]

    mocker.patch.object(player, '_get_property', side_effect=prop)
    mocker.patch('mpv_manager.time.sleep')
    player._verify_playback_progress()
    assert player.audio_error is False


def test_verify_playback_progress_noop_when_inactive(player, mocker):
    # Song was stopped/replaced before the check ran — don't touch audio_error.
    player.active = False
    player.audio_error = False
    mocker.patch.object(player, '_get_property', return_value=0)
    mocker.patch('mpv_manager.time.sleep')
    player._verify_playback_progress()
    assert player.audio_error is False


# --- Engine death detection (crash → auto-recovery) ---

class _FakeProc:
    """Stand-in for a Popen handle. poll() returns None while alive, or the
    exit code once the process has exited (negative = killed by that signal)."""
    def __init__(self, code):
        self._code = code

    def poll(self):
        return self._code

    @property
    def returncode(self):
        return self._code


def test_notify_if_dead_fires_callback_on_crash(player):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = _FakeProc(-11)   # SIGSEGV
    assert player._notify_if_dead() is True
    assert len(fired) == 1
    assert fired[0]['engine'] == 'mpv'
    assert fired[0]['returncode'] == -11


def test_notify_if_dead_noop_when_alive(player):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = _FakeProc(None)  # still running
    assert player._notify_if_dead() is False
    assert fired == []


def test_notify_if_dead_noop_during_intentional_shutdown(player):
    # A shutdown/restart sets _monitor_stop; the exited process is expected,
    # not a crash — must NOT fire recovery.
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = _FakeProc(-15)
    player._monitor_stop.set()
    assert player._notify_if_dead() is False
    assert fired == []


def test_notify_if_dead_fires_only_once(player):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = _FakeProc(-11)
    assert player._notify_if_dead() is True
    assert player._notify_if_dead() is False   # already notified this death
    assert len(fired) == 1


def test_notify_if_dead_noop_when_no_process(player):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = None
    assert player._notify_if_dead() is False
    assert fired == []


def test_notify_if_dead_survives_missing_callback(player):
    # on_engine_died defaults to None — detection must not raise.
    player.process = _FakeProc(-11)
    assert player._notify_if_dead() is True


# Reconnected mpv (no Popen handle — e.g. after a service restart while mpv
# survived): fall back to socket liveness, debounced against transient blips.

def test_notify_if_dead_reconnected_fires_when_socket_dead(player, mocker):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = None
    mocker.patch.object(player, '_mpv_is_running', return_value=False)
    assert player._notify_if_dead() is False   # 1st failure — debounce
    assert player._notify_if_dead() is True    # 2nd consecutive — confirmed dead
    assert len(fired) == 1
    assert fired[0]['engine'] == 'mpv'


def test_notify_if_dead_reconnected_noop_when_socket_alive(player, mocker):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = None
    mocker.patch.object(player, '_mpv_is_running', return_value=True)
    assert player._notify_if_dead() is False
    assert player._notify_if_dead() is False
    assert fired == []


def test_notify_if_dead_reconnected_debounces_transient_blip(player, mocker):
    fired = []
    player.on_engine_died = lambda info: fired.append(info)
    player.process = None
    mocker.patch.object(player, '_mpv_is_running', side_effect=[False, True, False])
    assert player._notify_if_dead() is False   # fail (count 1)
    assert player._notify_if_dead() is False   # alive → reset
    assert player._notify_if_dead() is False   # fail again (count 1, not 2)
    assert fired == []


def test_notify_if_dead_surfaces_song_when_died_mid_playback(player):
    captured = []
    player.on_engine_died = captured.append
    player.process = _FakeProc(-11)
    player.active = True
    player.current_path = '/songs/x.mp4'
    player._last_file_path = '/songs/x.mp4'
    assert player._notify_if_dead() is True
    assert captured[0]['song'] == '/songs/x.mp4'
    assert captured[0]['file_path'] == '/songs/x.mp4'
    assert player.active is False   # dead engine marked not-playing


def test_notify_if_dead_omits_song_on_idle_crash(player):
    captured = []
    player.on_engine_died = captured.append
    player.process = _FakeProc(-11)
    player.active = False           # crashed while idle — stale last song
    player.current_path = '/old.mp4'
    player._last_file_path = '/old.mp4'
    assert player._notify_if_dead() is True
    assert captured[0]['song'] is None
    assert captured[0]['file_path'] is None


# --- get_status length: CDG+MP3 audio-vs-graphics mismatch ---
# For a CDG zip, mpv's `duration` is the .cdg GRAPHICS stream, which can end
# before the attached .mp3 AUDIO. time-pos follows the audio clock, so it can
# overshoot mpv's duration ("3:53 / 3:21"). get_status reports the longer audio
# length so the readout doesn't exceed its own total.

def _status_props(pause, time_pos, duration):
    vals = {'pause': pause, 'time-pos': time_pos, 'duration': duration}
    return lambda name: vals[name]


def test_get_status_cdg_prefers_audio_length_over_graphics(player, mocker):
    player.active = True
    player._audio_file = '/songs/sour-times.mp3'
    player._audio_duration = 252   # probed mp3 length (4:12)
    mocker.patch.object(player, '_get_property',
                        side_effect=_status_props(False, 233, 201))  # cdg = 3:21
    st = player.get_status()
    assert st['length'] == 252     # audio, NOT the shorter graphics stream
    assert st['time'] == 233
    assert st['state'] == 'playing'


def test_get_status_normal_file_uses_mpv_duration(player, mocker):
    player.active = True
    player._audio_file = None       # single-file playback — mpv duration is right
    mocker.patch.object(player, '_get_property',
                        side_effect=_status_props(False, 10, 180))
    st = player.get_status()
    assert st['length'] == 180


def test_get_status_audio_duration_not_yet_probed_falls_back(player, mocker):
    player.active = True
    player._audio_file = '/songs/sour-times.mp3'
    player._audio_duration = None   # probe still in flight
    mocker.patch.object(player, '_get_property',
                        side_effect=_status_props(False, 5, 201))
    st = player.get_status()
    assert st['length'] == 201      # graceful fallback, no crash


def test_get_status_never_shrinks_length_below_mpv_duration(player, mocker):
    # Defensive: if the graphics somehow outlast the audio, keep the larger.
    player.active = True
    player._audio_file = '/songs/x.mp3'
    player._audio_duration = 100
    mocker.patch.object(player, '_get_property',
                        side_effect=_status_props(False, 50, 180))
    st = player.get_status()
    assert st['length'] == 180


def test_probe_audio_duration_sets_cache(player, mocker):
    gen = player._song_gen
    mocker.patch('mpv_manager.probe_media_info', return_value={'duration': 252.24})
    player._probe_audio_duration_async('/songs/x.mp3', gen)
    assert player._audio_duration == 252


def test_probe_audio_duration_ignores_stale_generation(player, mocker):
    # A slow probe from a previous song (older generation) must not clobber the
    # current song's cache after a playback transition bumped _song_gen.
    stale_gen = player._song_gen
    player._song_gen += 1                       # a new song started meanwhile
    player._audio_duration = None
    mocker.patch('mpv_manager.probe_media_info', return_value={'duration': 999})
    player._probe_audio_duration_async('/songs/old.mp3', stale_gen)
    assert player._audio_duration is None


def test_probe_audio_duration_survives_probe_failure(player, mocker):
    gen = player._song_gen
    player._audio_duration = None
    mocker.patch('mpv_manager.probe_media_info', side_effect=RuntimeError('boom'))
    player._probe_audio_duration_async('/songs/x.mp3', gen)  # must not raise
    assert player._audio_duration is None


def test_probe_audio_duration_ignores_nonpositive(player, mocker):
    gen = player._song_gen
    player._audio_duration = None
    mocker.patch('mpv_manager.probe_media_info', return_value={'duration': 0})
    player._probe_audio_duration_async('/songs/x.mp3', gen)
    assert player._audio_duration is None


def test_begin_audio_probe_commits_path_and_bumps_generation(player, mocker):
    started = mocker.patch.object(player, '_probe_audio_duration_async')
    thread = mocker.patch('mpv_manager.threading.Thread')
    before = player._song_gen
    player._begin_audio_probe('/songs/x.mp3')
    assert player._audio_file == '/songs/x.mp3'
    assert player._audio_duration is None
    assert player._song_gen == before + 1
    # probe spawned with the freshly-captured generation
    thread.assert_called_once()
    assert thread.call_args.kwargs['args'] == ('/songs/x.mp3', before + 1)
    assert started is not None  # patched target exists


def test_reset_audio_length_state_clears_and_bumps(player):
    player._audio_file = '/songs/x.mp3'
    player._audio_duration = 252
    before = player._song_gen
    player._reset_audio_length_state()
    assert player._audio_file is None
    assert player._audio_duration is None
    assert player._song_gen == before + 1
