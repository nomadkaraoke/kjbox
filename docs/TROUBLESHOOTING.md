# Troubleshooting

> Operations runbook for NomadPi. For hardware specs and system config, see [archive/NOMADPI-DETAILS.md](archive/NOMADPI-DETAILS.md). For audio-specific issues, see [AUDIO.md](AUDIO.md).

## Desktop Crashes / Multiple X Sessions

**Symptoms:**
- Physical screen shows different content than VNC
- Multiple X servers running (`:0`, `:1`, etc.)
- Desktop environment appears to crash

**Solution:**
```bash
# Kill all X servers and restart cleanly
ssh nomadpi 'killall Xorg; sleep 2; systemctl restart getty@tty1'

# Verify only one X server is running
ssh nomadpi 'ps aux | grep Xorg | grep -v grep'
```

**Prevention:** The `/usr/local/bin/startx-single` wrapper prevents multiple X sessions automatically.

## Display Outputs Not Synchronized

**Symptoms:**
- Physical 7" screen shows different content than external HDMI monitor
- VNC shows different desktop than physical displays
- Screenshots don't match what's on screen

**Cause:** Multiple X sessions running on different displays (`:0` vs `:1`)

**Solution:**
```bash
# Kill all X servers and restart cleanly
ssh nomadpi 'killall Xorg; sleep 2; systemctl restart getty@tty1'

# Or reboot for cleanest solution
ssh nomadpi 'reboot'

# Verify single display after restart
ssh nomadpi 'DISPLAY=:0 xrandr --listmonitors'
```

**Prevention:** The startx-single wrapper automatically prevents this issue.

## Taking Screenshots Remotely

**Tool:** `scrot` (installed as of 2026-02-15)

```bash
# Take screenshot
ssh nomadpi 'DISPLAY=:0 scrot /tmp/screenshot.png'

# Copy to local machine
scp nomadpi:/tmp/screenshot.png ~/Desktop/

# Take screenshot and copy in one command
ssh nomadpi 'DISPLAY=:0 scrot /tmp/screen.png' && scp nomadpi:/tmp/screen.png ~/Desktop/
```

## VNC Not Working (Native Client)

```bash
# Check VNC service status
ssh nomadpi 'systemctl status vncserver-x11-serviced'

# Check if X server is running
ssh nomadpi 'ps aux | grep X'

# Check VNC logs
ssh nomadpi 'journalctl -u vncserver-x11-serviced -f'

# Restart VNC service
ssh nomadpi 'systemctl restart vncserver-x11-serviced'
```

## VNC Browser Preview Not Working

The web UI includes a VNC screen preview (noVNC → websockify → RealVNC). If it's not connecting:

**Check websockify is running:**
```bash
ssh nomadpi 'ss -tlnp | grep 6080'
# Should show websockify listening on :6080
```

**If websockify isn't running**, check the kj-controller logs:
```bash
ssh nomadpi 'journalctl -u kj-controller --no-pager | grep -i websock'
# Look for "websockify not found" or startup errors
```

**Test websockify directly** (should return HTTP 405 — that's correct, it expects WebSocket upgrades):
```bash
curl -k https://nomadpi.local:6080/
```

**"Connecting..." hangs indefinitely:**
- This usually means RA2ne server verification isn't being handled. Ensure the `serververification` event handler is present in the noVNC script (auto-approves the server's RSA key).
- Check browser console for errors. The noVNC module requires HTTPS (`crypto.subtle` is only available in secure contexts).

**TLS certificate issues:**
```bash
# Check certs exist on Pi
ssh nomadpi 'ls -la /opt/nomad/kjbox/kj-controller/certs/'
# Should have cert.pem and key.pem

# If certs are missing or expired, regenerate with mkcert on your Mac:
mkcert nomadpi.local nomadpi 192.168.8.106 localhost 127.0.0.1
scp cert.pem key.pem nomadpi:/opt/nomad/kjbox/kj-controller/certs/
ssh nomadpi 'systemctl restart kj-controller'
```

**RealVNC encryption mismatch:**
```bash
# Ensure Encryption=PreferOff is set
ssh nomadpi 'grep Encryption /root/.vnc/config.d/vncserver-x11'
# If not set:
ssh nomadpi 'echo "Encryption=PreferOff" >> /root/.vnc/config.d/vncserver-x11'
ssh nomadpi 'systemctl restart vncserver-x11-serviced'
```

