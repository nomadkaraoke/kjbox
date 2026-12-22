# Mini PC Setup Guide

Step-by-step guide to set up the Nomad Karaoke mini PC to run the same karaoke software stack as NomadPi. This guide assumes you're working from a Mac with SSH access to the mini PC.

**Target state:** The mini PC boots straight into a desktop with KJ Controller and the rotation display running automatically — identical behavior to the Pi.

## Device Specs (Verified 2026-02-18)

| Spec | Value |
|------|-------|
| **CPU** | Intel N97 (4 cores, up to 3.6GHz, x86_64) |
| **RAM** | 16GB |
| **Storage** | 476GB NVMe SSD (ext4), 411GB free |
| **GPU** | Intel Alder Lake-N UHD Graphics |
| **OS** | Linux Mint 22.1 (Xia), based on Ubuntu 24.04 Noble |
| **Kernel** | 6.8.0-71-generic |
| **Desktop** | XFCE (via LightDM) |
| **Audio** | HDA Intel PCH via PipeWire (HDMI stereo output) |
| **Hostname** | `nomadpc` |
| **User** | `nomad` (UID 1000, shell: zsh, autologin enabled) |
| **Display outputs** | HDMI-1, HDMI-2, DP-1, DP-2 |
| **Ethernet** | `enp2s0` (MAC: `84:47:09:5a:1d:13`) |
| **WiFi** | `wlp1s0` (MAC: `9c:12:21:3f:39:43`) |

### Pre-Installed Software

| Package | Version | Notes |
|---------|---------|-------|
| Python | 3.12.3 | System python |
| VLC | 3.0.20 | Already installed |
| conky | 1.19.6 | Already installed |
| yt-dlp | 2025.07.21 | Already installed |
| git | 2.43.0 | Already installed |
| avahi-daemon | — | Already running, broadcasting `nomadpc.local` |
| cloudflared | — | `cloudflared-nomad.service`: remote-managed tunnel `nomad-kjbox` to `kjbox`/`sing` (web, incl. the VNC preview websocket at `kjbox…/websockify`), `kjssh` (SSH) `.nomadkaraoke.com` — see §2.6 |
| Tailscale | — | On Andrew's **beveradb** tailnet as `nomadpc.taildb15c0.ts.net` (100.65.135.97), see §2.5 |
| PipeWire | 1.0.5 | Audio server (replaces PulseAudio/raw ALSA) |

### Not Installed (Need to Set Up)

- Docker (not needed unless future services require it)
- KJ Controller app stack (the repo clone, venv, services)

---

## Phase 1: OS & Base System

### 1.1 Review Current OS (DONE)

The mini PC runs Linux Mint 22.1 (Xia) with XFCE desktop. No reinstall needed.

```bash
ssh nomadlocalkinodirect  # 192.168.8.170 via GL.iNet router
```

### 1.2 Update to Latest

```bash
sudo apt update && sudo apt upgrade -y
sudo reboot
```

### 1.3 Set Hostname

Currently `nomad-karaoke`, needs to be changed to `nomadpc`:

```bash
sudo hostnamectl set-hostname nomadpc
sudo sed -i 's/127\.0\.1\.1.*/127.0.1.1\tnomadpc/' /etc/hosts
sudo systemctl restart avahi-daemon
# Avahi will now broadcast nomadpc.local
```

### 1.4 User (DONE)

User `nomad` (UID 1000) exists with autologin enabled. KJ Controller runs as this user — no root wrapper needed (unlike the Pi).

### 1.5 SSH Key Access (DONE)

SSH key `andrew@beveridge.uk` is already authorized in `/home/nomad/.ssh/authorized_keys`.

Also authorized: `nomad-autopilot@andrewmastech` (the build host's Autopilot key, 2026-12-21; see workspace
`docs/AUTOPILOT.md`).

**Passwords are refused from the internet (2026-12-21).** `kjssh.nomadkaraoke.com` (§2.6) tunnels SSH here with no
Cloudflare Access in front, and tunnel connections arrive from localhost, so password SSH had been reachable from
anywhere. `/etc/ssh/sshd_config.d/10-tunnel-keys-only.conf` sets `PasswordAuthentication no`, with a `Match Address`
block that allows passwords only from LAN (192.168/16, 10/8, 172.16/12) and Tailscale (100.64/10). Keys work from
anywhere. Check with `sudo sshd -T -C addr=127.0.0.1,user=nomad,host=x | grep -i passwordauth` (expect `no`). Undo:
delete the file and `sudo systemctl reload ssh`.

### 1.6 Disable Sleep/Screensaver/Power Management

**NOT YET DONE.** Currently: screensaver lock is ON, idle timeout is 900s (15min).

```bash
# XFCE power management — disable all sleep/blank
xfconf-query -c xfce4-power-manager -p /xfce4-power-manager/dpms-enabled -s false
xfconf-query -c xfce4-power-manager -p /xfce4-power-manager/blank-on-ac -s 0
xfconf-query -c xfce4-power-manager -p /xfce4-power-manager/dpms-on-ac-sleep -s 0
xfconf-query -c xfce4-power-manager -p /xfce4-power-manager/dpms-on-ac-off -s 0

# XFCE screensaver — disable lock
xfconf-query -c xfce4-screensaver -p /lock/enabled -s false
xfconf-query -c xfce4-screensaver -p /saver/enabled -s false

# Disable systemd sleep targets
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

# Disable DPMS at X11 level — add to autostart
echo 'xset s off -dpms' >> ~/.xprofile
```

### 1.7 Graceful Power Loss Handling (CONFIGURED)

The mini PC gets unplugged at the end of gigs without a clean shutdown. All five layers of power-loss hardening are applied:

**1. BIOS: Auto-power-on after power loss**
```bash
# BIOS setting (access during boot, usually DEL or F2):
# Advanced > Power Management > AC Power Loss > "Power On"
```

**2. Filesystems: ext4 with journaling**
```bash
# Root (NVMe)
mount | grep ' / '
# /dev/nvme0n1p2 on / type ext4 (rw,relatime,errors=remount-ro)

# SSD (USB) — reformatted from exFAT to ext4 (2026-02-24)
mount | grep Nomad4TBOne
# /dev/sda1 on /media/nomad/Nomad4TBOne type ext4 (rw,noatime,stripe=512)
```
The SSD uses `noatime` to reduce unnecessary metadata writes.

**3. Kernel: Auto-reboot on panic**
```bash
# /etc/sysctl.d/99-power-loss.conf
kernel.panic = 10
# Reboots automatically 10s after kernel panic (default 0 = hang forever)
```

**4. Journal size cap**
```bash
# /etc/systemd/journald.conf.d/size-limit.conf
[Journal]
SystemMaxUse=200M
# Caps journal at 200M — faster flush after unclean shutdown
```

**5. Atomic writes in application code**

Config and media index files use atomic writes (temp file + fsync + rename) so power loss mid-write cannot corrupt them. See `config.py:save_config_value()` and `media.py:MediaIndex.save()`.

### 1.8 Auto-Login to Desktop (DONE)

