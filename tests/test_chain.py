import stat
import sys
from datetime import datetime

import pytest

from dcim_import.db import Database, Record
from dcim_import.devices import UsbIdentity, Volume
from dcim_import.importer import IO, Options, run_import
from dcim_import.profiles import ConfigError, parse_config
from dcim_import.reprocess import reprocess

Image = pytest.importorskip("PIL.Image")
from PIL import features  # noqa: E402

pytestmark = pytest.mark.skipif(not features.check("avif"), reason="Pillow sans AVIF")

NOW = datetime(2026, 12, 5, 12, 0, 0)
DVC = UsbIdentity("0d64", "5566", "DVC", "Mass Storage", "0123")


@pytest.fixture
def fake_tool(tmp_path):
    """Faux post-traitement : inverse la luminosité et écrit un PNG ; enregistre ses arguments."""
    tool = tmp_path / "bin" / "fake-enhance"
    tool.parent.mkdir()
    tool.write_text(f"""#!{sys.executable}
import sys
from PIL import Image, ImageOps
log, suffix, src, out = sys.argv[1:5]
open(log, "a").write(suffix + "\\n")
ImageOps.invert(Image.open(src).convert("RGB")).save(out)
""")
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    return tool


def config(tmp_path, tool, post=True):
    text = f'''
[paths]
photos = "{tmp_path / "P"}"
videos = "{tmp_path / "V"}"
[compression]
photo = "avif"
video = "none"
[[profile]]
name = "Cam"
suffix = ".3D.HSBS"
{f'photo_postprocess = "{tool} {tmp_path / "calls.log"} {{suffix}} {{in}} {{out}}"' if post else ""}
  [[profile.match]]
  usb_id = "0d64:5566"
'''
    cfg = parse_config(text)
    return cfg


def make_card(tmp_path):
    root = tmp_path / "card"
    (root / "DCIM/100").mkdir(parents=True)
    Image.new("RGB", (64, 32), (200, 10, 10)).save(root / "DCIM/100/F1.JPG", exif=Image.Exif().tobytes() or None)
    import os, time
    t = datetime(2026, 12, 5, 10, 0, 0).timestamp()
    os.utime(root / "DCIM/100/F1.JPG", (t, t))
    return Volume(root, root / "DCIM", DVC)


def test_import_runs_postprocess_then_compresses_and_indexes_final_file(tmp_path, fake_tool):
    cfg = config(tmp_path, fake_tool)
    vol = make_card(tmp_path)
    db = Database(tmp_path / "d.db")
    lines = []
    code = run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), IO(out=lines.append, ask=input))
    assert code == 0, lines
    final = tmp_path / "P/2026/12/05/10_00_00.3D.HSBS.avif"
    assert final.is_file()
    assert (tmp_path / "calls.log").read_text().strip() == ".3D.HSBS"
    with Image.open(final) as im:
        r, g, b = im.convert("RGB").getpixel((10, 10))
        assert r < 100 and g > 150  # image inversée par le faux post-traitement
    rec = next(db.conn.execute("SELECT * FROM imports"))
    assert rec["dest_path"] == str(final) and rec["dest_size"] == final.stat().st_size
    assert [p.name for p in final.parent.iterdir()] == [final.name]  # aucun fichier de travail
    assert not (vol.root / "DCIM/100/F1.JPG").exists()  # carte vidée seulement après tout cela


def test_failing_postprocess_keeps_source_and_leaves_nothing(tmp_path):
    cfg = config(tmp_path, "/bin/false")
    vol = make_card(tmp_path)
    db = Database(tmp_path / "d.db")
    lines = []
    run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), IO(out=lines.append, ask=input))
    assert (vol.root / "DCIM/100/F1.JPG").exists()
    assert not list((tmp_path / "P").rglob("*.avif")) and not [p for p in (tmp_path / "P").rglob("*") if p.is_file()]
    assert db.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


def test_missing_command_is_reported_before_anything_is_copied(tmp_path):
    cfg = config(tmp_path, "commande-inexistante-xyz")
    vol = make_card(tmp_path)
    lines = []
    code = run_import(cfg, Database(tmp_path / "d.db"), [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), IO(out=lines.append, ask=input))
    assert code == 2 and any("introuvable" in line for line in lines)
    assert (vol.root / "DCIM/100/F1.JPG").exists()


