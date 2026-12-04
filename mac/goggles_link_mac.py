#!/usr/bin/env python3
"""macOS launcher for Shramko Goggles Link (DJI Goggles 3).

Does on a Mac what shramko_goggles_link.py does on Windows, minus all the Windows driver work
(winpnp.py). macOS needs no USB driver: libusb-1.0 talks to the goggles directly, and
goggles_usb.Goggles.open() already has a libusb-1.0 path for macOS/Linux.

Steps:
  1. wait for the goggles on USB (VID 2CA3 PID 0020)
  2. if they are not in service (ADB) mode yet: DUML handshake + enable  (temporary root, gone on reboot)
  3. wait for adb to see them
  4. deploy the receiver onto the goggles (deploy_goggles3.deploy, same as Windows)
  5. stream the screen (eyepiece_pc: AVFoundation capture + VideoToolbox or x264)

    python3 mac/goggles_link_mac.py                # full run
    python3 mac/goggles_link_mac.py --detect       # read-only: is it the goggles, which firmware
    python3 mac/goggles_link_mac.py --source test  # stream a test pattern instead of the screen

Part of Shramko Goggles Link (AGPL-3.0-or-later). Mac port by Dean.
"""
import argparse
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT / 'orchestrator', ROOT / 'eyepiece-pc', ROOT / 'mac'):
    sys.path.insert(0, str(p))

import _macenv  # noqa: E402
_macenv.setup()        # Homebrew adb + libusb, also when started from Goggles.app (before the imports below)

import goggles_usb  # noqa: E402
import deploy_goggles3 as deploy  # noqa: E402


def say(msg):
    print(msg, flush=True)


def wait_for_goggles(timeout_s=120):
    """Open the goggles over libusb-1.0, waiting until they appear."""
    t0, told = time.monotonic(), False
    while time.monotonic() - t0 < timeout_s:
        try:
            return goggles_usb.Goggles.open()
        except goggles_usb.NotConnected:
            if not told:
                say('Waiting for the goggles on USB... (switch them on AFTER plugging the cable in)')
                told = True
            time.sleep(1)
        except goggles_usb.UsbBusy:
            say('Another app holds the goggles (DJI Assistant 2?). Quit it and try again.')
            time.sleep(2)
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == 'NoBackendError':        # usb.core.NoBackendError
                raise SystemExit('libusb is missing. Run: bash mac/setup.sh  (it installs libusb with Homebrew)')
            raise
    raise SystemExit('Goggles not found on USB. Check the cable (data, not charge-only) and power them on.')


def reach_service_mode(adb):
    g = wait_for_goggles()
    say('Goggles found (%s).' % (g.driver or 'libusb-1.0'))
    if g.adb_mode or adb.online():
        say('Already in service mode.')
        return
    info = g.detect()
    say('Model: %s, firmware: %s' % (info.get('model'), info.get('firmware')))
    if info.get('refused'):
        # Integra / Goggles 2 / N3: only the identity request was sent, nothing else
        raise SystemExit('These are %s, not DJI Goggles 3. This Mac version works with Goggles 3 only; '
                         'Integra support is planned for the next version. Nothing was changed on them.'
                         % info.get('model'))
    say('Enabling temporary service mode (undone by rebooting the goggles)...')
    if not g.enable(log=say):
        raise SystemExit('The goggles did not switch to service mode.')
    say('Waiting for adb...')
    for _ in range(60):
        time.sleep(1)
        if adb.online():
            say('adb sees the goggles.')
            return
    raise SystemExit('adb never saw the goggles. Try: adb devices')