Already configured in `/etc/lightdm/lightdm.conf`:
```
autologin-guest=false
autologin-user=nomad
autologin-user-timeout=0
```

Desktop session is XFCE (`/usr/share/xsessions/xfce.desktop`).

### 1.9 Hide Idle Mouse Cursor (DONE, 2026-07-01)

On boot XFCE parks the X pointer dead-center on `:0`, where it sits on top of the
QR "scan to sing" wallpaper, video and overlays and looks unprofessional. mpv
auto-hides its own cursor during fullscreen playback, but the desktop cursor stays
visible at boot and between songs.

Fix: `unclutter-xfixes` auto-hides the pointer whenever it is idle and reappears the
instant it moves (e.g. over VNC), so the operator can still work.

```bash
sudo apt-get install -y unclutter-xfixes
```

**Do not add a `~/.config/autostart` entry for this.** Installing `unclutter-xfixes`
also pulls in the **`unclutter-startup`** package, which already provides the
autostart infrastructure: `/etc/X11/Xsession.d/90unclutter` launches unclutter at
X-session start (before the XFCE desktop even draws), reading its flags from
`/etc/default/unclutter`. A hand-rolled autostart `.desktop` on top of this
double-launches unclutter (two processes every boot).

Just set the flags in `/etc/default/unclutter`:
```bash
sudo sed -i 's|^EXTRA_OPTS=.*|EXTRA_OPTS="--timeout 1 --jitter 5 --ignore-scrolling --start-hidden"|' /etc/default/unclutter
# resulting file should contain:
#   START_UNCLUTTER="true"
#   EXTRA_OPTS="--timeout 1 --jitter 5 --ignore-scrolling --start-hidden"
```

- `--start-hidden` — cursor hidden immediately at X start, before any movement.
- `--timeout 1` — re-hide 1s after the pointer stops moving.
- `--jitter 5` / `--ignore-scrolling` — ignore tiny/scroll movements.

Takes effect at the next login/reboot. To apply now, in the live `:0` session:
```bash
DISPLAY=:0 setsid /usr/bin/unclutter --timeout 1 --jitter 5 --ignore-scrolling --start-hidden --fork
```

Verify **exactly one** instance runs (not two):
```bash
pgrep -a unclutter
```

Confirm the cursor is genuinely hidden at the hardware level (Intel i915). Normal
screenshots can't prove this — `ffmpeg -draw_mouse` composites the cursor from
XFixes regardless of hide state — so read the GPU cursor plane directly. It shows
`visible=hidden` / `[FB:0]` when hidden, and `visible=visible` with a real FB when shown:
```bash
sudo grep -A1 'cursor A]' /sys/kernel/debug/dri/0000:00:02.0/i915_display_info
```

Disable / re-enable:
```bash
pkill unclutter                                    # show cursor again now (until next boot)
# permanent: set START_UNCLUTTER="false" in /etc/default/unclutter
```

---

## Phase 2: Network

### 2.1 Current Network State

The mini PC has both Ethernet and WiFi connected:

| Interface | IP | Subnet | Gateway | Metric | Purpose |
|-----------|-----|--------|---------|--------|---------|
| `enp2s0` (Ethernet) | `192.168.8.170` (DHCP) | 192.168.8.0/24 | 192.168.8.1 | 100 (preferred) | GL.iNet karaoke router |
| `wlp1s0` (WiFi) | `192.168.1.87` (DHCP) | 192.168.1.0/24 | 192.168.1.1 | 600 (fallback) | Home WiFi |

Ethernet already has the lower metric and carries the default route. Good.

### 2.2 Disable WiFi (at venue)

WiFi is useful at home for fallback access. At the venue, disable it:

```bash
# Disable WiFi radio (persists across reboots)
nmcli radio wifi off

# Verify
nmcli general status
# Should show wifi: disabled

# To re-enable:
nmcli radio wifi on
```

### 2.3 Set DHCP Reservation on GL.iNet Router

1. Log into GL.iNet admin panel (http://192.168.8.1)
2. Go to LAN → Static IP Address Binding
3. Bind MAC `84:47:09:5a:1d:13` to a fixed IP (e.g., `192.168.8.170`)

### 2.4 Avahi / mDNS (DONE)

Already installed and running. Broadcasting `nomadpc.local`.

**Recommended:** Restrict Avahi to the ethernet interface only:
```bash
# Edit /etc/avahi/avahi-daemon.conf, add under [server]:
# allow-interfaces=enp2s0

sudo systemctl restart avahi-daemon
```

Verify from Mac:
```bash
ping nomadpc.local
```

### 2.5 Install Tailscale (DONE)

**Re-joined 2026-12-22** to Andrew's **beveradb.github** tailnet (it had been logged out; the old IP 100.82.90.111 is
gone): `nomadpc.taildb15c0.ts.net` = **`100.65.135.97`**. Joined with `tailscale up --hostname=nomadpc
--accept-dns=false` (keep the venue/router DNS: `l.kjbox.cc` depends on it). `tailscaled` is enabled at boot. Disable
key expiry for `nomadpc` in the Tailscale admin, or it drops off around 2027-06-20.

```bash
# If reinstalling:
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
# Follow the auth URL to add to your tailnet
```

### 2.6 Cloudflare Tunnel (CONFIGURED)

A Cloudflare tunnel exposes the KJ Controller web UI, VNC websocket, and SSH remotely.
Since 2026-10-14 it lives in the dedicated **Nomad Karaoke** Cloudflare account
(`4585249dcf5d2f9fb4e075c5382cd071`, zone nomadkaraoke.com `2324a342622e93343cf4e08227d82c02`),
not Andrew's personal account.

- **Tunnel:** `04c88337-f076-45ed-bc19-4ac1222b4228` (name: `nomad-kjbox`), **remote-managed** —
  ingress lives in the Cloudflare API/dashboard, not in a file on the device
- **Service:** `cloudflared-nomad.service` (`ExecStart=/usr/bin/cloudflared --no-autoupdate tunnel run`)
- **Credentials:** `EnvironmentFile=/etc/cloudflared-nomad/env` holding `TUNNEL_TOKEN` (mode 600)

**Hostnames:**
| Hostname | Service | Purpose |
|----------|---------|---------|
| `kjbox.nomadkaraoke.com` | `https://localhost:443` | KJ Controller web UI (Access-gated) |
| `kjssh.nomadkaraoke.com` | `ssh://localhost:22` | SSH remote access (**not** Access-gated; keys only from here, §1.5) |
| `sing.nomadkaraoke.com` | `https://localhost:443` | **Public** singer request form (no Access) |

**Current ingress** (remote config; read it with
`curl -s -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/cfd_tunnel/04c88337-f076-45ed-bc19-4ac1222b4228/configurations" | jq .result.config.ingress`
after `source .envrc` in the workspace root; to change it, GET → edit one rule with jq → PUT, or use
dashboard → Zero Trust → Networks → Tunnels → nomad-kjbox):
```yaml
ingress:
  - hostname: kjssh.nomadkaraoke.com
    service: ssh://localhost:22
  - hostname: kjbox.nomadkaraoke.com
    service: https://localhost:443
    originRequest:
      noTLSVerify: true
  - hostname: sing.nomadkaraoke.com
    service: https://localhost:443
    originRequest:
      noTLSVerify: true
  - service: http_status:404
```