**Authentication failed:**
- Click "Forget Password" in the VNC preview UI, then re-enter the VNC password
- Verify the VNC password is correct: `ssh nomadpi 'vncpasswd -print'`

## Desktop Not Starting

**Check LightDM (display manager):**
```bash
# Check if LightDM is running
ssh nomadpi 'systemctl status lightdm'

# Check LightDM logs for auth failures
ssh nomadpi 'cat /var/log/lightdm/lightdm.log | tail -30'

# Check xsession errors
ssh nomadpi 'tail -20 /root/.xsession-errors'

# Restart LightDM
ssh nomadpi 'systemctl restart lightdm'
```

**Common causes after OS upgrade:**
- LightDM autologin not configured: check `/etc/lightdm/lightdm.conf` has `autologin-user=root` and `autologin-session=LXDE`
- PAM blocks root autologin (Trixie default): check `/etc/pam.d/lightdm-autologin` — the line `auth required pam_succeed_if.so user != root quiet_success` must be commented out
- LXDE not installed: `apt-get install -y lxde`
- xsession-errors says "no session managers, no window managers": LXDE packages missing

**Check DietPi autostart mode:**
```bash
# Check autostart mode
ssh nomadpi 'cat /boot/dietpi/.dietpi-autostart_index'

# Should be 2 for Desktop autologin
ssh nomadpi '/boot/dietpi/dietpi-autostart 2'

# Restart getty to apply changes
ssh nomadpi 'systemctl restart getty@tty1'
```

## Services Not Starting After OS Upgrade

**Python venv broken (ModuleNotFoundError):**
Major Python version upgrades (e.g., 3.11 → 3.13) invalidate the virtual environment. Rebuild it:
```bash
ssh nomadpi 'apt-get install -y python3-venv && cd /opt/nomad/kjbox/kj-controller && rm -rf venv && python3 -m venv venv && venv/bin/pip install -r requirements.txt'
ssh nomadpi 'systemctl restart kj-controller'
```

**auto-deploy.sh permission denied:**
Git doesn't preserve execute bits unless explicitly set. After a `git pull`:
```bash
ssh nomadpi 'chmod +x /opt/nomad/kjbox/kj-controller/auto-deploy.sh && systemctl restart kj-autodeploy'
```

**kj-controller not auto-starting at boot (no journal entries):**
Check `WantedBy=` in the service file. Services with `After=graphical.target` should use `WantedBy=graphical.target` (not `multi-user.target`), otherwise systemd may not start them correctly.

## Karaoke Video Crashes on AV1 Files (NomadPC)

**Symptoms:**
- A specific karaoke video (often a recent YouTube download) kills the mpv engine within a few
  seconds of starting; afterwards *every* song fails to load until Fix / a service restart.
- `ssh nomadpc 'coredumpctl list | grep -i mpv'` shows a fresh SIGSEGV.
- `ssh nomadpc 'sudo dmesg -T | grep mpv'` shows `segfault ... in libavcodec.so.60`.

**Cause:** The file is AV1-encoded and NomadPC is running the DFSG **free**
`intel-media-va-driver`, which has broken AV1 hardware decode — it returns "internal decoding
error 23", which ffmpeg turns into a segfault. (mpv defaults to `hwdec=vaapi`.) See
[CHANGELOG.md](CHANGELOG.md) § 2026-07-05.

**Fix — install the non-free Intel driver (no reboot):**
```bash
ssh nomadpc 'sudo apt-get install -y intel-media-va-driver-non-free'
# relaunch the karaoke engine:
ssh nomadpc "curl -s -X POST http://127.0.0.1:5001/fix_audio -H 'Content-Type: application/json' -d '{}'"
# verify: play an AV1 file; mpv's hwdec-current should read "vaapi"
```