def main():
    p = argparse.ArgumentParser(description='Mirror the Mac screen into DJI Goggles 3.')
    p.add_argument('--detect', action='store_true', help='only identify the goggles, change nothing')
    p.add_argument('--adb')
    p.add_argument('--no-stream', action='store_true')
    p.add_argument('--no-restore', action='store_true',
                   help="don't repaint the goggles' normal view when the stream ends")
    p.add_argument('--source', choices=('desktop', 'test'), default='desktop')
    args, rest = p.parse_known_args()

    if args.detect:
        g = wait_for_goggles()
        say('Interfaces: %s' % '; '.join(g.iface_summary))
        say('Detect: %s' % g.detect())
        return

    if args.source == 'desktop' and not args.no_stream:
        ensure_helper()      # before the goggles are set up (their watchdog wants steady progress after that)
    # the native capture helper writes its timing (screen -> helper, encode) here every 3 s
    logs = Path.home() / 'Library' / 'Logs' / 'Goggles'
    logs.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('SGL_STATS_FILE', str(logs / 'helper.log'))
    try:
        open(os.environ['SGL_STATS_FILE'], 'w').close()     # one file per run (the helper appends)
    except OSError:
        pass
    adb = deploy.Adb(deploy.find_adb(args.adb))
    # The goggles' watchdog acts when the keep-alive stops (defect D, gate 5); a receiver left by an earlier
    # run (already_deployed) has its watchdog too, so this run keeps it alive and stops it on SIGHUP as well.
    import deadman
    adopted = already_deployed(adb)
    deadman.install(adb, active=lambda: adopted or deadman.session_active(deploy.SESSION), log=say)
    if adopted:
        say('Goggles already set up \u2014 starting video...')
        adb.forward(deploy.EP_PORT)          # ensure the port forward is in place (idempotent)
    else:
        reach_service_mode(adb)
        deploy.deploy(adb, log=deadman.marking(say))
    if args.no_stream:
        say('Deployed. Stream with: python3 eyepiece-pc/eyepiece_pc.py --headtrack')
        return
    say('Streaming to the goggles (Ctrl+C to stop)...')
    import eyepiece_pc

    # SIGTERM (the app's Stop) should unwind cleanly like Ctrl+C does
    def _on_sigterm(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _on_sigterm)
    stream_args = ['--source', args.source, '--headtrack', *rest]
    try:
        try:
            deadman.run_stream(eyepiece_pc, stream_args)
        except eyepiece_pc.GogglesLost:
            if not adopted:
                raise
            # the earlier setup looked intact but the receiver hung up (e.g. after Stop restored the goggles'
            # own view): set the goggles up again (files are already there, ~10 s) and try once more
            say('The goggles closed the connection; setting them up again...')
            deploy.deploy(adb, log=deadman.marking(say))
            deadman.run_stream(eyepiece_pc, stream_args)
    except KeyboardInterrupt:
        pass
    finally:
        if not args.no_restore:
            restore_goggles(adb)


def ensure_helper(log=say):
    """Rebuild the native capture helper when its source is newer than the built program (or it is missing
    and the Swift compiler is there), so a changed helper never runs stale. Any failure keeps ffmpeg capture."""
    import subprocess
    nat = ROOT / 'macos-native'
    helper = nat / 'sgl-capture'
    sources = [nat / n for n in ('sgl-capture.swift', 'sgl-display.swift', 'sgl-display.h')]
    try:
        newest = max((p.stat().st_mtime for p in sources if p.exists()), default=0)
        built = min((p.stat().st_mtime for p in (helper, nat / 'sgl-display') if p.exists()), default=0)
        if not newest or (helper.exists() and (nat / 'sgl-display').exists() and built >= newest):
            return
        if subprocess.run(['xcrun', '-f', 'swiftc'], capture_output=True, timeout=20).returncode != 0:
            return
        log('Building the low-latency capture helper (about a minute, once)...')
        r = subprocess.run(['bash', str(ROOT / 'macos-native' / 'build.sh')], capture_output=True, text=True,
                           timeout=300)
        log('Low-latency capture helper built.' if r.returncode == 0 else
            'The capture helper did not build; using ffmpeg capture. %s' % (r.stdout + r.stderr)[-400:])
    except Exception as e:  # noqa: BLE001
        log('Could not check the capture helper (%s); continuing.' % e)


def already_deployed(adb):
    """True if the receiver bridge is already running on the goggles, so the slow 6-step
    deploy can be skipped and we can jump straight to streaming."""
    try:
        if not adb.online():
            return False
        tcp = adb.shell('cat /proc/net/tcp 2>/dev/null') or ''
        if '0100007F:A5B4' not in tcp:       # bridge listening on 127.0.0.1:42420 (0xA5B4)
            return False
        # the receiver lives inside dji_glasses (our loader preloaded); Stop restores the stock dji_glasses
        # and leaves the bridge running, so the bridge alone does not mean the setup is intact
        env = adb.shell('test -e /data/local/tmp/fb_stop && echo stopped; '
                        'for P in $(pidof dji_glasses); do case "$(cat /proc/$P/environ 2>/dev/null)" in '
                        '*LD_PRELOAD=*natartos_loader.so*) echo loader=$P;; esac; done') or ''
        return 'loader=' in env and 'stopped' not in env
    except Exception:  # noqa: BLE001
        return False


def restore_goggles(adb, log=say):
    """Tell the goggles' overlay to drop our frames and repaint their normal UI.

    The overlay watches for /data/local/tmp/fb_stop; touching it makes it clean up and
    restart dji_glasses, so the goggles return to normal without a reboot. Without this the
    goggles just hold the last streamed frame, frozen.
    """
    try:
        adb.shell('touch /data/local/tmp/fb_stop')
        log('goggles returned to their normal view')
    except Exception as e:  # noqa: BLE001
        log('could not restore the goggles (%s); power them off and on to clear the frozen frame' % e)


if __name__ == '__main__':
    main()