**Notes:**
- `noTLSVerify: true` is needed because the origin uses a mkcert certificate (not publicly trusted)
- The VNC preview websocket is **not** its own hostname: Caddy proxies `kjbox.nomadkaraoke.com/websockify` to websockify (:6080), so it sits behind the KJ Controller Access app. `kjvnc.nomadkaraoke.com` (its own ingress, no Access) was retired 2026-12-22 (kjbox #357, karaoke-gen #1291)
- `sing.nomadkaraoke.com` is served by the same Flask app as `kjbox.*`, but a Flask `before_request` guard blocks every route except `/sing/*` when the Host header matches the public hostname — so admin endpoints can never leak via the public tunnel
- DNS: each hostname is a proxied CNAME to `04c88337-f076-45ed-bc19-4ac1222b4228.cfargotunnel.com` in the Nomad account's nomadkaraoke.com zone

**Legacy tunnel (removed 2026-10-17):** the old locally-managed `cloudflared.service` (tunnel `kjbox`
`1e86a7f5-04e7-4527-b624-49447450443e` in the personal account) was disabled+stopped on NomadPC and the
tunnel deleted from the personal account. Its old config/credentials were moved to
`/etc/cloudflared.legacy-2026-10` as a backup. `cloudflared-nomad` is the only tunnel service.

### 2.7 Cloudflare Access (Zero Trust Auth)

Cloudflare Access protects the tunnel endpoints so only authorized users can access the controller remotely. This is configured in the Cloudflare Zero Trust dashboard (not on the device).

**Setup:** https://one.dash.cloudflare.com/ (Nomad Karaoke account, team domain `nomadkaraoke.cloudflareaccess.com`) → Access → Applications
- **Application "KJ Controller":** Self-hosted, covers `kjbox.nomadkaraoke.com` (and so the VNC preview at `/websockify`). `kjssh` has **no** Access application; SSH is key-only from the tunnel (§1.5)
- **`sing.nomadkaraoke.com`:** **NO Access policy**; this is the singer request form and must be reachable by anyone with a QR
- **Auth method:** One-time PIN — user enters email, receives one-time code
- **Policy (allow):** `andrew.d.beveridge@gmail.com`, `david.t.axe@gmail.com`, any `@nomadkaraoke.com`, any `@beveridge.uk`
- **Service-auth policy:** service token `claude-code-kjbox` for automation (client id/secret in the workspace `.envrc` as `KJBOX_CF_ACCESS_CLIENT_ID`/`KJBOX_CF_ACCESS_CLIENT_SECRET`)
- **Session duration:** 730 hours

When someone visits `https://kjbox.nomadkaraoke.com`, Cloudflare shows a login page before any traffic reaches the device. Visiting `https://sing.nomadkaraoke.com` connects straight through — the KJ Controller's host guard + event token gate the actual request form.

### 2.8 Update SSH Config on Mac

Add to `~/.ssh/config` (all three entries for LAN, Tailscale, and Cloudflare tunnel):
```
# LAN (mDNS — works when on same network)
Host nomadpc
    HostName nomadpc.local
    User nomad
    Port 22

# Tailscale (works from anywhere when Mac Tailscale is running)
Host nomadpcts
    HostName nomadpc.taildb15c0.ts.net
    User nomad
    Port 22

# Cloudflare tunnel (works from anywhere, no Tailscale needed)
# Requires: brew install cloudflare/cloudflare/cloudflared
Host nomadpctunnel
    HostName kjssh.nomadkaraoke.com
    User nomad
    Port 22
    ProxyCommand cloudflared access ssh --hostname %h
```

**Which to use:**
- On the same LAN: `ssh nomadpc`
- Remote with Tailscale running: `ssh nomadpcts` (start Tailscale app on Mac first)
- Remote without Tailscale: `ssh nomadpctunnel` (via `kjssh.nomadkaraoke.com` on the `nomad-kjbox` tunnel; verified working after the 2026-10-14 account move)

---

## Phase 3: Software Stack

### 3.1 Install System Dependencies

Most are already installed. Install any missing ones:

```bash
sudo apt install -y \
    python3-venv \
    python3-pip \
    fonts-dejavu \
    smartmontools \
    curl
```

**Already present:** git, vlc, conky-all, yt-dlp, avahi-daemon.

> **`smartmontools`** provides `smartctl`, used by the System → Stats temperature
> graphs to read the 4TB USB SSD's temperature (a SanDisk Extreme Pro — an NVMe
> drive behind an ASMedia USB bridge, only reachable via `smartctl -d sntasmedia
> /dev/sda`). The app runs as `nomad`, which has passwordless sudo
> (`/etc/sudoers.d/nomad-nopasswd`), so no extra sudoers entry is needed. If
> `smartctl` is absent the SSD graph simply hides — the rest of Stats is
> unaffected.

### 3.2 Clone the Repository

```bash
sudo mkdir -p /opt/nomad
sudo chown nomad:nomad /opt/nomad
git clone https://github.com/nomadkaraoke/kjbox.git /opt/nomad/kjbox
```

### 3.3 Set Up KJ Controller

```bash
cd /opt/nomad/kjbox/kj-controller
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
# Verify psutil installed (needed for system stats dashboard):
python -c "import psutil; print(psutil.__version__)"
```

### 3.4 Create config.json

```bash
cat > /opt/nomad/kjbox/kj-controller/config.json << 'EOF'
{
  "download_folder": "/opt/nomad/YTDownloads",
  "media_folders": [
    "/opt/nomad/YTDownloads",
    "/opt/nomad/Tracks-PublicShare/MP4"
  ],
  "filler_music_dir": "/opt/nomad/FillerMusic",
  "media_index_path": "/opt/nomad/kjbox/kj-controller/media_index.json",
  "log_file": "/opt/nomad/kjbox/kj-controller/kj-controller.log",
  "youtube_cookies_file": "/opt/nomad/kjbox/kj-controller/youtube_cookies.txt",
  "flask_port": 80,
  "enable_vlc": true,
  "audio_devices": {
    "hdmiout": "HDMI Output (TV)"
  },
  "default_audio_device": "hdmiout",
  "tls_cert": "/opt/nomad/kjbox/kj-controller/certs/cert.pem",
  "tls_key": "/opt/nomad/kjbox/kj-controller/certs/key.pem",
  "external_file_list": "/media/nomad/Nomad4TBOne/HyperMule/all-karaoke-files-2025.02.28.txt",
  "external_media_mount": "/media/nomad/Nomad4TBOne",
  "websockify_host": "kjvnc.nomadkaraoke.com"
}
EOF
```

