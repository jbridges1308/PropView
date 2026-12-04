"""Homebrew paths for the Mac port.

A process started from Finder (double-clicking Goggles.app) gets only PATH=/usr/bin:/bin:/usr/sbin:/sbin,
so Homebrew's adb is not found. And on Apple Silicon Homebrew keeps libusb in /opt/homebrew/lib, which
is not on the default library search path, so PyUSB says "No backend available".
setup() fixes both for this process and everything it starts. Call it before importing usb or
deploy_goggles3 (deploy_goggles3 copies os.environ into ADB_ENV at import time).

Part of Shramko Goggles Link (AGPL-3.0-or-later).
"""
import os

BREW_PREFIXES = ('/opt/homebrew', '/usr/local')      # Apple Silicon, Intel


def _merge(var, front, tail=()):
    have = [p for p in os.environ.get(var, '').split(os.pathsep) if p]
    out = []
    for p in list(front) + have + list(tail):
        if p and p not in out:
            out.append(p)
    os.environ[var] = os.pathsep.join(out)


def setup():
    bins = [p + '/bin' for p in BREW_PREFIXES if os.path.isdir(p + '/bin')]
    libs = [p + '/lib' for p in BREW_PREFIXES if os.path.isdir(p + '/lib')]
    _merge('PATH', bins, ('/usr/bin', '/bin', '/usr/sbin', '/sbin'))
    # ctypes.util.find_library (used by PyUSB) reads this at call time; the tail keeps macOS's defaults
    _merge('DYLD_FALLBACK_LIBRARY_PATH', libs,
           (os.path.expanduser('~/lib'), '/usr/local/lib', '/lib', '/usr/lib'))


def libusb_ok():
    """(True, path) when PyUSB can load libusb-1.0, else (False, reason)."""
    setup()
    try:
        import usb.backend.libusb1 as L
        be = L.get_backend()
        if be is None:
            return False, 'libusb-1.0 not found (brew install libusb)'
        return True, getattr(be.lib, '_name', 'libusb-1.0')
    except Exception as e:  # noqa: BLE001
        return False, '%s: %s' % (e.__class__.__name__, e)
