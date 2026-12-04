#!/usr/bin/env python3
"""PropView 1.1 by Jonathan Bridges — dialog-driven macOS app that streams the Mac to DJI FPV goggles.

Based on Shramko Goggles Link (Andrii Shramko) and goggles-bridge (Ammaar Alam), AGPL-3.0-or-later.

No menu-bar icon (that proved unreliable on this setup). A normal app with a Dock icon:
open it, it checks for the goggles and walks you through a couple of dialogs to start/stop
streaming your Mac screen into the goggles. The real work lives in mac/goggles_link_mac.py.

Run from PropView.app (double-click), or: .venv-gui/bin/python mac/menubar_app.py
Needs a framework Python (.venv-gui) — see mac/setup.sh.
App log: ~/Library/Logs/Goggles/app.log. Stream log: ~/Library/Logs/Goggles/stream.log.
"""
import ctypes
import getpass
import os
import re
import select
import signal
import subprocess
import sys
from pathlib import Path

import objc
from AppKit import (NSAlert, NSAlertFirstButtonReturn, NSApplication,
                    NSApplicationActivationPolicyRegular, NSModalPanelRunLoopMode)
from Foundation import NSObject, NSRunLoop, NSTimer
from PyObjCTools import AppHelper

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'mac'))
sys.path.insert(0, str(ROOT / 'orchestrator'))
import _macenv  # noqa: E402
_macenv.setup()        # Homebrew adb for this app and the streamer it starts (Finder gives a bare PATH)
import device_profiles  # noqa: E402   (pure data, no USB)

APP_NAME, APP_VERSION, DEVELOPER = 'PropView', '1.1', 'Jonathan Bridges'
FOOTER = '\n\n%s %s \u00b7 by %s' % (APP_NAME, APP_VERSION, DEVELOPER)
PYTHON = str(ROOT / '.venv' / 'bin' / 'python')        # venv that runs the actual streamer
LAUNCHER = str(ROOT / 'mac' / 'goggles_link_mac.py')
LOG_DIR = Path.home() / 'Library' / 'Logs' / 'Goggles'
STREAM_LOG = LOG_DIR / 'stream.log'
DJI_VENDOR_ID = 0x2CA3
DISPLAY_HELPER = str(ROOT / 'macos-native' / 'sgl-display')
# Goggles Integra / Goggles 2: goggles-bridge (GPL-3.0, Ammaar Alam), downloaded by
# "Prepare Integra and Lid-closed (Mac).command"; stock firmware, DJI Virtual Flight mode, nothing changed on them
BRIDGE_DIR = ROOT / 'third_party' / 'goggles-bridge'
BRIDGE_PY = str(BRIDGE_DIR / '.venv' / 'bin' / 'python')
BRIDGE_SCRIPT = str(BRIDGE_DIR / 'scripts' / 'stream_desktop.py')


def bridge_ready():
    return os.path.exists(BRIDGE_PY) and os.path.exists(BRIDGE_SCRIPT)