**Config notes:**
- `media_folders` — scanned into a local JSON index (`media_index.json`). Good for small collections like YTDownloads. **Do NOT add large external drives here** — use the external catalog instead.
- `external_file_list` / `external_media_mount` — used by the SQLite FTS5 external catalog system for large collections like HyperMule (~415K files). See [Phase 6: USB External Drive](#phase-6-usb-external-drive) for details.
- `tls_cert` / `tls_key` — when present, Flask serves HTTPS on port 443 instead of HTTP on port 80. See [Phase 5.6](#56-tls-certificates-configured).
- `websockify_host` — set (any non-empty value) to mark the box as tunnel-reachable. When accessing via the tunnel (e.g., `kjbox.nomadkaraoke.com`), the noVNC client connects to `wss://<that page's host>/websockify` (Caddy → :6080, behind Access); the value itself is no longer used as a hostname. When accessing locally (`.local`, `localhost`, or IP), it connects directly to `hostname:6080`. Leave empty if not using a tunnel.
- `rotation_sheet_id` / `rotation_credentials_file` — (optional) Google Sheet ID and GCP service account key for singer rotation integration. When configured, a Rotation panel appears in the KJ Controller UI. Requires sharing the sheet with the service account email (Editor access).

**Audio note:** This mini PC has PipeWire installed, but VLC bypasses it and uses ALSA directly for HDMI audio. PipeWire's HDMI routing doesn't reliably produce sound on this hardware. The `hdmiout` ALSA device (defined in `/etc/asound.conf`) maps directly to `hw:0,7`. See [AUDIO.md](AUDIO.md) for the full NomadPC audio setup and troubleshooting.

#### 3.4.1 History sync to decide (app singers' karaoke log)

Songs sung by singers who linked their Nomad Karaoke account are pushed to decide. It stays inert until both keys are set in `config.json`:

```json
"decide_api_url": "https://<decide API base URL>",
"decide_kjbox_secret": "<value of Secret Manager secret decide-kjbox-secret>",
"box_id": "nomadpc"
```

Get the secret with `gcloud secrets versions access latest --secret=decide-kjbox-secret` (needs Andrew's `gcloud auth login`) and paste it on the box only; never commit it or write it into docs. `box_id` scopes night and history ids, so keep it stable. Restart `kj-controller` after editing (or wait for the next auto-deploy). Check delivery in the log for `history_outbox` lines.

#### 3.4.2 App links (Android assetlinks)

`/.well-known/assetlinks.json` on `sing.nomadkaraoke.com` and `kjbox.cc` lets the Nomad Karaoke Android app open night
links. It lists the SHA-256 signing-certificate fingerprints in `config.json`; with none it serves `[]`. NomadPC has
three (set 2026-10-29): the debug keystore (local dev builds), the EAS upload key (sideloaded release builds) and
Google Play's app signing key (Play installs). They're public values; the source is the Play Console (App integrity
→ App signing) and `eas credentials`.

```json
"app_android_sha256_fingerprints": [
  "FA:C6:17:45:DC:09:03:78:6F:B9:ED:E6:2A:96:2B:39:9F:73:48:F0:BB:6F:89:9B:83:32:66:75:91:03:3B:9C",
  "76:F4:86:63:51:49:04:0D:78:CE:7A:55:18:C3:59:86:64:E2:93:79:6B:A2:94:9B:79:BC:ED:F7:DE:FE:7C:EC",
  "F2:57:4E:69:11:F1:A8:34:F9:F9:D7:DE:C8:77:86:F1:63:D7:9C:7A:23:27:A4:D9:47:70:DE:4B:6A:57:16:63"
]
```

Restart `kj-controller` after editing. Cloudflare caches the file for up to an hour.

### 3.5 Create Data Directories

```bash
mkdir -p /opt/nomad/YTDownloads
mkdir -p /opt/nomad/FillerMusic
# If you have existing media, copy/mount it:
# mkdir -p /opt/nomad/Tracks-PublicShare
```

### 3.6 Platform Detection (DONE — in repo)

The app uses `is_pi()` to decide whether to enable VLC. On the mini PC, this returns `False` because there's no `/boot/dietpi.txt`. The `enable_vlc` config flag was added to support non-Pi devices.

Add `"enable_vlc": true` to `config.json` (already included in 3.4 above).

The code changes are already committed to the repo:
- **`vlc.py`**: `self.enabled` checks `config.get('enable_vlc', False)` alongside `is_pi()`
- **`app.py`**: Platform setup restructured — Pi-specific setup (xhost, dietpi user) is separate from shared device setup (websockify). Websockify starts on any device with `enable_vlc: true`.

### 3.7 Intel Media Driver — non-free (hardware video decode) — REQUIRED

mpv defaults to `hwdec=vaapi` (from `/etc/mpv/mpv.conf`), so the karaoke engine
hardware-decodes video on the Intel iGPU (Alder Lake-N / N97). The stock Ubuntu/Mint
`intel-media-va-driver` is the DFSG **free** repack, which has **broken AV1 decode** — AV1
files (~25% of YouTube downloads) crash mpv with a SIGSEGV in `libavcodec`. Install Intel's
full upstream **non-free** driver:

```bash
sudo apt-get install -y intel-media-va-driver-non-free
# Verify AV1 decode is offered:
LIBVA_DRIVER_NAME=iHD vainfo | grep -i av1     # expect: VAProfileAV1Profile0 : VAEntrypointVLD
```

No reboot needed — VA-API drivers load per mpv process, so just relaunch the engine
(`POST /fix_audio`, or `sudo systemctl restart kj-controller`). Confirm hardware decode by
playing an AV1 file and checking mpv's `hwdec-current` reads `vaapi` (not a fallback to
software `libdav1d`).

**Rollback:** `sudo apt-get install intel-media-va-driver` restores the free driver (both
satisfy `va-driver-all`).

Full diagnosis: [CHANGELOG.md](CHANGELOG.md) § 2026-07-05 and
[archive/2026-07-05-mpv-av1-crash-findings.md](archive/2026-07-05-mpv-av1-crash-findings.md).

---

## Phase 4: Systemd Services

### 4.1 KJ Controller Service

```bash
sudo tee /etc/systemd/system/kj-controller.service << 'EOF'
[Unit]
Description=KJ Controller - Karaoke Show Management
After=network.target graphical.target
Wants=graphical.target

[Service]
Type=simple
User=nomad
WorkingDirectory=/opt/nomad/kjbox/kj-controller
Environment=DISPLAY=:0
Environment=HOME=/home/nomad
Environment=XDG_RUNTIME_DIR=/run/user/1000
# Port 80 requires this capability (or run as root)
AmbientCapabilities=CAP_NET_BIND_SERVICE
# Only kill the Python process, not VLC children (they survive restarts)
KillMode=process
ExecStartPre=+/opt/nomad/kjbox/kj-controller/fix-hdmi-audio.sh
ExecStart=/opt/nomad/kjbox/kj-controller/venv/bin/python /opt/nomad/kjbox/kj-controller/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=graphical.target
EOF
```

**Note:** `XDG_RUNTIME_DIR` is needed for PipeWire audio access (PipeWire runs as the `nomad` user and its socket is at `/run/user/1000/pipewire-0`). If `CAP_NET_BIND_SERVICE` doesn't work for port 80, use port 8080 instead.

The `+` prefix on `ExecStartPre` makes `fix-hdmi-audio.sh` run as root (needed to write `/etc/asound.conf` and enable ALSA mixer controls), even though the main service runs as `nomad`.

The web UI **AV Output → Reset All** button also runs this script (via `POST /av/reset`). That call comes from the Flask process (running as `nomad`), so a separate sudoers entry is required:

```bash
echo 'nomad ALL=(root) NOPASSWD: /opt/nomad/kjbox/kj-controller/fix-hdmi-audio.sh' \
    | sudo tee /etc/sudoers.d/kj-fix-hdmi
sudo chmod 440 /etc/sudoers.d/kj-fix-hdmi
sudo visudo -c  # verify no syntax errors
```

### 4.2 Auto-Deploy Service

```bash
sudo tee /etc/systemd/system/kj-autodeploy.service << 'EOF'
[Unit]
Description=KJ Controller Auto-Deploy from GitHub
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=nomad
ExecStart=/opt/nomad/kjbox/kj-controller/auto-deploy.sh
Restart=always
RestartSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# Make sure auto-deploy.sh is executable
chmod +x /opt/nomad/kjbox/kj-controller/auto-deploy.sh
```

### 4.3 Rotation Display Service

```bash
sudo tee /etc/systemd/system/rotation-display.service << 'EOF'
[Unit]
Description=Karaoke Rotation Display Overlay
After=graphical.target

[Service]
Type=simple
User=nomad
Environment=DISPLAY=:0
Environment=XAUTHORITY=/home/nomad/.Xauthority
ExecStart=/usr/bin/conky -c /opt/nomad/kjbox/desktop/rotation.conkyrc
Restart=always
RestartSec=5

[Install]
WantedBy=graphical.target
EOF
```

**Note:** XFCE uses `own_window_type = 'desktop'` or `'dock'` for conky. The LXDE-specific `'dock'` workaround for PCManFM may not be needed — test and adjust `rotation.conkyrc` if the overlay doesn't appear correctly.

### 4.4 Overlay Display Service

```bash
sudo tee /etc/systemd/system/overlay-display.service << 'EOF'
[Unit]
Description=Karaoke Overlay Display Engine
After=graphical.target

[Service]
Type=simple
User=nomad
Environment=DISPLAY=:0
Environment=XAUTHORITY=/home/nomad/.Xauthority
ExecStart=/opt/nomad/kjbox/kj-controller/venv/bin/python /opt/nomad/kjbox/desktop/overlay_engine.py
Restart=always
RestartSec=5

[Install]
WantedBy=graphical.target
EOF
```

### 4.5 Enable All Services

```bash
sudo systemctl daemon-reload
sudo systemctl enable kj-controller kj-autodeploy rotation-display overlay-display
sudo systemctl start kj-controller kj-autodeploy rotation-display overlay-display
```

---

## Phase 5: Display & Audio

### 5.1 HDMI Audio (VERIFIED WORKING)

Audio uses direct ALSA to HDMI, bypassing PipeWire. PipeWire's HDMI routing does not reliably produce sound on this hardware (audio flows through PipeWire's pipeline but nothing comes out of the TV).

**Step 1: Create `/etc/asound.conf`:**
```bash
sudo tee /etc/asound.conf << 'EOF'
# HDMI audio output via Intel HDA HDMI 1 (connected to TV)
pcm.hdmiout {
    type plug
    slave {
        pcm "hw:0,7"
    }
}

ctl.hdmiout {
    type hw
    card 0
}
EOF
```

**Step 2: Keep PipeWire on analog profile** (so it doesn't lock the HDMI device):
```bash
sudo -u nomad XDG_RUNTIME_DIR=/run/user/1000 pactl set-card-profile alsa_card.pci-0000_00_1f.3 "output:analog-stereo+input:analog-stereo"
```

**Step 3: Test audio:**
```bash
speaker-test -D hdmiout -c 2 -t sine -f 440 -l 1
```

**VLC audio:** VLC uses `--aout alsa --alsa-audio-device hdmiout` (configured via `default_audio_device` in config.json). See [AUDIO.md](AUDIO.md) for full details and troubleshooting.

### 5.2 Display (VERIFIED)

Currently connected: HDMI-1 at 1920x1080@60Hz.

Available outputs: HDMI-1, HDMI-2, DP-1, DP-2.

```bash
DISPLAY=:0 xrandr
# HDMI-1 connected 1920x1080+0+0
# HDMI-2 disconnected
# DP-1 disconnected
# DP-2 disconnected
```

For multi-display (e.g., HDMI splitter or separate outputs):
```bash
# Mirror HDMI-1 to HDMI-2
xrandr --output HDMI-2 --same-as HDMI-1 --auto

# Or extend desktop
xrandr --output HDMI-2 --right-of HDMI-1 --auto
```

### 5.3 Rotation Display Background

The conky overlay uses a 1920x1080 background image for faux transparency:

```bash
# Set the XFCE desktop wallpaper to the Nomad background
xfconf-query -c xfce4-desktop -p /backdrop/screen0/monitorHDMI-1/workspace0/last-image \
  -s /opt/nomad/kjbox/desktop/nomad-kjbox-desktop-background-4k.jpg

# Regenerate rotation-bg.png if needed (requires Pillow)
cd /opt/nomad/kjbox/desktop
python3 -c "
from PIL import Image
img = Image.open('nomad-kjbox-desktop-background-4k.jpg')
img.resize((1920, 1080), Image.LANCZOS).save('rotation-bg.png', 'PNG')
"
```

### 5.4 Conky Font Check

```bash
# Verify DejaVu Sans is available (used by rotation display)
fc-list | grep -i "dejavu sans"
# If not installed:
sudo apt install -y fonts-dejavu
```

### 5.5 VNC Screen Preview

For the browser-based VNC preview in KJ Controller, you'll need a VNC server:

```bash
# Install x11vnc (lightweight, shares physical display like RealVNC on the Pi)
sudo apt install -y x11vnc

# Set a VNC password
x11vnc -storepasswd

# Create a systemd service
sudo tee /etc/systemd/system/x11vnc.service << 'EOF'
[Unit]
Description=x11vnc VNC Server
After=display-manager.service

[Service]
Type=simple
User=nomad
Environment=DISPLAY=:0
Environment=XAUTHORITY=/home/nomad/.Xauthority
ExecStart=/usr/bin/x11vnc -display :0 -auth /home/nomad/.Xauthority -forever -shared -rfbport 5900 -rfbauth /home/nomad/.vnc/passwd
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now x11vnc
```

**Important flags:**
- `-shared` — allows multiple simultaneous VNC connections. Without this, a new connection kicks the existing one.
- `After=display-manager.service` + `WantedBy=multi-user.target` — avoids ordering cycle with `graphical.target` during shutdown.

**Who can reach VNC (2026-12-22):** only localhost, the KJ LAN (GL.iNet 192.168.8.0/24) and the tailnet; venue or
guest Wi-Fi clients are refused. Enforced in three places:
- x11vnc (:5900): drop-in `/etc/systemd/system/x11vnc.service.d/10-allow-networks.conf` adds
  `-allow 127.0.0.1,192.168.8.,100.` (others are dropped right after the RFB version exchange).
- websockify (:6080): `"websockify_listen": "127.0.0.1"` in NomadPC's local `config.json` (kjbox #359).
- Caddy `/websockify` (the KJ page's VNC preview): `remote_ip` allowlist in `deploy/Caddyfile`; via the tunnel it is
  behind the KJ Controller Access app.

**Viewing the screen from a Mac with RealVNC Viewer** (x11vnc on :5900, VNC password auth):
- Anywhere, with Tailscale on: `nomadpc.taildb15c0.ts.net`. Use this one by default.
- On the KJ LAN with no internet (Tailscale may not connect): `nomadpc.local`, or `192.168.8.170` if mDNS is flaky.
- Fallback with no Tailscale: forward through SSH (key-only via kjssh):
  `ssh -f -N -L 127.0.0.1:5901:localhost:5900 nomadpctunnel`, then connect RealVNC to `localhost:5901`.
  Andrew's laptop has this as `nomadpc-vnc` (`~/.local/bin`; `nomadpc-vnc stop` closes the forward).

**Note:** The Pi uses RealVNC (proprietary, RA2ne auth). The mini PC uses x11vnc (open source, standard VNC auth). The websockify + noVNC browser preview should work with either — the key difference is the auth type. x11vnc uses standard VNC password auth which noVNC handles natively (no `serververification` workaround needed).

### 5.6 TLS Certificates (CONFIGURED)

TLS is required for HTTPS (the VNC preview uses `crypto.subtle` which needs a secure context).

```bash
# On Mac (one-time CA install):
brew install mkcert && mkcert -install

# Generate cert for all access methods:
mkcert nomadpc.local nomadpc 192.168.8.170 localhost 127.0.0.1

# Deploy to device:
ssh nomadpc 'mkdir -p /opt/nomad/kjbox/kj-controller/certs'
scp nomadpc.local+4.pem nomadpc:/opt/nomad/kjbox/kj-controller/certs/cert.pem
scp nomadpc.local+4-key.pem nomadpc:/opt/nomad/kjbox/kj-controller/certs/key.pem
```

Add to `config.json`:
```json
{
  "tls_cert": "/opt/nomad/kjbox/kj-controller/certs/cert.pem",
  "tls_key": "/opt/nomad/kjbox/kj-controller/certs/key.pem"
}
```

When TLS certs are present, Flask auto-switches from port 80 to **port 443** (HTTPS). Websockify also uses the certs for WSS on port 6080.

**Trusting the cert on other devices:**
- **Mac:** `mkcert -install` (adds CA to macOS keychain, one-time)
- **Android:** Copy `$(mkcert -CAROOT)/rootCA.pem` to the phone, install via Settings → Security → Install CA certificate
- **Via tunnel:** Not needed — `kjbox.nomadkaraoke.com` uses Cloudflare's own trusted cert

### 5.7 Performance Monitor Artifacts

The KJ Controller Performance panel (added v0.69.0) reads playback/GPU/CPU/VNC metrics
read-only, but its A/B controls change live state and need two one-time device grants.

**Sudoers** — lets the Flask process (running as `nomad`) start/stop the overlay engine and
run the GPU-clock helper without a password:
```bash
sudo tee /etc/sudoers.d/kj-perf >/dev/null <<'EOF'
nomad ALL=(root) NOPASSWD: /usr/bin/systemctl start overlay-display, /usr/bin/systemctl stop overlay-display
nomad ALL=(root) NOPASSWD: /opt/nomad/kjbox/kj-controller/set-gpu-clock.sh
EOF
sudo chmod 440 /etc/sudoers.d/kj-perf
sudo visudo -c   # verify no syntax errors
```

**GPU-clock helper** — ships in the repo at `kj-controller/set-gpu-clock.sh`; make sure it's
executable after a deploy:
```bash
chmod +x /opt/nomad/kjbox/kj-controller/set-gpu-clock.sh
```

**Notes:**
- The **compositor** toggle (`xfconf-query … use_compositing`) runs as `nomad` with `DISPLAY=:0` —
  no sudo needed. It briefly flickers the screen.
- The **GPU max-clock** pin raises `rps_min_freq_mhz` to the hardware ceiling to test whether
  sustained-load drops are caused by the iGPU declining to boost (observed: act stuck at 1000 MHz
  while max is 1200 MHz). It is **experimental**.
- Both the compositor and GPU-clock toggles are **not persisted across reboot** — an experiment
  must not silently become permanent config.
- The overlay engine self-reports its FPS to `/tmp/kj-overlay-perf.json` (written by
  `desktop/overlay_engine.py`); the sampler reads it. No setup needed.
- **Recordings** (v0.70.0): the Record button writes one JSONL session per capture to
  `perf_recordings_dir` (config.json; default `~/kjdata/perf_recordings` → `/home/nomad/kjdata/perf_recordings`
  on NomadPC). Each line is one 1 Hz sample; sessions are listed/summarised/downloaded from the panel.
  These persist across reboot — prune the dir if it grows.
- With none of the above applied, the panel still works read-only; only the state-changing
  buttons return an error.

---

## Phase 6: USB External Drive

### 6.1 Mount the Drive

The 4TB SanDisk Extreme Pro SSD contains the full karaoke catalog (HyperMule). It uses **ext4** (reformatted from exFAT on 2026-02-24 for power-loss safety — exFAT has no journal).

```bash
# Check the drive is detected
lsblk -o NAME,SIZE,FSTYPE,LABEL
# Should show: sda1  3.6T  ext4  Nomad4TBOne

# Create mount point and mount
sudo mkdir -p /media/nomad/Nomad4TBOne
sudo mount /dev/sda1 /media/nomad/Nomad4TBOne
sudo chown nomad:nomad /media/nomad/Nomad4TBOne

# Verify
ls /media/nomad/Nomad4TBOne/HyperMule/
```

### 6.2 Persist in fstab

Add an fstab entry so the drive auto-mounts on boot:

```bash
# Get the UUID
sudo blkid /dev/sda1
# UUID="b5ec3a27-4477-467e-a002-fd7ab8b3b755" (will vary per drive)

# Add to fstab — nofail prevents boot hang if drive is unplugged, noatime reduces metadata writes
echo 'UUID=b5ec3a27-4477-467e-a002-fd7ab8b3b755 /media/nomad/Nomad4TBOne ext4 defaults,noatime,nofail 0 2' | sudo tee -a /etc/fstab
```

**Notes:**
- `nofail` — system boots normally even if the drive isn't plugged in
- `noatime` — skips access-time metadata updates on reads (reduces writes, extends SSD life)
- `0 2` — enables fsck on boot (after root filesystem)
- Replace the UUID with the actual value from `blkid`


### 6.2.1 Disable UAS for the SanDisk Extreme Pro

The SanDisk Extreme Pro (USB id `0781:55af`) wedges under the Linux `uas` driver ("Medium not present", every read
EIO, only a physical replug recovers it — see TROUBLESHOOTING.md). Force the plain `usb-storage` driver (upstream
kernels ≥ mid-2025 do this automatically):

```bash
echo 'options usb-storage quirks=0781:55af:u' | sudo tee /etc/modprobe.d/sandisk-extreme-pro-no-uas.conf
sudo update-initramfs -u
# The modprobe.d file only applies when usb-storage is (re)loaded. To apply it live
# without a reboot, set the running parameter too, then replug the drive (or
# re-authorize it: unmount, echo 0 then 1 > /sys/bus/usb/devices/2-1/authorized, remount):
echo 0781:55af:u | sudo tee /sys/module/usb_storage/parameters/quirks
# verify:
lsusb -t | grep -i "mass storage"   # Driver=usb-storage (not uas)
```

### 6.2.2 Library SSD remote power-cycle (uhubctl hub)

The SSD hangs in a way only a power cut fixes, so it sits on a hub that can switch power per port:
**Rosonway RSH-A37S** 7-port powered USB 3.0 hub (Realtek `0bda:5411` USB2 half / `0bda:0411` USB3 half), installed
2026-12-11. NomadPC → hub (USB-A) → **USB-C to USB-A 3.x cable** → SSD. A USB-A-to-C *adapter* gave USB2 only (35 MB/s);
the proper cable gives 5 Gbps (~386 MB/s). Every port button on the hub must stay pressed IN, because software
can't switch on a port whose button is out.

When the drive fails real reads for ~20 s, kj-controller power-cycles it by itself (`ssd_power_cycler.py` →
`sudo -n kj-controller/ssd-power-cycle.sh`): pause the catalogue sync, unmount (lazily if the drive is hung), give
the NVMe a clean shutdown when it still answers, cut the port's power for 10 s, restore it, remount, resume the sync.
At most 2 automatic attempts per outage, at least 2 minutes apart. After that the banner asks for a replug.

The KJ can also do it by hand: **Restart SSD** on the red banner (once the automatic restart isn't running) and in
System → Library SSD. Two clicks to confirm; it ignores the automatic attempt limits. Sleep mode uses the same helper:
entering sleep unmounts the drive, shuts it down and switches its port off (`--power-off`); waking switches it on and
remounts it (`--power-on`). The drive monitor stays quiet while sleep mode is on.

Setup (once per box):
```bash
sudo apt install uhubctl
sudo uhubctl                       # find the hub: it must say "ppps"; note both halves' locations
lsusb -t | grep -i "mass storage"  # find the SSD's port (e.g. "Port 001" under hub 4-2)
# Set HUBS and PORT below to what the two commands above showed (these are NomadPC's values).
sudo mkdir -p /etc/kjbox
sudo tee /etc/kjbox/ssd-power-cycle.conf >/dev/null <<'EOF2'
MOUNT=/media/nomad/Nomad4TBOne
HUBS="4-2 3-7"      # the hub's USB3 half, then its USB2 half
PORT=1
OFF_SECONDS=10
SYNC_TIMER=nomad-master-sync.timer
EOF2
sudo chmod 644 /etc/kjbox/ssd-power-cycle.conf
echo 'nomad ALL=(root) NOPASSWD: /opt/nomad/kjbox/kj-controller/ssd-power-cycle.sh' | sudo tee /etc/sudoers.d/kj-ssd-power-cycle
sudo chmod 440 /etc/sudoers.d/kj-ssd-power-cycle && sudo visudo -c
```
The feature is off on any box without `/etc/kjbox/ssd-power-cycle.conf`; `"external_media_auto_power_cycle": false`
in config.json also turns it off. Manual run (no show on): `sudo /opt/nomad/kjbox/kj-controller/ssd-power-cycle.sh`.

While the helper has the catalogue sync paused it keeps `/run/kjbox-ssd-sync-paused`. The sync resumes as soon as the
drive is mounted again, including after a manual replug: kj-controller runs `ssd-power-cycle.sh --resume-sync` when the
drive recovers. A timer someone stopped by hand has no marker and is left stopped.

**Never run `smartctl` against this drive** (not even once to read counters): NVMe passthrough through its ASMedia
bridge is a known trigger for the hang.

### 6.3 Filler Music

Copy filler music tracks to `/opt/nomad/FillerMusic/`. These play between karaoke songs.

```bash
# Example: copy from legacy KJ software data folder
cp /home/nomad/kjdata/filler/*.mp3 /opt/nomad/FillerMusic/
# Or from an external source
```

### 6.4 Migrate Legacy YouTube Downloads

If the device has videos from a previous KJ software (e.g., in `/home/nomad/kjdata/videos/`), they need to be renamed to match our naming convention: `{youtube_id}__{channel}__{title}.mp4`.

The legacy format uses random 8-char IDs with JSON sidecar files containing metadata:
```
# Legacy: 03rwuq20.mp4 + 03rwuq20.json
# JSON:   {"id": "03rwuq20", "title": "...", "original_url": "https://youtube.com/watch?v=..."}
#
# New:    gkBGrVCd4uc__Unknown__Megan Moroney - 6 Months Later (Karaoke Version).mp4
```

A migration script extracts the YouTube ID from `original_url` and the title from each JSON file. The channel is set to "Unknown" since the legacy format doesn't store it. The script is idempotent (skips files that already exist in the destination).

See `scripts/migrate_legacy_videos.py` in this repo (or write one using the pattern in `kj-controller/utils.py:sanitize_filename_part`).

### 6.5 Build External Catalog (HyperMule)

The KJ Controller has **two separate indexing systems** — understanding this is critical:

| System | Storage | Scan Method | Best For |
|--------|---------|-------------|----------|
| **Local Media Index** | JSON file (`media_index.json`) | Directory walk via `POST /rescan` | Small collections (YTDownloads, <10K files) |
| **External Catalog** | SQLite + FTS5 (`external_media.db`) | Manifest file via `POST /catalog/build` | Large catalogs (HyperMule, 400K+ files) |

**Do NOT add large external drives to `media_folders`** — the directory walk is slow and the JSON index will be huge. Use the external catalog instead.

The external catalog reads from a text manifest file (one file path per line). HyperMule ships with one:

```bash
ls /media/nomad/Nomad4TBOne/HyperMule/all-karaoke-files-2025.02.28.txt
# ~415K lines
```

The manifest was generated on macOS, so paths start with `/Volumes/Nomad4TBOne/`. The catalog builder auto-rewrites these to the Linux mount point using `external_media_mount` from config.json (`/Volumes/Nomad4TBOne/` → `/media/nomad/Nomad4TBOne/`).

**Build the catalog** (one-time, takes ~10 seconds for 415K entries):

```bash
# Restart controller to pick up config changes first
sudo systemctl restart kj-controller
sleep 5

# Trigger the build
curl -s -X POST http://localhost/catalog/build
# {"success": true, "count": 414933}

# Verify search works
curl -s 'http://localhost/search?q=bohemian+rhapsody' | python3 -m json.tool | head -20
```

The catalog is also rebuilt automatically by `auto-deploy.sh` after each code deploy (15-second delay).

**To regenerate the manifest** (if files change on the drive):
```bash
# From Mac (where the drive is /Volumes/Nomad4TBOne):
find /Volumes/Nomad4TBOne/HyperMule -type f > /Volumes/Nomad4TBOne/HyperMule/all-karaoke-files-$(date +%Y.%m.%d).txt

# Then rebuild the catalog on the device:
curl -s -X POST http://localhost/catalog/build
```

**How search works in the UI:**
- The search box searches both systems simultaneously
- Local results: filtered in-browser from the JSON index
- Catalog results: FTS5 full-text search with diacritics normalization (é→e, ø→o, etc.)
- Results shown in unified list with "Your Library" vs "Catalog" sections

---

## Phase 7: Verification

### 7.1 Service Status

```bash
systemctl status kj-controller
systemctl status kj-autodeploy
systemctl status rotation-display
systemctl status overlay-display
systemctl status avahi-daemon
systemctl status cloudflared-nomad   # the only tunnel (legacy `cloudflared` removed 2026-10-17)
```

### 7.2 KJ Controller Web UI

From your Mac:
```bash
curl -sk https://nomadpc.local/status
# Should return JSON with player state

# Open in browser:
# https://nomadpc.local      (local network)
# https://kjbox.nomadkaraoke.com  (remote, via Cloudflare tunnel + Access)
```

### 7.3 VLC Playback

Test from the web UI — download a test video and play it. Verify:
- Video displays fullscreen on the HDMI output
- Audio comes through HDMI
- Filler music fades out before karaoke and fades back in after

### 7.4 Rotation Display

Check if the conky overlay is visible on the desktop. If not:
```bash
journalctl -u rotation-display --no-pager -l | tail -20
# Common issues:
# - Wrong DISPLAY variable
# - Font not found
# - Background image path incorrect
# - XFCE may need different own_window_type than LXDE
```

### 7.5 Auto-Deploy

```bash
journalctl -u kj-autodeploy --no-pager | tail -10
# Should show "Auto-deploy started (polling every 60s)"
```

### 7.6 mDNS

```bash
# From Mac:
ping nomadpc.local
ssh nomadpc  # via your .ssh/config
```

### 7.7 Reboot Test

The most important test — verify everything comes back after a cold boot:

```bash
sudo reboot
# Wait for it to come back up (15-30 seconds — SSD is much faster than Pi's SD card)
# Then verify all services are running:
ssh nomadpc 'systemctl is-active kj-controller kj-autodeploy rotation-display overlay-display avahi-daemon cloudflared-nomad'
curl -sk https://nomadpc.local/status
```

---

## Differences from Pi Setup

| Aspect | NomadPi (Raspberry Pi 4) | Mini PC (`nomadpc`) |
|--------|--------------------------|---------------------------|
| **CPU** | 4-core ARM (BCM2711) | Intel N97 (4-core x86_64, 3.6GHz) |
| **RAM** | 2GB | 16GB |
| **Storage** | 256GB SD card | 476GB NVMe SSD |
| **OS** | DietPi (Debian 13 Trixie) | Linux Mint 22.1 Xia (Ubuntu Noble) |
| **Desktop** | LXDE (via LightDM) | XFCE (via LightDM) |
| **User** | root (VLC wrapped as dietpi) | `nomad` (VLC runs directly) |
| **Audio** | Raw ALSA + custom EDID + iec958 plugin | Direct ALSA `hw:0,7` (bypasses PipeWire) |
| **VLC launch** | `sudo -u dietpi env DISPLAY=:0 cvlc` | `cvlc` directly |
| **VNC** | RealVNC (proprietary, RA2ne auth) | x11vnc (open source, standard VNC auth) |
| **Platform detection** | `is_pi()` = True | Needs `enable_vlc: true` in config |
| **Remote access** | Tailscale + Cloudflare tunnel | Tailscale + Cloudflare tunnel (`kjbox.nomadkaraoke.com`) |
| **Boot time** | ~45 seconds | ~15 seconds |
| **HDMI ports** | 2 (micro-HDMI) | 2 HDMI + 2 DisplayPort |

---

## Setup Checklist

### Completed (2026-02-18/19)

- [x] Set hostname to `nomadpc` (Phase 1.3)
- [x] Disable sleep/screensaver (Phase 1.6)
- [x] Restrict Avahi to `enp2s0` only (Phase 2.4)
- [x] Install Tailscale (Phase 2.5)
- [x] Clone repo and set up KJ Controller venv (Phase 3.2-3.3)
- [x] Create `config.json` with `enable_vlc` flag (Phase 3.4)
- [x] Apply platform detection patches to `app.py` and `vlc.py` (Phase 3.6)
- [x] Create and enable systemd services (Phase 4)
- [x] Set desktop wallpaper to Nomad background (Phase 5.3)
- [x] Install and configure x11vnc for VNC preview (Phase 5.5)
- [x] Set HDMI output to 1920x1080 with boot persistence
- [x] Verify HDMI audio works via direct ALSA `hdmiout` device (speaker-test + VLC)
- [x] Mount USB SSD and add to fstab (Phase 6.1-6.2)
- [x] Copy filler music (Phase 6.3)
- [x] Migrate 697 legacy YouTube downloads to new naming convention (Phase 6.4)
- [x] Build external catalog — 414,933 entries indexed (Phase 6.5)
- [x] Reboot test — all services survive (Phase 7.7)
- [x] Add NOPASSWD sudo for `nomad` user
- [x] Generate and deploy TLS certs with mkcert (Phase 5.6)
- [x] Configure Cloudflare tunnel for web UI + VNC (Phase 2.6)
- [x] Configure Cloudflare Access (Zero Trust auth) (Phase 2.7)
- [x] Commit platform detection patches to repo (Phase 3.6)
- [x] Fix auto-deploy sudo for systemctl (auto-deploy.sh)
- [x] Smart websockify routing — LAN direct, tunnel via hostname (templates/index.html)

### Completed (2026-02-24)

- [x] Reformat USB SSD from exFAT to ext4 for power-loss safety (Phase 6.1)
- [x] Restore 413,670 files (3.44 TB) from HDD backup to reformatted SSD
- [x] Power-loss hardening (Phase 1.7): kernel.panic=10, journal cap 200M, SSD noatime, atomic JSON writes

### Remaining

- [ ] Run `sudo apt update && sudo apt upgrade -y` (341 packages pending, mirror hash issue)
- [ ] Check BIOS for "Power On After Power Loss" setting (Phase 1.7) — requires physical access
- [ ] Set DHCP reservation on GL.iNet router for `84:47:09:5a:1d:13` (Phase 2.3)
- [ ] Copy `youtube_cookies.txt` from Pi if needed
- [ ] Test with HDMI splitter + projector at venue
- [ ] Harden SSH: disable password authentication (Phase 1.5)