def test_reprocess_is_recursive_uses_db_then_name_and_updates_db(tmp_path, fake_tool):
    cfg = config(tmp_path, fake_tool)
    a = tmp_path / "P/2026/12/05/10_00_00.3D.HSBS.jpg"   # connu de la base
    b = tmp_path / "P/2026/12/06/11_00_00.3D.HSBS.jpg"   # hors base : profil trouvé par le suffixe du nom
    c = tmp_path / "P/2026/12/06/12_00_00.jpg"           # 2D hors base : compressé seulement
    for f in (a, b, c):
        f.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (40, 20), (200, 10, 10)).save(f)
    db = Database(tmp_path / "d.db")
    now = datetime(2026, 12, 5, 10)
    db.record(Record("a" * 64, 1, "F.JPG", 1, "photo", now, 0, now, ".3D.HSBS", "Cam", str(a), a.stat().st_size, "b" * 64))
    out = []
    assert reprocess(cfg, db, [tmp_path / "P"], out=out.append) == 0, out
    assert sorted(p.name for p in (tmp_path / "P").rglob("*") if p.is_file()) == ["10_00_00.3D.HSBS.avif", "11_00_00.3D.HSBS.avif", "12_00_00.avif"]
    assert (tmp_path / "calls.log").read_text().split() == [".3D.HSBS", ".3D.HSBS"]  # a et b, pas c
    rec = db.find_by_hash("a" * 64)
    assert rec.dest_path == str(a.with_suffix(".avif")) and rec.dest_sha256 != "b" * 64
    out.clear()
    assert reprocess(cfg, db, [tmp_path / "P"], out=out.append) == 0 and "Rien à traiter" in out[0]  # idempotent


def test_config_validation():
    with pytest.raises(ConfigError):
        parse_config('[compression]\nphoto = "heic"\n')
    with pytest.raises(ConfigError):
        parse_config('[[profile]]\nname = "X"\nphoto_postprocess = "cmd {in} {out}"\n')


# ---------------------------------------------------------------- vidéo MP4 (H.264, décodage matériel)

import shutil as _shutil
import subprocess as _sp

import pytest as _pytest


def _config_text(video: str, extra: str = "") -> str:
    return f'[compression]\nphoto = "none"\nvideo = "{video}"\n{extra}\n'


def test_mp4_final_ext_and_default_crf(tmp_path):
    from dcim_import.process import final_ext
    from dcim_import.profiles import load_config

    f = tmp_path / "c.toml"
    f.write_text(_config_text("mp4"))
    cfg = load_config(f)
    assert cfg.video_format == "mp4" and cfg.video_crf == 32
    assert final_ext(cfg, "video", ".AVI") == ".mp4"
    f.write_text(_config_text("webm"))
    assert load_config(f).video_crf == 45


def test_mp4_rejects_webm_crf(tmp_path):
    from dcim_import.profiles import ConfigError, load_config

    f = tmp_path / "c.toml"
    f.write_text(_config_text("mp4", "video_crf = 45"))
    with _pytest.raises(ConfigError, match="mp4"):
        load_config(f)


@_pytest.mark.skipif(not _shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_mp4_encoding_is_h264_high_level41(tmp_path):
    from dcim_import.process import compress_video

    src = tmp_path / "in.avi"
    _sp.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=640x360:d=2:r=30", "-f", "lavfi",
             "-i", "sine=d=2", "-c:v", "libx264", "-c:a", "pcm_s16le", str(src)], check=True)
    out = tmp_path / "out.mp4.part"
    compress_video(src, out, crf=32, progress=lambda f, s: None, fmt="mp4")
    info = _sp.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,profile,level,pix_fmt",
                    "-of", "compact", str(out)], capture_output=True, text=True).stdout
    assert "codec_name=h264" in info and "profile=High" in info and "level=41" in info and "pix_fmt=yuv420p" in info
    assert "codec_name=aac" in info
