"""Make CD+G files that mpv refuses to open playable.

A .cdg file is a stream of 24-byte subcode packets (300 per second). Only
packets whose command byte (masked with 0x3F) is 0x09 carry graphics; every
CD+G decoder, ffmpeg's included, skips any other packet.

ffmpeg's cdg *demuxer probe* is stricter than its decoder: if any packet in the
probe buffer has a command byte other than 0x00 or 0x09, it scores the file 0.
mpv then refuses to open it ("Failed to recognize file format") and silently
returns to idle, so the KJ sees a blank screen while the controller believes the
song is playing. Some authoring tools leave a couple of such stray packets near
the start (a 2026-11-26 show hit this with a Fatbird zip; ~5% of the Divebar
downloads on NomadPC have it, all at packet 16).

Zeroing those packets keeps the packet count (so timing is unchanged), changes
nothing any decoder draws, and lets the probe pass.
"""

import logging
import os
import shutil

logger = logging.getLogger(__name__)

CDG_PACKET_SIZE = 24
CDG_MASK = 0x3F
CDG_COMMAND = 0x09


def _stray_packet_offsets(data):
    """Offsets of packets whose command byte is neither 0x00 nor 0x09."""
    usable = len(data) - len(data) % CDG_PACKET_SIZE
    return [
        off for off in range(0, usable, CDG_PACKET_SIZE)
        if data[off] & CDG_MASK not in (0, CDG_COMMAND)
    ]


def needs_sanitize(path):
    """True if the .cdg at ``path`` has packets that would fail mpv's probe."""
    try:
        with open(path, 'rb') as fh:
            return bool(_stray_packet_offsets(fh.read()))
    except OSError:
        return False


def sanitize_in_place(path):
    """Zero stray packets in ``path``. Returns how many were zeroed (0 = untouched).

    Only call this on a file we own (e.g. a temp extraction), never on the
    library drive.
    """
    try:
        with open(path, 'rb') as fh:
            data = bytearray(fh.read())
    except OSError as exc:
        logger.warning("CDG sanitize: could not read %s: %s", path, exc)
        return 0
    offsets = _stray_packet_offsets(data)
    if not offsets:
        return 0
    blank = bytes(CDG_PACKET_SIZE)
    for off in offsets:
        data[off:off + CDG_PACKET_SIZE] = blank
    tmp = path + '.sanitize-tmp'
    try:
        with open(tmp, 'wb') as fh:
            fh.write(data)
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("CDG sanitize: could not rewrite %s: %s", path, exc)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return 0
    logger.info("CDG sanitize: zeroed %d stray packet(s) in %s",
                len(offsets), os.path.basename(path))
    return len(offsets)


def sanitize_tree(root):
    """Sanitize every .cdg under ``root`` in place. Returns total packets zeroed."""
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for fname in files:
            if fname.lower().endswith('.cdg'):
                total += sanitize_in_place(os.path.join(dirpath, fname))
    return total


def sanitized_copy(src, dest_dir):
    """Copy ``src`` into ``dest_dir`` and sanitize the copy. Returns its path."""
    dest = os.path.join(dest_dir, os.path.basename(src))
    shutil.copyfile(src, dest)
    sanitize_in_place(dest)
    return dest