**Interim workaround** (if you can't install the driver): force software decode —
`ssh nomadpc 'echo hwdec=no > ~/.config/mpv/mpv.conf'` then relaunch. Stops the crash but costs
~1 CPU core per song. Rollback: delete that file.

Track A auto-recovery (v0.68.0+) auto-restarts the engine and shows the KJ an amber banner if a
file still crashes it, so a crash is a ~2s blip rather than a dead show.

## A CDG Song Plays But Nothing Appears (mpv)

**Symptoms:** the KJ plays a CDG (zip or `.cdg`+`.mp3`), filler fades out, the controller logs
`Playback started for X.cdg`, but there is no picture and no sound. Other versions of the same song
play fine.

**Cause:** mpv never opened the file. ffmpeg's `cdg` demuxer probe scores a file 0 if any packet in
its probe buffer has a command byte other than `0x00`/`0x09`; some authoring tools leave a couple of
such stray packets near the start (typically packet 16). mpv then logs
`Failed to recognize file format` and goes back to idle. The `ffmpeg` CLI and ffprobe still accept
the file, so it looks healthy when you test it that way.

**Fix (v0.162.4+):** `cdg_sanitize.py` zeroes stray packets in every extracted `.cdg` (a bare library
`.cdg` gets a sanitized temp copy). Decoders ignore those packets, so graphics and timing are
unchanged. If mpv still drops to idle, the KJ sees the "Playback may not be progressing" banner
within a second and the journal says `ERROR: mpv could not open ...`.

**Diagnose:** turn on mpv's log without restarting it, play the song, read the log:
```bash
# via the IPC socket /tmp/mpv-karaoke.sock: set_property msg-level all=v, then log-file /tmp/mpv.log
grep -E "Failed to recognize|Opening failed|Found 'cdg'" /tmp/mpv.log
```
Don't set `demuxer-lavf-format` over IPC to force `cdg`: it also applies to the external `.mp3`,
and setting it back to `""` breaks every later load until mpv is respawned (restart kj-controller
while idle).

## 4TB USB SSD Drops Offline (Medium Not Present / 0 Capacity)

**Symptoms:**
- Local-media plays fail with `POST /play` → 400 "Invalid or inaccessible file path" while
  YouTube/internal-NVMe files still play fine.
- The drive still shows as mounted, but any file access returns `Input/output error`.
- `ssh nomadpc 'sudo dmesg -T | grep sda'` shows `Sense Key : Not Ready ... Medium not present`
  and EXT4 errors; eventually `Aborting journal on device sda1-8`.
- After a USB reset, `lsblk` shows `sda 0B` — the bridge enumerates but reports zero capacity.

**Cause (2026-08-27 incident):** the SanDisk Extreme Pro's internal ASMedia USB-NVMe bridge
firmware hung. Trigger was v0.94.0's SSD temperature polling (`smartctl -d sntasmedia` NVMe
admin passthrough every ~20s while the Stats panel was open) — that passthrough is known to hang
ASMedia bridge firmware. The polling was removed in v0.95.0; **do not reintroduce smartctl
polling against this drive**.

**Recurrence (2026-09-24):** the bridge hung again with the identical signature (`Sense Key: Not
Ready`, `Medium not present`, journal I/O errors) with no smartctl process running — so this isn't
only the v0.94.0 trigger; the bridge can wedge on its own. Same fix (physical replug) recovered it
cleanly, no fsck needed. Since detection previously relied on the KJ noticing a 400 in the browser
console, `external_media_monitor.py` (added the same day) now polls `external_media_mount` every
5s with a plain `os.listdir()` — never smartctl/NVMe passthrough — and surfaces a persistent red
"SSD disconnected — unplug and replug it now!" banner at the top of the KJ UI as soon as two
consecutive checks fail. The banner clears itself automatically once the drive responds again.
Since v0.115.0, a `/play` that fails on a file under the mount checks the drive first. If it's down,
the KJ gets a "Library drive is offline — replug the SSD" toast (503 `library_drive_offline`)
instead of "ZIP file does not contain a playable .mp3" / "Invalid or inaccessible file path",
so don't go trying other versions: replug the drive.

**Recurrence (2026-12-04, 00:36 mid-show):** same signature. Two gaps found and closed in v0.153.2:
- **No banner:** the monitor's `os.listdir()` of the mount root was answered from the kernel cache, so it stayed
  "healthy" for minutes while every song read failed with EIO. It now also does an uncached `O_DIRECT` read of
  `<mount>/.kjbox-health-probe`.
