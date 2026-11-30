from datetime import datetime, timedelta

import pytest

from dcim_import import meta as m
from tests.fixtures import make_avi, make_jpeg


def read(path, kind="photo"):
    return m.read_meta(path, kind, path.stat().st_mtime_ns, use_ffprobe=False)


@pytest.mark.parametrize("big", [True, False])
def test_jpeg_exif_read(tmp_path, big):
    p = make_jpeg(tmp_path / "a.jpg", big_endian=big)
    meta = read(p)
    assert meta.capture == datetime(2024, 7, 17, 21, 1, 21)
    assert meta.date_source == "exif"
    assert (meta.make, meta.model, meta.software) == ("DVC", "DVC", "DVX5F9 V1.23-STD")
    assert len(meta.exif_fields) == 3


def test_jpeg_without_exif_falls_back_to_mtime(tmp_path):
    p = tmp_path / "b.jpg"
    p.write_bytes(b"\xff\xd8\xff\xda\x00\x02data\xff\xd9")
    meta = read(p)
    assert meta.date_source == "mtime"
    assert meta.make is None


def test_jpeg_shift_dates_in_place(tmp_path):
    p = make_jpeg(tmp_path / "a.jpg")
    size = p.stat().st_size
    meta = read(p)
    assert m.shift_dates(p, meta, timedelta(days=500, hours=2)) == 3
    assert p.stat().st_size == size
    after = read(p)
    assert after.capture == datetime(2024, 7, 17, 21, 1, 21) + timedelta(days=500, hours=2)
    assert after.software == "DVX5F9 V1.23-STD"
    # tout le reste du fichier est intact
    assert p.read_bytes().endswith(b"JPEGDATA\xff\xd9")


def test_avi_read_and_shift(tmp_path):
    p = make_avi(tmp_path / "v.avi")
    meta = read(p, "video")
    assert meta.capture == datetime(2024, 5, 6, 11, 41, 52)
    assert meta.date_source == "riff"
    size = p.stat().st_size
    m.shift_dates(p, meta, timedelta(days=30, hours=15))
    assert p.stat().st_size == size
    after = read(p, "video")
    assert after.capture == datetime(2024, 5, 6, 11, 41, 52) + timedelta(days=30, hours=15)
    assert after.riff_date.text == "2024-06-06"
    assert after.riff_time.text == "02:41:52"


def test_avi_without_info_uses_mtime(tmp_path):
    p = make_avi(tmp_path / "v.avi", date=None, time=None)
    assert read(p, "video").date_source == "mtime"


def test_shift_refuses_if_file_changed(tmp_path):
    p = make_jpeg(tmp_path / "a.jpg")
    meta = read(p)
    other = make_jpeg(tmp_path / "other.jpg", dt="2020:01:01 00:00:00")
    p.write_bytes(other.read_bytes())
    with pytest.raises(ValueError):
        m.shift_dates(p, meta, timedelta(days=1))


def test_stereo_from_ffprobe_mapping():
    sbs = {"streams": [{"side_data_list": [{"side_data_type": "Stereo 3D", "type": "side by side"}]}]}
    tab = {"streams": [{"side_data_list": [{"side_data_type": "Stereo 3D", "type": "top and bottom"}]}]}
    mkv = {"streams": [{"tags": {"stereo_mode": "left_right"}}]}
    assert m.stereo_suffix_from_ffprobe(sbs) == ".3D.HSBS"
    assert m.stereo_suffix_from_ffprobe(tab) == ".3D.HTAB"
    assert m.stereo_suffix_from_ffprobe(mkv) == ".3D.HSBS"
    assert m.stereo_suffix_from_ffprobe({"streams": [{}]}) is None
