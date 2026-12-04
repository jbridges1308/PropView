"""The native macOS capture helper (macos-native/sgl-capture) wired into eyepiece_pc as capture 'sck'.

No helper is started: the command is checked as data, its SGLF records are fed to the encoder reader, and
pipeline selection runs with a fake probe."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eyepiece_pc as e  # noqa: E402
from annexb import is_idr  # noqa: E402
from test_au_framing import Stdout, Tap, run_reader  # noqa: E402

AUD = b'\x00\x00\x00\x01\x09\xf0'
SPS = b'\x00\x00\x00\x01\x67\x64\x00\x28\xac\xd9\x40\x78'
PPS = b'\x00\x00\x00\x01\x68\xeb\xe3\xcb'


def record(key, size=500, t_us=1234):
    au = AUD + ((SPS + PPS + b'\x00\x00\x00\x01\x65') if key else b'\x00\x00\x00\x01\x41') + b'\x88' * size
    return struct.pack('<4sIBQ', b'SGLF', len(au), 1 if key else 0, t_us) + au, au


def test_helper_command(monkeypatch, tmp_path):
    monkeypatch.setattr(e, 'SCK_ARGS_FILE', str(tmp_path / 'none.txt'))
    cmd = e.encoder_command('ffmpeg', 'desktop', 100, 30.0, 0, 1, capture=e.SCK)
    assert cmd == [e.SGL_HELPER, '--fps', '100', '--bitrate', '30000000', '--display', '0', '--keyint', '100']
    probe = e.encoder_command('ffmpeg', 'desktop', 100, 20, 1, 1, frames=6, capture=e.SCK, out='null')
    assert probe[-3:] == ['--frames', '6', '--probe'] and probe[probe.index('--display') + 1] == '1'
    # the test pattern never goes to the helper
    assert e.encoder_command('ffmpeg', 'test', 100, 20, 0, 1, capture=e.SCK)[0] == 'ffmpeg'


def test_reader_splits_helper_records_into_access_units():
    recs = [record(k % 5 == 0, size=300 + k) for k in range(7)]
    data = b''.join(r for r, _ in recs)
    chunks = [data[i:i + 333] for i in range(0, len(data), 333)]      # records split over reads
    tap = Tap()
    stats = run_reader(Stdout(chunks), tap)
    assert [it['au'] for it in tap.items] == [au for _, au in recs]
    assert len(stats['mac_age_ms']) == 7                     # one capture age per picture
    assert [it['key'] for it in tap.items] == [is_idr(au) for _, au in recs] == [k % 5 == 0 for k in range(7)]
    assert tap.closed


def test_pipelines_pair_the_helper_only_with_videotoolbox(monkeypatch):
    tried = []

    def probe(ffmpeg, source, capture, encoder, fps, display, gpu_path=False):
        tried.append((capture, encoder))
        return True, ''
    monkeypatch.setattr(e, 'probe', probe)
    monkeypatch.setattr(e, 'CAPTURES', [e.SCK, 'avfoundation'])
    monkeypatch.setattr(e, 'ENCODERS', ['h264_videotoolbox', 'libx264'])
    monkeypatch.setattr(e, 'encoder_possible', lambda enc, names: True)
    got = list(e._legacy_pipelines('ffmpeg', 'desktop', 0, log=lambda m: None))
    assert got == [(e.SCK, 'h264_videotoolbox')]
    assert (e.SCK, 'libx264') not in tried


def test_zoom_on_mac_uses_avfoundation(monkeypatch):
    monkeypatch.setattr(e, 'IS_MAC', True)
    assert e.parse_args(['--zoom', '1.5']).capture == 'avfoundation'
    assert e.parse_args([]).capture in (None, e.os.environ.get('SHRAMKO_CAPTURE'))


def test_stats_line_shows_the_mac_delay():
    w = dict(lat_p50_ms=3.0, lat_p95_ms=5.0, shown_fps=100.0)
    stats = dict(send_fps=100.0, paused=False, mac_age_ms=[4.0] * 90 + [9.0] * 10 + [5000.0])
    assert ' | mac capture->sent p50 4.0 p95 9.0 ms' in e.stats_tail(stats, w)
    assert 'mac capture' not in e.stats_tail(dict(send_fps=1.0, paused=False), w)


def test_helper_extra_args_file(monkeypatch, tmp_path):
    f = tmp_path / 'sck-args.txt'
    f.write_text('--lowlatency --profile main\n')
    monkeypatch.setattr(e, 'SCK_ARGS_FILE', str(f))
    assert e.sck_command(100, 30, 0, 1)[-3:] == ['--lowlatency', '--profile', 'main']
