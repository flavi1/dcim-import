import numpy as np
import pytest

from dcim_import import enhance as E
from dcim_import.db import Database, Record
from dcim_import.postprocess import main

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


def test_geometry_from_suffix():
    assert E.Geometry.from_suffix(".3D.HSBS").density == (0.5, 1.0)
    assert E.Geometry.from_suffix(".3D.HTAB").density == (1.0, 0.5)
    assert E.Geometry.from_suffix(".3D.FSBS").density == (1.0, 1.0)
    assert E.Geometry.from_suffix("").density == (1.0, 1.0)


def test_levels_stretch_and_dimensions():
    rng = np.random.default_rng(1)
    img = rng.integers(40, 180, (64, 96, 3), dtype=np.uint8)
    p = E.estimate([img])
    assert 0 < p.black < 60 and p.white >= 178
    out = E.apply_photo(img, E.Geometry(), p, E.Recipe(deconvolve=False))
    assert out.shape == img.shape and out.dtype == np.uint8
    assert out.min() < img.min() and out.max() > img.max()


def test_deconvolution_sharpens_blurred_edge():
    img = np.zeros((64, 64, 3), np.uint8)
    img[:, 32:] = 200
    blurred = E.blur(img[..., 1].astype(np.float32), 2.0, 2.0)
    sharp = E.richardson_lucy(blurred, 2.0, 2.0, 10)
    assert np.abs(np.diff(sharp[32, 28:36])).max() > np.abs(np.diff(blurred[32, 28:36])).max()


def test_ffmpeg_filter_mentions_expected_filters():
    f = E.ffmpeg_filter(E.Geometry.from_suffix(".3D.HSBS"), E.Params(20, 200))
    assert "colorlevels" in f and "eq=saturation" in f and "unsharp=lx=3:ly=5" in f


def test_postprocess_converts_to_avif_and_updates_db(tmp_path):
    photos = tmp_path / "Photos" / "2026" / "12" / "05"
    photos.mkdir(parents=True)
    src = photos / "10_00_00.3D.HSBS.jpg"
    Image.fromarray(np.random.default_rng(2).integers(30, 200, (60, 96, 3), dtype=np.uint8)).save(src, quality=90)
    db_path = tmp_path / "t.db"
    db = Database(db_path)
    from datetime import datetime
    now = datetime(2026, 12, 5, 10)
    db.record(Record("a" * 64, 10, "X.JPG", 1, "photo", now, 0, now, ".3D.HSBS", "Cam", str(src), src.stat().st_size, "b" * 64))
    db.close()
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'[paths]\nphotos="{tmp_path / "Photos"}"\nvideos="{tmp_path / "V"}"\n[[profile]]\nname="Cam"\nsuffix=".3D.HSBS"\nenhance=true\n[[profile.match]]\nusb_id="1:2"\n')
    assert main(["--config", str(cfg), "--db", str(db_path)]) == 0
    dst = src.with_suffix(".avif")
    assert dst.is_file() and not src.exists()
    with Image.open(dst) as im:
        assert im.size == (96, 60)
    db = Database(db_path)
    rec = db.find_by_hash("a" * 64)
    assert rec.dest_path == str(dst) and rec.dest_size == dst.stat().st_size and rec.dest_sha256 != "b" * 64