- **Likely root cause — UAS:** the drive (USB id `0781:55af`) was bound to the `uas` driver. Upstream Linux added an
  `IGNORE_UAS` quirk for exactly this device in July 2025 ("poor compatibility with UAS drivers"), but NomadPC's 6.8
  kernel predates it. Applied by hand: `/etc/modprobe.d/sandisk-extreme-pro-no-uas.conf` →
  `options usb-storage quirks=0781:55af:u` + `update-initramfs -u`. Check with `lsusb -t` (must say
  `Driver=usb-storage`, not `uas`). If it hangs again even with UAS off, the drive/bridge itself is failing → replace.

**Automatic fix (since v0.157.0, 2026-12-11):** the drive is on a power-switching USB hub, so kj-controller
power-cycles it by itself about 20 s after reads start failing. The banner says "restarting it automatically", the
library is back in about 30 s, and the banner clears. Look for `Library SSD power-cycle` in
`journalctl -u kj-controller`. After 2 failed attempts the banner asks for a replug. Before replugging, try **Restart SSD** on the banner or in
System → Library SSD (since v0.158.0): it runs the same power-cycle again on demand. A drive you unmounted on purpose
is never power-cycled. Run it by hand (no show on): `sudo /opt/nomad/kjbox/kj-controller/ssd-power-cycle.sh`.
Setup: MINIPC-SETUP.md 6.2.2.

**Manual fix — a power cycle recovers it:**
1. Unplug the SSD's USB cable from the NomadPC, wait ~10 seconds, plug it back in.
2. The drive auto-mounts and ext4 journal recovery runs on mount (check
   `sudo dmesg -T | tail` for `recovery complete`). No fsck needed — the errors are clean read
   failures from the hang, not corruption.
3. Verify: `df -h /media/nomad/Nomad4TBOne` shows 3.6T, and a file reads end-to-end.
4. Check the catalogue sync is running again: `systemctl is-active nomad-master-sync.timer`. kj-controller resumes it
   by itself once the drive answers. If it says `inactive`, start it with `sudo systemctl start nomad-master-sync.timer`,
   but only after step 3 passes: with the drive unmounted, the sync would copy the whole catalogue onto the root disk.

**What does NOT work** (tried during the incident): `umount` + USB unbind/rebind
(`/sys/bus/usb/drivers/usb/{unbind,bind}`), xHCI PCI unbind/rebind, `uhubctl` (no per-port
power switching on this board), SCSI device delete + rescan. The bridge re-enumerates each time
but keeps reporting 0 blocks because VBUS never drops. Note: if the whole xHCI controller
(`0000:00:0d.0`) vanishes from PCI after an unplug (D3cold), `echo 1 | sudo tee
/sys/bus/pci/rescan` brings it back.
The fix is the RSH-A37S hub added on 2026-12-11, which really cuts the port's power (verified: the drive's power-cycle
counter went up on each cycle).

## Singer Submission Shows "Unavailable" or Auto-Swapped Version

A singer submitted a song through the `/sing` UI and it either quietly played a **different
version** than expected, or shows a **red ❌ download-failed** with the singer told "we couldn't
find a playable version."

- **This is expected auto-fallback behaviour (2026-07-09+).** The version the singer/KJ picked was
  an unavailable YouTube video (private, deleted, region-blocked). Rather than dead-ending, the
  download worker automatically tries the next-best candidate version of the same song and rebinds
  the request to whichever one downloads.
- **Auto-swap (no action needed):** the entry ends up linked to a working version and `/my-requests`
  shows it. If the swapped version is a poor match, use the rotation 🔗 link / "Try Another" button
  to pick a different one manually — same as before.
- **Terminal ❌ (KJ action):** every candidate was unavailable (or there were no alternates — e.g. a
  single-version song, or a raw pasted URL). Link a working file manually via the rotation entry.
- **Everything shows unavailable / nothing downloads:** that's a different problem — check YouTube
  health (cookies, yt-dlp version) and whether the `bgutil` PO-token helper at `127.0.0.1:4416` is
  reachable. Persistent transient errors (timeouts/429) exhaust the bounded retries and then surface
  as terminal ❌. `journalctl -u kj-controller` shows `Sing fallback:` lines tracing each decision.

