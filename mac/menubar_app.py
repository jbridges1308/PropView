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
import json
import os
import re
import select
import time
import signal
import subprocess
import sys
from pathlib import Path

import objc
from AppKit import (NSAlert, NSAlertFirstButtonReturn, NSApplication,
                    NSApplicationActivationPolicyRegular, NSModalPanelRunLoopMode)
from Foundation import NSObject, NSRunLoop, NSTimer  # noqa: F401  (NSTimer: also the window's 1 s update)
from PyObjCTools import AppHelper

ROOT = Path(__file__).resolve().parent.parent
try:        # the PropView window (mac/ui/index.html); without WebKit the app falls back to its dialogs
    from AppKit import NSAppearance, NSBackingStoreBuffered, NSColor, NSMakeRect, NSWindow
    from Foundation import NSURL
    from WebKit import WKWebView, WKWebViewConfiguration
    HAVE_WEBKIT = True
except Exception:  # noqa: BLE001
    HAVE_WEBKIT = False
UI_HTML = ROOT / 'mac' / 'ui' / 'index.html'
GITHUB_URL = 'https://github.com/jbridges1308/PropView'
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


def read_stats(kind):
    """Latest numbers from the stream log: fps shown, Mbit/s and the delay parts (ms); None when unknown."""
    out = dict(fps=None, mbit=None, mac=None, usb=None, goggles=None)
    try:
        with open(STREAM_LOG, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8000))
            text = f.read().decode('utf-8', 'replace')
    except OSError:
        return out

    def num(pattern, line):
        m = re.search(pattern, line)
        return float(m.group(1)) if m else None
    if kind == 'bridge':
        lines = [ln for ln in text.splitlines() if ln.startswith('Sent ')]
        if lines:
            out['fps'] = num(r'Sent ([\d.]+) fps', lines[-1])
        return out
    lines = [ln for ln in text.splitlines() if ln.startswith('send ')]
    if lines:
        ln = lines[-1]
        out.update(fps=num(r'\| shown ([\d.]+) fps', ln), mbit=num(r'\|\s+([\d.]+) Mbit/s', ln),
                   mac=num(r'mac capture->sent p50 ([\d.]+)', ln), usb=num(r'lat p50 ([\d.]+)', ln),
                   goggles=num(r'send->push p95 ([\d.]+) ms', ln))
    return out