def display_index(display_id):
    """Position of a display in macOS's active display list (main display first), as goggles-bridge counts."""
    try:
        cg = ctypes.cdll.LoadLibrary('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
        ids, n = (ctypes.c_uint32 * 32)(), ctypes.c_uint32(0)
        cg.CGGetActiveDisplayList(32, ids, ctypes.byref(n))
        lst = list(ids[:n.value])
        return lst.index(int(display_id)) if int(display_id) in lst else 0
    except Exception:  # noqa: BLE001
        return 0
PMSET = '/usr/bin/pmset'
SUDOERS_FILE = '/etc/sudoers.d/goggles-link'
MODAL_ABORT = -1001                                     # NSModalResponseAbort
_DELEGATE = None


def _log(*a):
    print('[goggles]', *a, flush=True)


def usb_goggles():
    """Names of the DJI USB devices macOS sees (read-only, from ioreg; nothing is sent to them)."""
    try:
        out = subprocess.run(['ioreg', '-p', 'IOUSB', '-l', '-w0'],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return []
    names, name = [], None
    for line in out.splitlines():
        m = re.search(r'\+-o (.+?)@', line)
        if m:
            name = m.group(1).strip()
            continue
        m = re.search(r'"idVendor" = (\d+)', line)
        if m and int(m.group(1)) == DJI_VENDOR_ID and name:
            names.append(name)
            name = None
    return names


def goggles_state():
    """('none', None) | ('g3', name) | ('other', model name) | ('unknown', name)."""
    names = usb_goggles()
    if not names:
        return 'none', None
    codes = [(device_profiles._name_code(n), n) for n in names]
    for code, n in codes:
        if code == 'zv902':
            return 'g3', n
    for code, n in codes:
        if code:
            return 'other', device_profiles.PROFILES[code].name
    return 'unknown', names[0]        # the launcher identifies it before sending anything else


def screen_access(request=False):
    """Screen Recording permission of this app (the streamer it starts inherits it). request=True asks
    macOS to add the app to the Screen Recording list (and prompts the first time). True if unknown."""
    try:
        cg = ctypes.cdll.LoadLibrary('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
        fn = cg.CGRequestScreenCaptureAccess if request else cg.CGPreflightScreenCaptureAccess
        fn.restype = ctypes.c_bool
        return bool(fn())
    except Exception:  # noqa: BLE001
        return True


SCREEN_SETTINGS = 'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture'


def lid_permission():
    """True when this user may switch lid-close sleep off and on without a password (one sudoers rule for
    exactly `pmset -a disablesleep 0|1`, added once by allow_lid_switch)."""
    r = subprocess.run(['sudo', '-n', '-l', PMSET, '-a', 'disablesleep', '1'], capture_output=True, timeout=10)
    return r.returncode == 0


def allow_lid_switch():
    """One macOS administrator prompt: add a sudoers rule that allows only `pmset -a disablesleep 0` and `1`."""
    rule = '%s ALL=(root) NOPASSWD: %s -a disablesleep 0, %s -a disablesleep 1' % (getpass.getuser(), PMSET, PMSET)
    sh = ('T=$(mktemp) && printf %%s\\\\n %s > "$T" && /usr/sbin/visudo -cf "$T" && '
          '/usr/bin/install -m 0440 -o root -g wheel "$T" %s; R=$?; rm -f "$T"; exit $R' % (_shq(rule), SUDOERS_FILE))
    r = subprocess.run(['osascript', '-e', 'do shell script %s with administrator privileges' % _asq(sh)],
                       capture_output=True, text=True, timeout=120)
    _log('lid permission setup:', r.returncode, (r.stderr or '').strip()[:200])
    return r.returncode == 0 and lid_permission()


def lid_sleep(disabled):
    """Lid-close sleep off (disabled=True) or back on. Returns True on success."""
    r = subprocess.run(['sudo', '-n', PMSET, '-a', 'disablesleep', '1' if disabled else '0'],
                       capture_output=True, timeout=10)
    _log('lid sleep', 'OFF' if disabled else 'ON', 'ok' if r.returncode == 0 else 'failed')
    return r.returncode == 0


def log_tail(n=12):
    try:
        lines = STREAM_LOG.read_text(errors='replace').splitlines()
    except OSError:
        return '(no log)'
    lines = [ln for ln in lines if ln.strip()]
    return '\n'.join(lines[-n:]) or '(empty log)'


class GogglesDelegate(NSObject):
    def applicationDidFinishLaunching_(self, _note):
        self.proc = None
        self.logf = None
        self.zoom = 1.0
        self._ever_started = False
        self.disp = None             # sgl-display process (virtual "DJI Goggles" display) in lid-closed mode
        self.extra_env = {}
        self.kind = 'g3'             # 'g3' = our receiver (Goggles 3); 'bridge' = goggles-bridge (Integra / Goggles 2)
        self.stop_file = None
        # a previous run that ended without its Stop may have left lid-close sleep off: put it back
        try:
            if lid_permission():
                lid_sleep(False)
        except Exception:  # noqa: BLE001
            pass
        # defer so launch finishes before the first dialog
        self.performSelector_withObject_afterDelay_('run:', None, 0.2)

    # any quit (Cmd-Q, Dock > Quit, our Quit button) cleans up and unfreezes the goggles
    def applicationWillTerminate_(self, _note):
        self._stop_hard()

    # clicking the Dock icon while already running re-runs the flow
    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _flag):
        if not (self.proc and self.proc.poll() is None):
            self.run_(None)
        return True

    def run_(self, _arg):
        self._flow()

    # called by a timer while the "Streaming" dialog is up: close it if the streamer has exited
    def watchProc_(self, _timer):
        if self.proc is not None and self.proc.poll() is not None:
            NSApplication.sharedApplication().abortModal()
            return
        # a ticking line: macOS screen capture only sends a picture when something on screen changes,
        # so this keeps frames coming while the streamer tests the encoders behind a still dialog
        a = getattr(self, '_live_alert', None)
        if a is not None:
            self._ticks += 1
            a.setInformativeText_('%s\n\nRunning: %d:%02d' % (self._live_text, self._ticks // 60, self._ticks % 60))

    # ---- helpers --------------------------------------------------------
    @objc.python_method
    def _alert(self, title, info, buttons, watch=False):
        """0-based index of the clicked button; 'died' when watch=True and the streamer exited."""
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        a = NSAlert.alloc().init()
        a.setMessageText_(title)
        a.setInformativeText_(info)
        for b in buttons:
            a.addButtonWithTitle_(b)
        timer = None
        self._live_alert, self._live_text, self._ticks = (a, info, 0) if watch else (None, None, 0)
        if watch:
            timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0, self, 'watchProc:', None, True)
            NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSModalPanelRunLoopMode)
        try:
            r = a.runModal()
        finally:
            if timer is not None:
                timer.invalidate()
            self._live_alert = None
        if r == MODAL_ABORT:
            return 'died'
        return r - NSAlertFirstButtonReturn

    @objc.python_method
    def _quit(self):
        NSApplication.sharedApplication().terminate_(None)

    @objc.python_method
    def _setup_ok(self):
        if os.path.exists(PYTHON):
            return True
        i = self._alert('Setup needed',
                        'The streaming part is not installed yet. Open Terminal and run:\n\n'
                        '    bash "%s/mac/setup.sh"\n\nthen open PropView again.' % ROOT,
                        ['Run setup in Terminal', 'Quit'])
        if i == 0:
            cmd = 'bash %s' % _shq(str(ROOT / 'mac' / 'setup.sh'))
            subprocess.run(['osascript', '-e', 'tell application "Terminal" to activate',
                            '-e', 'tell application "Terminal" to do script %s' % _asq(cmd)])
        return False

    @objc.python_method
    def _start(self, source):
        if self.proc and self.proc.poll() is None:
            return
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if self.kind == 'bridge':
            self.stop_file = LOG_DIR / ('bridge-stop-%d' % os.getpid())
            try:
                self.stop_file.unlink()
            except OSError:
                pass
            vid = self.extra_env.get('SGL_DISPLAY_ID')
            cmd = [BRIDGE_PY, BRIDGE_SCRIPT, '--fps', '100', '--display', str(display_index(vid) if vid else 0),
                   '--stop-file', str(self.stop_file), '--log', str(LOG_DIR / 'bridge.jsonl')]
            cwd = str(BRIDGE_DIR)
            try:
                (LOG_DIR / 'bridge.jsonl').unlink()       # goggles-bridge wants a new log file
            except OSError:
                pass
        else:
            cmd = [PYTHON, LAUNCHER, '--source', source, '--no-restore']
            if self.zoom > 1.0 and not self.disp:
                cmd += ['--zoom', str(self.zoom)]
            cwd = str(ROOT)
            self._ever_started = True
        _log('starting', self.kind, source, 'zoom', self.zoom)
        self.logf = open(STREAM_LOG, 'w')
        self.proc = subprocess.Popen(cmd, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
                                     stdout=self.logf, stderr=subprocess.STDOUT,
                                     env=dict(os.environ, PYTHONUNBUFFERED='1', **self.extra_env))

    @objc.python_method
    def _kill_sender(self):
        p = self.proc
        if p and p.poll() is None and self.kind == 'bridge' and self.stop_file is not None:
            try:                                  # goggles-bridge's own clean stop
                self.stop_file.touch()
                p.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        if p and p.poll() is None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
                p.wait(timeout=6)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
            except ProcessLookupError:
                pass
        self.proc = None
        if self.logf:
            self.logf.close()
            self.logf = None

    @objc.python_method
    def _stop_soft(self):
        # for zoom / restart: stop the video but leave the goggles deployed, so the next
        # start reconnects in a second or two instead of redoing the whole setup
        self._kill_sender()
        _log('sender stopped (soft)')

    @objc.python_method
    def _stop_hard(self):
        # for Stop / quit: also repaint the goggles' normal view
        self._kill_sender()
        if self._ever_started:
            self._restore_goggles()
        self._lid_mode_off()
        _log('stopped (hard)')

    @objc.python_method
    def _lid_mode_on(self):
        """Virtual "DJI Goggles" display + lid-close sleep off. True when both are in place."""
        if not os.access(DISPLAY_HELPER, os.X_OK):
            self._alert('Lid-closed mode is not built yet',
                        'Run \u201cBuild Fast Capture (Mac).command\u201d in the project folder, then try again.',
                        ['Back'])
            return False
        if not lid_permission():
            i = self._alert('Allow lid-closed flying',
                            'To keep the Mac awake with the lid closed, PropView switches macOS\u2019s lid-sleep '
                            'off while you fly and back on when you click Stop.\n\nThat needs your permission '
                            'once: macOS will ask for your password to allow only this one setting '
                            '(pmset disablesleep 0/1) without a password from then on.',
                            ['Allow', 'Back'])
            if i != 0 or not allow_lid_switch():
                return False
        self.disp = subprocess.Popen([DISPLAY_HELPER, '--hz', '100'], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        ready, _, _ = select.select([self.disp.stdout], [], [], 8.0)
        line = self.disp.stdout.readline().strip() if ready else ''
        if not line.startswith('displayID '):
            _log('virtual display failed:', line or 'no answer')
            self._lid_mode_off()
            self._alert('The virtual display did not start', 'Use \u201cMy screen\u201d for now.', ['Back'])
            return False
        self.extra_env = {'SGL_DISPLAY_ID': line.split()[1]}
        _log('virtual display', line)
        lid_sleep(True)
        return True

    @objc.python_method
    def _lid_mode_off(self):
        self.extra_env = {}
        d, self.disp = self.disp, None
        if d is not None:
            lid_sleep(False)
            try:
                d.terminate()
                d.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    d.kill()
                except Exception:  # noqa: BLE001
                    pass

    @objc.python_method
    def _restore_goggles(self):
        # belt-and-braces: make sure the goggles drop the frozen frame and repaint normal UI
        import shutil
        adb = shutil.which('adb')
        if not adb:
            return
        try:
            subprocess.run([adb, 'shell', 'touch /data/local/tmp/fb_stop'],
                           timeout=8, capture_output=True)
        except Exception:  # noqa: BLE001
            pass

    @objc.python_method
    def _stream_died(self):
        """The streamer exited on its own. Returns True to try again."""
        code = self.proc.returncode if self.proc else None
        self._kill_sender()
        _log('streamer exited with', code)
        i = self._alert('The stream stopped',
                        'Last lines of the log:\n\n%s' % log_tail(),
                        ['Try again', 'Open full log', 'Back'])
        if i == 1:
            subprocess.run(['open', '-e', str(STREAM_LOG)])
        return i == 0

    # ---- the flow -------------------------------------------------------
    @objc.python_method
    def _flow(self):
        if not self._setup_ok():
            self._quit()
            return
        while True:
            state, name = goggles_state()
            if state == 'none':
                i = self._alert('No goggles detected',
                                'Plug the DJI Goggles 3 into your Mac with a USB-C data cable, then '
                                'power them on, and click “Check again”.' + FOOTER,
                                ['Check again', 'Quit'])
                if i == 0:
                    continue
                self._quit()
                return
            self.kind = 'g3'
            if state == 'unknown' and bridge_ready():
                i = self._alert('Which goggles are connected?',
                                'macOS sees a DJI device (%s) but not which model.' % name,
                                ['DJI Goggles 3', 'Goggles Integra / Goggles 2', 'Back'])
                if i == 2:
                    continue
                if i == 1:
                    state, name = 'bridge', 'DJI Goggles Integra / Goggles 2'
            if state == 'other' and bridge_ready() and 'N3' not in (name or ''):
                state = 'bridge'
            if state == 'bridge':
                self.kind = 'bridge'
                i = self._alert('%s connected' % name,
                                'On the goggles open More \u2192 DJI Virtual Flight (the stream waits for it).\n\n'
                                'Uses goggles-bridge by Ammaar Alam: stock firmware, nothing is changed on the '
                                'goggles.',
                                ['My screen', 'Goggles as display (lid closed)', 'Quit'])
                if i == 2:
                    self._quit()
                    return
                if not self._screen_ok():
                    continue
                if i == 1 and not self._lid_mode_on():
                    continue
                self._stream_dialog('desktop')
                continue
            if state == 'other':
                i = self._alert('%s detected' % name,
                                'This version works with DJI Goggles 3 only. Support for %s is planned '
                                'for the next version.\n\nNothing has been sent to the goggles.' % name,
                                ['Check again', 'Quit'])
                if i == 0:
                    continue
                self._quit()
                return

            i = self._alert('Goggles connected',
                            'Ready to stream to %s. What would you like to send?\n\n'
                            '\u201cGoggles as display\u201d adds a 1920\u00d71080 100 Hz monitor for the goggles '
                            'and keeps the Mac awake with the lid closed.' % (name or 'the goggles') + FOOTER,
                            ['My screen', 'Goggles as display (lid closed)', 'Test pattern', 'Quit'])
            if i == 3:
                self._quit()
                return
            source = 'test' if i == 2 else 'desktop'
            if source == 'desktop' and not self._screen_ok():
                continue
            if i == 1 and not self._lid_mode_on():
                continue

            self._stream_dialog(source)
            # loop back to the connected menu so they can restart or quit

    @objc.python_method
    def _stream_dialog(self, source):
        """Start the stream and keep the Stop / Zoom / Restart dialog up until Stop."""
        if True:
            self._start(source)
            what = ('the \u201cDJI Goggles\u201d display' if self.disp else
                    'your screen' if source == 'desktop' else 'the test pattern')
            # this dialog stays up while streaming; the stream runs in its own process
            while True:
                bridge = self.kind == 'bridge'
                j = self._alert('Streaming to goggles',
                                'Sending %s to your %s.\n\n%s'
                                '%s\n'
                                '%s'
                                'Click Stop when you are done.'
                                % (what, 'Goggles Integra / Goggles 2' if bridge else 'DJI Goggles 3',
                                   '' if bridge else 'Zoom: %s\n\n' % self._zoom_label(),
                                   'Open More \u2192 DJI Virtual Flight on the goggles if the picture does not '
                                   'appear.' if bridge else
                                   'The first start takes about 10 seconds to set the goggles up.',
                                   'Close the lid now (keep a mouse or keyboard to click Stop); everything '
                                   'moves onto the goggles. Or drag the sim onto the \u201cDJI Goggles\u201d '
                                   'display.\n' if self.disp else ''),
                                ['Stop', 'Restart'] if bridge else ['Stop', 'Zoom', 'Restart'], watch=True)
                if bridge and j == 1:
                    j = 2                       # Integra: no zoom; button 1 is Restart
                if j == 'died':
                    if self._stream_died():
                        self._start(source)
                        continue
                    break
                if j == 1:                      # cycle zoom and restart the stream (fast)
                    self.zoom = {1.0: 1.5, 1.5: 2.0, 2.0: 1.0}[self.zoom]
                    self._stop_soft()
                    self._start(source)
                    continue
                if j == 2:                      # restart (e.g. after a glitch) — fast
                    self._stop_soft()
                    self._start(source)
                    continue
                break                           # Stop
            self._stop_hard()
            # loop back to the connected menu so they can restart or quit

    @objc.python_method
    def _screen_ok(self):
        """True when the app may record the screen; otherwise walks the person to the setting."""
        if screen_access():
            return True
        screen_access(request=True)        # puts PropView in the list (and may show macOS's own prompt)
        _log('screen recording not allowed yet')
        i = self._alert('Allow screen recording',
                        'To send your screen, macOS needs your permission.\n\n'
                        'In System Settings \u2192 Privacy & Security \u2192 Screen & System Audio Recording, '
                        'turn on \u201cPropView\u201d (if it is not listed, click + and add PropView.app; '
                        'it may also be listed as \u201cPython\u201d).\n\n'
                        'Then quit PropView and open it again.',
                        ['Open Settings', 'Back'])
        if i == 0:
            subprocess.run(['open', SCREEN_SETTINGS])
            self._alert('After allowing it',
                        'When the switch is on, click Quit and open PropView again (macOS only applies '
                        'the permission after a restart of the app).', ['Quit PropView'])
            self._quit()
        return False

    @objc.python_method
    def _zoom_label(self):
        return {1.0: 'whole screen', 1.5: '1.5x', 2.0: '2x'}[self.zoom]


def _shq(s):
    """Shell single-quote."""
    return "'" + s.replace("'", "'\\''") + "'"


def _asq(s):
    """AppleScript string literal."""
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def main():
    global _DELEGATE
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)   # normal app, Dock icon
    _DELEGATE = GogglesDelegate.alloc().init()
    app.setDelegate_(_DELEGATE)
    _log('starting run loop')
    AppHelper.runEventLoop()


if __name__ == '__main__':
    main()