## Singer Says "Couldn't send" / "Lots going on right now" (nothing in KJ UI)

The singer UI shows one generic error for every 400. "Lots going on right now — try again in N
seconds" is a 429: the phone (60 per 5 min) or the venue IP (150 per 5 min) is over the singer
mutation budget (v0.154.1). Refused 4xx calls give back the phone's slot but still count against the
venue IP, so a flood of invalid calls from any phone can 429 the whole venue. Both limits were sized
far above real nights, so check the action log for a phone stuck in a retry loop (or a flood) first. A 400 never creates a
request, so the KJ sees nothing. (Before v0.154.1 the copy was "You've submitted a lot" and the budget
was 8, later 12, per phone.)

```bash
# 1. Status codes + what they searched just before
ssh nomadpc 'journalctl -u kj-controller --since "-30min" --no-pager | grep -E "POST /submit|GET /search"'
# 2. The exact error body (ActionRecorder, v0.113.0+). Files roll at NOON, so after
#    midnight use the previous date: $(date -d "-12 hours" +%F)
ssh nomadpc 'grep "/sing/submit" ~/kjdata/action-logs/$(date -d "-12 hours" +%F).jsonl | grep "\"status\": 4" | tail -3 | cut -c1-600'
```

Known causes: `kj_pick too many versions` (fixed v0.114.1), `phone format invalid`,
`simple_mode_disabled_source`, `make_requests_disabled`. Workaround during a show: add
the song from the KJ UI, or have the singer expand the song and pick a specific
version (sends one concrete version, not a `kj_pick`). The device budget clears 5 min
after the last attempt.

## A Singer Claimed a Past-Night Song That Wasn't Theirs

The app's Me tab lets a signed-in singer claim songs from past Nomad nights
whose singer name loosely matches theirs ("Wren" matches "Wren B"). The first
account to claim a song holds it (one account per singer on the song). If the
wrong person claimed it, undo the claim from the KJ side. There is no UI yet;
it's one call on the KJ host (not the public singer host):

```bash
# Find the night and entry id: the Night Log JSON shows `claims` per entry.
ssh nomadpc 'curl -s "http://localhost/history/night?night=2026-10-20"' \
  | jq '.entries[] | select(.claims > 0) | {entry_id, singer, song, claims}'

# Undo every claim on that song (or add "gen_email" to undo one account's):
ssh nomadpc 'curl -s -X POST http://localhost/history/claims/undo \
  -H "Content-Type: application/json" \
  -d "{\"night\": \"2026-10-20\", \"entry_id\": 5012}"'
# -> {"undone": 1}
```

This deletes the claim and queues a retraction of the song from that singer's
karaoke log in decide (delivered by the history outbox within seconds). The
song is then offered again to every matching account, including the one that
claimed it. If the host un-marks a claimed song as Done on the live night, the
claim is released and retracted automatically.

## Docker Containers Not Running

```bash
# Check Docker service
ssh nomadpi 'systemctl status docker'

# Check container status
ssh nomadpi 'docker ps -a'

# Restart containers
ssh nomadpi 'docker compose restart'

# View container logs
ssh nomadpi 'docker logs --tail 100 <container-name>'
```

**Note:** As of 2026-02-15, no Docker containers are running. Docker is available for future services.

## Network Issues

NomadPi uses dual-interface networking: Ethernet (preferred, metric 100) and WiFi (fallback, metric 200). Both use DHCP. See [archive/NOMADPI-DETAILS.md](archive/NOMADPI-DETAILS.md) § Network Configuration for full details and management commands.

```bash
# Check IP addresses on both interfaces
ssh nomadpi 'ip -4 addr show eth0; ip -4 addr show wlan0'

# Check routing table (lower metric = preferred route)
ssh nomadpi 'ip route show'

# Test internet connectivity
ssh nomadpi 'ping -c 3 8.8.8.8'

# Renew DHCP lease (e.g. after switching routers)
ssh nomadpi 'dhclient -r eth0 && dhclient eth0'

# Restart all networking
ssh nomadpi 'systemctl restart networking'

# Check WiFi status
ssh nomadpi 'iwconfig wlan0'
```

