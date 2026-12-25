"""Unit tests for cdg_sanitize (stray packets that make mpv refuse a .cdg)."""

import os
import zipfile

import pytest

import cdg_sanitize
from zip_playback import ZipPlayback

PKT = cdg_sanitize.CDG_PACKET_SIZE


def _cmd_packet(inst=1, fill=0x05):
    """A graphics packet: command 0x09, instruction, 2 parity, 16 data, 4 parity."""
    return bytes([0x09, inst, 0, 0]) + bytes([fill] * 16) + bytes(4)


def _cdg_bytes(stray_at=()):
    """64 packets: graphics/blank pattern, with stray packets at given indices."""
    packets = []
    for i in range(64):
        if i in stray_at:
            # Real-world shape: non-CDG subcode (command byte 0x2c / 0x24).
            packets.append(bytes([0x2c, 0xc4, 0x4a, 0x0b]) + bytes(range(20)))
        elif i % 2:
            packets.append(bytes(PKT))
        else:
            packets.append(_cmd_packet())
    return b''.join(packets)


def test_clean_file_is_left_untouched(tmp_path):
    p = tmp_path / 'clean.cdg'
    p.write_bytes(_cdg_bytes())
    before = os.stat(p).st_mtime_ns
    assert cdg_sanitize.needs_sanitize(str(p)) is False
    assert cdg_sanitize.sanitize_in_place(str(p)) == 0
    assert os.stat(p).st_mtime_ns == before


def test_stray_packets_are_zeroed_and_graphics_kept(tmp_path):
    original = _cdg_bytes(stray_at=(16, 17))
    p = tmp_path / 'stray.cdg'
    p.write_bytes(original)

    assert cdg_sanitize.needs_sanitize(str(p)) is True
    assert cdg_sanitize.sanitize_in_place(str(p)) == 2

    fixed = p.read_bytes()
    assert len(fixed) == len(original)  # packet count (timing) unchanged
    assert fixed[16 * PKT:18 * PKT] == bytes(2 * PKT)
    # Every other packet, including all graphics commands, is byte-identical.
    assert fixed[:16 * PKT] == original[:16 * PKT]
    assert fixed[18 * PKT:] == original[18 * PKT:]
    assert cdg_sanitize.needs_sanitize(str(p)) is False


def test_mask_treats_high_bits_as_noise(tmp_path):
    # P/Q subcode bits (0xC0) set on a graphics packet are still a command.
    data = bytearray(_cdg_bytes())
    data[0] = 0xC9
    p = tmp_path / 'pq.cdg'
    p.write_bytes(bytes(data))
    assert cdg_sanitize.needs_sanitize(str(p)) is False


def test_trailing_partial_packet_is_ignored(tmp_path):
    p = tmp_path / 'partial.cdg'
    p.write_bytes(_cdg_bytes() + b'\x2c\x01\x02')
    assert cdg_sanitize.needs_sanitize(str(p)) is False


def test_missing_file_is_not_flagged(tmp_path):
    missing = str(tmp_path / 'nope.cdg')
    assert cdg_sanitize.needs_sanitize(missing) is False
    assert cdg_sanitize.sanitize_in_place(missing) == 0


def test_sanitized_copy_leaves_source_alone(tmp_path):
    src = tmp_path / 'lib' / 'song.cdg'
    src.parent.mkdir()
    original = _cdg_bytes(stray_at=(16,))
    src.write_bytes(original)
    dest_dir = tmp_path / 'tmp'
    dest_dir.mkdir()

    copy = cdg_sanitize.sanitized_copy(str(src), str(dest_dir))

    assert src.read_bytes() == original
    assert os.path.dirname(copy) == str(dest_dir)
    assert cdg_sanitize.needs_sanitize(copy) is False


# --- ZipPlayback integration ---

@pytest.fixture
def zp(mock_config):
    z = ZipPlayback(mock_config)
    yield z
    z.cleanup()


def _make_zip(path, cdg_data):
    with zipfile.ZipFile(str(path), 'w') as zf:
        zf.writestr('Song.cdg', cdg_data)
        zf.writestr('Song.mp3', b'ID3fake-mp3')
    return str(path)


def test_zip_extraction_sanitizes_cdg(tmp_path, zp):
    z = _make_zip(tmp_path / 'song.zip', _cdg_bytes(stray_at=(16, 17)))
    mp3 = zp.extract_and_get_mp3(z)
    cdg = zp.current_cdg_path()
    assert mp3 and cdg
    assert cdg_sanitize.needs_sanitize(cdg) is False
    # The source zip is unchanged.
    with zipfile.ZipFile(z) as zf:
        assert zf.read('Song.cdg') == _cdg_bytes(stray_at=(16, 17))


def test_prepare_bare_cdg_returns_original_when_clean(tmp_path, zp):
    p = tmp_path / 'clean.cdg'
    p.write_bytes(_cdg_bytes())
    assert zp.prepare_bare_cdg(str(p)) == str(p)


def test_prepare_bare_cdg_uses_sanitized_temp_copy(tmp_path, zp):
    p = tmp_path / 'stray.cdg'
    original = _cdg_bytes(stray_at=(16,))
    p.write_bytes(original)

    played = zp.prepare_bare_cdg(str(p))

    assert played != str(p)
    assert os.path.basename(played) == 'stray.cdg'
    assert cdg_sanitize.needs_sanitize(played) is False
    assert p.read_bytes() == original  # library file never modified
    zp.cleanup()
    assert not os.path.exists(played)