if HAVE_WEBKIT:
    class PVHandler(NSObject, protocols=[objc.protocolNamed('WKScriptMessageHandler')]):
        """Commands from the window's page (window.webkit.messageHandlers.pv.postMessage)."""

        def userContentController_didReceiveScriptMessage_(self, _ucc, message):
            try:
                body = message.body()
                data = {str(k): body[k] for k in body.keys()} if body is not None else {}
                _DELEGATE.ui_command(data)
            except Exception as e:  # noqa: BLE001
                _log('ui command failed:', repr(e))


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
        self.web = None
        self.window = None
        self.ui_error = None
        self.kind_override = None
        self.source = 'desktop'
        self.fps = 100
        self.started_at = None
        self.live_title = ''
        self.live_sub = ''
        self._scan, self._scan_at = None, 0.0
        # defer so launch finishes first; the window when WebKit is there, else the dialogs
        use_window = HAVE_WEBKIT and UI_HTML.exists()
        _log('ui:', 'window' if use_window else 'dialogs')
        self.performSelector_withObject_afterDelay_('openWindow:' if use_window else 'run:', None, 0.2)

    def applicationShouldTerminateAfterLastWindowClosed_(self, _app):
        return self.window is not None

    def openWindow_(self, _arg):
        if not self._setup_ok():
            self._quit()
            return
        try:
            style = 1 | 2 | 4                                   # titled, closable, miniaturizable
            w = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(0, 0, 760, 640), style, NSBackingStoreBuffered, False)
            w.setTitle_(APP_NAME)
            w.setReleasedWhenClosed_(False)
            w.setAppearance_(NSAppearance.appearanceNamed_('NSAppearanceNameDarkAqua'))
            w.setBackgroundColor_(NSColor.colorWithSRGBRed_green_blue_alpha_(0.086, 0.098, 0.118, 1.0))
            cfg = WKWebViewConfiguration.alloc().init()
            self.handler = PVHandler.alloc().init()
            cfg.userContentController().addScriptMessageHandler_name_(self.handler, 'pv')
            web = WKWebView.alloc().initWithFrame_configuration_(w.contentView().bounds(), cfg)
            web.setAutoresizingMask_(18)                        # follows the window's width and height
            try:
                web.setValue_forKey_(False, 'drawsBackground')  # no white flash before the page paints
            except Exception:  # noqa: BLE001
                pass
            w.setContentView_(web)
            url = NSURL.fileURLWithPath_(str(UI_HTML))
            web.loadFileURL_allowingReadAccessToURL_(url, url.URLByDeletingLastPathComponent())
            w.center()
            w.makeKeyAndOrderFront_(None)
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            self.window, self.web = w, web
            self.ui_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1.0, self, 'uiTick:', None, True)
        except Exception as e:  # noqa: BLE001
            _log('window failed, using dialogs:', repr(e))
            self.window = self.web = None
            self._flow()

    def uiTick_(self, _timer):
        try:
            self._push_state()
        except Exception as e:  # noqa: BLE001
            _log('ui tick failed:', repr(e))

    @objc.python_method
    def ui_command(self, d):
        cmd = d.get('cmd')
        _log('ui', cmd)
        if cmd == 'start':
            self._ui_start(str(d.get('mode') or 'display'), int(d.get('fps') or 100), float(d.get('zoom') or 1))
        elif cmd == 'stop':
            self._stop_hard()
            self.started_at = None
        elif cmd == 'restart' and self.proc is not None:
            self._stop_soft()
            self._start(self.source)
        elif cmd == 'kind':
            self.kind_override = 'bridge' if d.get('kind') == 'bridge' else 'g3'
        elif cmd == 'logs':
            subprocess.run(['open', str(LOG_DIR)])
        elif cmd == 'credits':
            subprocess.run(['open', GITHUB_URL])
        self._push_state()

    @objc.python_method
    def _goggles_view(self):
        """(kind, dict for the page) from the last USB scan."""
        state, name = self._scan or ('none', None)
        if state == 'none':
            self.kind_override = None
            return 'g3', dict(state='none', title='Looking for goggles\u2026', ready=False,
                              detail='Plug them in with a USB data cable, then switch them on.')
        if state == 'g3':
            return 'g3', dict(state=state, title='DJI Goggles 3', ready=True,
                              detail='USB \u00b7 %s \u00b7 head tracking available' % name)
        if state == 'other':
            if bridge_ready() and 'N3' not in (name or ''):
                return 'bridge', dict(state=state, title=name, ready=True,
                                      detail='Stock firmware \u00b7 streams in DJI Virtual Flight mode')
            return 'g3', dict(state=state, title=name or 'DJI goggles', ready=False,
                              detail='Not supported by this version; nothing is sent to them.')
        kind = self.kind_override or 'g3'
        return kind, dict(state=state, ready=True, choose=bridge_ready(),
                          title='DJI Goggles Integra / Goggles 2' if kind == 'bridge' else 'DJI goggles',
                          detail='USB device \u201c%s\u201d' % name)

    @objc.python_method
    def _ui_state(self):
        now = time.monotonic()
        if self.proc is not None and self.proc.poll() is not None:       # the stream ended by itself
            code = self.proc.returncode
            self.ui_error = 'The stream stopped (exit %s). End of the log:\n%s' % (code, log_tail(8))
            _log('streamer exited with', code)
            self._stop_hard()
            self.started_at = None
        streaming = self.proc is not None
        if not streaming and (self._scan is None or now - self._scan_at > 2.0):
            self._scan, self._scan_at = goggles_state(), now
        kind, goggles = self._goggles_view()
        if streaming:
            goggles = dict(goggles, title=self.live_title or goggles.get('title'))
        stats = read_stats(self.kind) if streaming else {}
        secs = int(now - self.started_at) if self.started_at else 0
        return dict(app=APP_NAME, version=APP_VERSION, developer=DEVELOPER, kind=self.kind if streaming else kind,
                    goggles=goggles, streaming=streaming, starting=streaming and stats.get('fps') is None,
                    lid=self.disp is not None, subtitle=self.live_sub, stats=stats, error=self.ui_error,
                    elapsed='%d:%02d' % (secs // 60, secs % 60), busy=False)

    @objc.python_method
    def _push_state(self):
        if self.web is None:
            return
        self.web.evaluateJavaScript_completionHandler_(
            'window.pv && window.pv.update(%s)' % json.dumps(self._ui_state()), None)

    @objc.python_method
    def _ui_start(self, mode, fps, zoom):
        if self.proc is not None:
            return
        self.ui_error = None
        self._scan, self._scan_at = goggles_state(), time.monotonic()
        kind, goggles = self._goggles_view()
        if not goggles.get('ready'):
            return
        self.kind = kind
        source = 'test' if (mode == 'test' and kind == 'g3') else 'desktop'
        if source == 'desktop' and not self._screen_ok():
            return
        if mode == 'display' and not self._lid_mode_on():
            return
        self.zoom = zoom if mode == 'screen' else 1.0
        self.fps = fps if fps in (50, 100) else 100
        self.source = source
        self.live_title = goggles.get('title') or 'the goggles'
        self.live_sub = {'display': 'Goggles as display \u00b7 lid closed is fine \u00b7 Mac kept awake',
                         'screen': 'My screen' + (' \u00b7 zoom %g\u00d7' % self.zoom if self.zoom > 1 else ''),
                         'test': 'Test pattern'}.get(mode, '')
        self._start(source)
        self.started_at = time.monotonic()

    # any quit (Cmd-Q, Dock > Quit, our Quit button) cleans up and unfreezes the goggles
    def applicationWillTerminate_(self, _note):
        self._stop_hard()

    # clicking the Dock icon while already running re-runs the flow
    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _flag):
        if self.window is not None:
            self.window.makeKeyAndOrderFront_(None)
        elif not (self.proc and self.proc.poll() is None):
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
            if getattr(self, 'fps', 100) in (50, 100):
                cmd += ['--fps', str(self.fps)]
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