**Can't find the Pi on the network?**
1. Try mDNS: `ping nomadpi.local` (works on any LAN via Avahi/Bonjour, no config needed)
2. Check the router's DHCP client list for MAC `E4:5F:01:B5:5D:C0` (Ethernet) or `E4:5F:01:B5:5D:C1` (WiFi)
3. Scan the subnet: `nmap -sn 192.168.X.0/24`
4. Try Tailscale: `ssh root@100.66.53.104`
5. If the Pi is on a different subnet, add a temporary IP alias on your Mac to reach it (see Changelog 2026-02-17)

**Can't reach NomadPC remotely (not on same LAN)?**

| Method | Command | Works remotely? | Requirement |
|--------|---------|-----------------|-------------|
| LAN/mDNS | `ssh nomadpc` | ❌ No — mDNS doesn't cross networks | Same LAN only |
| Tailscale | `ssh nomadpcts` | ✅ Yes | Tailscale app running on Mac |
| Cloudflare tunnel | `ssh nomadpctunnel` | ✅ Yes | `cloudflared` installed on Mac; browser auth on first use |

Verified 2026-02-22: both `nomadpcts` and `nomadpctunnel` confirmed working from a different network.

- Install cloudflared if needed: `brew install cloudflare/cloudflare/cloudflared`
- Start Tailscale: open the Tailscale menu bar app

## SSH Connection Issues

```bash
# Check SSH service
ssh nomadpi 'systemctl status ssh'

# Check authorized keys
ssh nomadpi 'cat ~/.ssh/authorized_keys'

# View SSH logs
ssh nomadpi 'journalctl -u ssh -f'
```

## Bluetooth Not Working or Not Discoverable

```bash
# Check Bluetooth service status
ssh nomadpi 'systemctl status bluetooth'

# Check if controller is up
ssh nomadpi 'hciconfig -a'

# Verify configuration
ssh nomadpi 'bluetoothctl show'

# Make discoverable if needed
ssh nomadpi 'echo "discoverable on" | bluetoothctl'

# Restart Bluetooth service
ssh nomadpi 'systemctl restart bluetooth'

# Check Bluetooth logs
ssh nomadpi 'journalctl -u bluetooth -f'
```

**If pairing fails:**
- Ensure AlwaysPairable is enabled in `/etc/bluetooth/main.conf`
- Check that device is both discoverable and pairable
- Remove old pairing and try again: `echo "remove <MAC>" | bluetoothctl`

## Common Tasks

### Remove a Bad Song From the Master Library (or Restore One)

Use the KJ UI: search the Library, click 🗑 on the 4TB-drive row, type why. The file moves to
`/media/nomad/Nomad4TBOne/Nomad Library Archive/` (same relative path, plus a `.removed.json` sidecar)
and the reason goes in `~/kjdata/library-archive.jsonl`. Nothing is deleted.

```bash
ssh nomadpc 'cat ~/kjdata/library-archive.jsonl'   # every removal, with reasons
```

To **restore** a song: move the file back to its `original_path`, delete its line from
`library-archive.jsonl` (otherwise rebuilds keep skipping it), then rebuild the catalog
(`curl -sk -X POST https://localhost/catalog/build` on the box). Ask Andrew first: these are state changes
on the live device.

### Change VNC Password

```bash
ssh nomadpi
sudo vncpasswd
sudo systemctl restart vncserver-x11-serviced
```

### Add New SSH Key

```bash
# On your local machine
cat ~/.ssh/id_ed25519.pub

# On NomadPi
ssh nomadpi
echo "your-public-key-here" >> ~/.ssh/authorized_keys
```

### Change Screen Resolution

Edit `/boot/dietpi.txt`:
```bash
ssh nomadpi 'nano /boot/dietpi.txt'
# Modify:
SOFTWARE_VNCSERVER_WIDTH=1920
SOFTWARE_VNCSERVER_HEIGHT=1080
SOFTWARE_CHROMIUM_RES_X=1920
SOFTWARE_CHROMIUM_RES_Y=1080
```

### Access Logs

```bash
# System logs
ssh nomadpi 'journalctl -f'

# Docker container logs (if any containers running)
ssh nomadpi 'docker logs -f <container-name>'

# DietPi logs
ssh nomadpi 'ls /var/tmp/dietpi/logs/'
```
