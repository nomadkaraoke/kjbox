#!/bin/bash
# ssd-power-cycle.sh: power-cycle the external library SSD through its
# uhubctl-capable USB hub port, then remount it. Run as root (kj-controller
# calls it with `sudo -n`, see docs/MINIPC-SETUP.md "Library SSD remote power-cycle").
#
# Graceful when the drive still responds (sync, umount, udisksctl power-off so
# the NVMe gets a clean shutdown), forced when it is hung (lazy umount, then cut
# power anyway: no worse than pulling the cable). Every step that touches the
# drive runs under a deadline, because a wedged USB bridge can leave syscalls
# blocked forever.
#
# Settings come from a root-owned file (default /etc/kjbox/ssd-power-cycle.conf):
#   MOUNT=/media/nomad/Nomad4TBOne   # fstab mount point of the drive
#   HUBS="4-2 3-7"                   # uhubctl -l locations: the hub's USB3 AND USB2 halves
#   PORT=1                           # hub port the drive is plugged into
#   OFF_SECONDS=10                   # how long the port stays unpowered
#   SYNC_TIMER=nomad-master-sync.timer  # paused while the drive is away
#
# Modes:
#   --cycle (default)  power-cycle and remount (hung drive, or the KJ's "Restart SSD")
#   --power-off        unmount, clean shutdown, port off, and leave it off (sleep mode)
#   --power-on         port on, wait for the drive, remount (waking from sleep)
#   --resume-sync      only resume a catalogue sync this helper paused, once the
#                      drive is mounted again (kj-controller calls it when the
#                      drive recovers, e.g. after a manual replug)
#
# Exit codes: 0 done, 1 failed, 2 bad mode, 3 not configured, 4 already running.

set -u

CONF="${KJBOX_SSD_CONF:-/etc/kjbox/ssd-power-cycle.conf}"
LOCK="${KJBOX_SSD_LOCK:-/run/kjbox-ssd-power-cycle.lock}"
POLL="${KJBOX_SSD_POLL:-0.2}"
# Present while this helper holds the catalogue sync paused. Kept across runs
# (a failed attempt, then a later one or a manual replug) and cleared only once
# the drive is mounted and the timer is running again. A timer an operator
# stopped by hand has no marker and is left alone.
SYNC_MARKER="${KJBOX_SSD_SYNC_MARKER:-/run/kjbox-ssd-sync-paused}"

# kj-controller reads our output through a pipe. If it restarts mid-cycle (an
# auto-deploy) the pipe closes; a write must then never kill the script,
# least of all between "port off" and "port on".
trap '' PIPE HUP
log() {
    # External echo: a failed write by the builtin stays buffered in the shell
    # and leaks into the next $(...) substitution.
    /bin/echo "ssd-power-cycle: $*" 2>/dev/null || true
    logger -t ssd-power-cycle -- "$*" 2>/dev/null || true
}
fail() { log "RESULT failed: $1"; exit "${2:-1}"; }

[ -r "$CONF" ] || fail "not configured ($CONF missing)" 3
# shellcheck disable=SC1090
. "$CONF"
[ -n "${MOUNT:-}" ] && [ -n "${HUBS:-}" ] && [ -n "${PORT:-}" ] || fail "MOUNT, HUBS and PORT must be set in $CONF" 3
OFF_SECONDS="${OFF_SECONDS:-10}"
DEVICE_WAIT="${DEVICE_WAIT:-60}"
SYNC_TIMER="${SYNC_TIMER:-}"

exec 9>"$LOCK" || fail "cannot open lock $LOCK"
flock -n 9 || fail "already running" 4

# run_with_deadline SECONDS CMD...: CMD's exit status, or 124 if it is still
# running at the deadline. A process stuck in uninterruptible I/O ignores
# SIGKILL, so it is abandoned rather than waited on.
run_with_deadline() {
    local secs=$1; shift
    # 9>&-: a child stuck in I/O must not keep holding the helper's lock.
    "$@" 9>&- &
    local pid=$! start=$SECONDS
    while kill -0 "$pid" 2>/dev/null; do
        if [ $((SECONDS - start)) -ge "$secs" ]; then
            kill -9 "$pid" 2>/dev/null
            return 124
        fi
        sleep "$POLL"
    done
    wait "$pid"
}

port_off=0
on_exit() {
    # Whatever happened, never leave the drive's port unpowered.
    if [ "$port_off" = 1 ]; then
        for hub in $HUBS; do
            run_with_deadline 20 uhubctl -l "$hub" -p "$PORT" -a on >/dev/null \
                || log "uhubctl could not switch on hub $hub port $PORT while exiting"
        done
        log "switched port $PORT back on while exiting"
    fi
    restore_timer
}
restore_timer() {
    # Only resume the catalogue sync when the drive is really back: with the
    # mount point empty it would copy the whole catalogue onto the root disk.
    if [ -n "$SYNC_TIMER" ] && [ -e "$SYNC_MARKER" ]; then
        if mountpoint -q "$MOUNT"; then
            systemctl start "$SYNC_TIMER" && rm -f "$SYNC_MARKER" && log "resumed $SYNC_TIMER"
        else
            log "left $SYNC_TIMER stopped: drive is not mounted"
        fi
    fi
}

MODE="${1:---cycle}"
case "$MODE" in
    --resume-sync) restore_timer; exit 0 ;;
    --cycle|--power-off|--power-on) ;;
    *) fail "unknown mode $MODE (use --cycle, --power-off, --power-on or --resume-sync)" 2 ;;
esac

trap on_exit EXIT

pause_sync() {
    if [ -n "$SYNC_TIMER" ] && systemctl is-active --quiet "$SYNC_TIMER"; then
        touch "$SYNC_MARKER"
        systemctl stop "$SYNC_TIMER"
        log "paused $SYNC_TIMER"
        local service="${SYNC_TIMER%.timer}.service"
        for _ in $(seq 1 30); do
            systemctl is-active --quiet "$service" || break
            sleep 1
        done
    fi
}

# Unmount (lazily if the drive is hung or busy), then give the NVMe a clean
# shutdown if it still answers.
take_drive_offline() {
    local disk="" graceful=1 src
    if mountpoint -q "$MOUNT"; then
        src=$(findmnt -n -o SOURCE --mountpoint "$MOUNT")
        disk=$(lsblk -no PKNAME "$src" 2>/dev/null | head -1)
        run_with_deadline 10 sync -f "$MOUNT" || { log "sync did not finish (drive not responding)"; graceful=0; }
        if run_with_deadline 15 umount "$MOUNT"; then
            log "unmounted $MOUNT"
        else
            graceful=0
            run_with_deadline 10 umount -l "$MOUNT" || fail "could not unmount $MOUNT"
            log "lazily unmounted $MOUNT (drive busy or not responding)"
        fi
    else
        log "$MOUNT was not mounted"
    fi
    if [ "$graceful" = 1 ] && [ -n "$disk" ]; then
        if run_with_deadline 20 udisksctl power-off -b "/dev/$disk" --no-user-interaction >/dev/null; then
            log "drive shut down cleanly (/dev/$disk)"
        else
            log "clean drive shutdown failed, cutting power anyway"
        fi
    fi
}

switched_off=0
port_power_off() {
    for hub in $HUBS; do
        port_off=1
        if run_with_deadline 20 uhubctl -l "$hub" -p "$PORT" -a off >/dev/null; then
            switched_off=$((switched_off + 1))
        else
            log "uhubctl could not switch off hub $hub port $PORT"
        fi
    done
}

all_on=0
port_power_on() {
    all_on=1
    for hub in $HUBS; do
        if ! run_with_deadline 20 uhubctl -l "$hub" -p "$PORT" -a on >/dev/null; then
            all_on=0
            log "uhubctl could not switch on hub $hub port $PORT"
        fi
    done
    # Stay armed until every hub half is back on: the EXIT trap retries the rest.
    if [ "$all_on" = 1 ]; then port_off=0; fi
}

# Wait for the drive to reappear with a real size, then mount it.
bring_drive_back() {
    local fstab_src dev="" start=$SECONDS
    fstab_src=$(findmnt -s -n -o SOURCE --mountpoint "$MOUNT")
    [ -n "$fstab_src" ] || fail "$MOUNT is not in /etc/fstab"
    while [ $((SECONDS - start)) -lt "$DEVICE_WAIT" ]; do
        dev=$(findfs "$fstab_src" 2>/dev/null) || dev=""
        if [ -n "$dev" ] && [ "$(blockdev --getsize64 "$dev" 2>/dev/null || echo 0)" -gt 0 ]; then
            break
        fi
        dev=""
        sleep 1
    done
    [ -n "$dev" ] || fail "drive did not come back within ${DEVICE_WAIT}s (replug it)"
    log "drive is back as $dev"
    # systemd may already have mounted it from fstab when the device appeared.
    for _ in $(seq 1 3); do
        mountpoint -q "$MOUNT" && break
        run_with_deadline 20 mount "$MOUNT" >/dev/null 2>&1 && break
        sleep 1
    done
    mountpoint -q "$MOUNT" || fail "drive is back but $MOUNT would not mount"
}

case "$MODE" in
    --cycle)
        pause_sync
        take_drive_offline
        port_power_off
        if [ "$switched_off" -gt 0 ]; then
            log "port $PORT off, waiting ${OFF_SECONDS}s"
            sleep "$OFF_SECONDS"
        else
            log "power was never cut (no hub port switched off)"
        fi
        port_power_on
        bring_drive_back
        [ "$switched_off" -gt 0 ] || fail "remounted, but power was never cut"
        log "RESULT ok: $MOUNT remounted"
        ;;
    --power-off)
        # Sleep mode: leave the drive switched off until --power-on.
        pause_sync
        take_drive_offline
        port_power_off
        [ "$switched_off" -gt 0 ] || fail "could not switch port $PORT off"
        port_off=0  # off on purpose: the EXIT trap must not switch it back on
        log "RESULT ok: drive powered off"
        ;;
    --power-on)
        port_off=1  # a failed power-on gets the EXIT trap's retry, as in --cycle
        port_power_on
        bring_drive_back
        log "RESULT ok: $MOUNT remounted"
        ;;
esac
exit 0
