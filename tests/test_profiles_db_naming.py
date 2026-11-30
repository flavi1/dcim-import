from datetime import datetime
from pathlib import Path

import pytest

from dcim_import import profiles as pr
from dcim_import.db import Database, Record
from dcim_import.naming import dest_filename, unique_dest

DVC_FACTS = {"usb_id": "0d64:5566", "usb_vendor": "DVC", "usb_product": "Mass Storage"}


def default_cfg():
    return pr.parse_config(pr.DEFAULT_CONFIG)


def test_default_config_is_valid():
    cfg = default_cfg()
    assert cfg.warnings == []
    assert cfg.stale_days == 90
    assert cfg.profiles[0].suffix == ".3D.HSBS"


def test_match_by_usb_and_by_exif():
    cfg = default_cfg()
    assert pr.match_profile(cfg.profiles, DVC_FACTS).name.startswith("Caméra 3D DVC")
    exif = {"exif_make": "DVC", "exif_model": "DVC", "exif_software": "DVX5F9 V1.23-STD"}
    assert pr.match_profile(cfg.profiles, exif) is not None
    # AND dans un bloc : Make seul ne suffit pas
    assert pr.match_profile(cfg.profiles, {"exif_make": "DVC"}) is None
    assert pr.match_profile(cfg.profiles, {"usb_id": "1234:abcd"}) is None
    assert pr.match_profile(cfg.profiles, {}) is None


def test_other_profile_tab_and_wildcards():
    cfg = pr.parse_config(
        '[[profile]]\nname="Autre"\nsuffix=".3D.HTAB"\n[[profile.match]]\nexif_model="Foo*"\n'
    )
    assert pr.match_profile(cfg.profiles, {"exif_model": "FooBar 2"}).suffix == ".3D.HTAB"


def test_config_warnings():
    cfg = pr.parse_config(
        '[[profile]]\nname="X"\nsuffix=".stereo"\n[[profile.match]]\nbogus="1"\n'
    )
    assert any("hors convention" in w for w in cfg.warnings)
    assert any("inconnue" in w for w in cfg.warnings)
    assert any("aucun critère" in w for w in cfg.warnings)


def test_invalid_toml():
    with pytest.raises(pr.ConfigError):
        pr.parse_config("[[profile")


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Movie.3D.HSBS.mkv", ".3D.HSBS"),
        ("movie 3d sbs.avi", ".3D.SBS"),
        ("x-3D-htab-720p.mp4", ".3D.HTAB"),
        ("clip_3D_FSBS.avi", ".3D.FSBS"),
        ("FILE0138.AVI", None),
        ("only.sbs.avi", None),       # Kodi exige aussi le jeton 3D
        ("3d_only.avi", None),
        ("holiday3dsbs.avi", None),    # pas de séparateurs : pas des jetons
    ],
)
def test_suffix_from_name(name, expected):
    assert pr.suffix_from_name(name) == expected


def test_decide_stereo_precedence():
    prof = default_cfg().profiles[0]
    assert pr.decide_stereo(prof, None, None) == pr.StereoDecision(".3D.HSBS", "profil", prof.name)
    assert pr.decide_stereo(None, None, None).source == "aucun"
    assert pr.decide_stereo(None, None, ".3D.HTAB").suffix == ".3D.HTAB"
    # le fichier l'emporte sur le profil, avec avertissement
    d = pr.decide_stereo(prof, ".3D.HTAB", None)
    assert d.suffix == ".3D.HTAB" and d.source == "fichier" and d.conflict
    # accord : pas de conflit
    assert pr.decide_stereo(prof, None, ".3D.HSBS").conflict is None
    # métadonnées avant nom
    assert pr.decide_stereo(None, ".3D.HSBS", ".3D.HTAB").suffix == ".3D.HSBS"


def test_toml_snippet_roundtrip():
    facts = {**DVC_FACTS, "exif_make": "DVC", "exif_model": "M1"}
    cfg = pr.parse_config(pr.toml_snippet(facts))
    assert cfg.warnings == []
    assert pr.match_profile(cfg.profiles, DVC_FACTS) is not None


def test_dest_filename_counter_before_suffix():
    when = datetime(2026, 11, 30, 11, 41, 52)
    assert dest_filename(when, ".3D.HSBS", ".AVI") == "11_41_52.3D.HSBS.avi"
    assert dest_filename(when, ".3D.HSBS", ".AVI", 2) == "11_41_52_2.3D.HSBS.avi"
    assert dest_filename(when, "", ".JPG") == "11_41_52.jpg"


def test_unique_dest_collisions(tmp_path):
    when = datetime(2026, 11, 30, 11, 41, 52)
    reserved: set[Path] = set()
    p1, c1 = unique_dest(tmp_path, when, "", ".jpg", reserved)
    assert p1 == tmp_path / "2026/11/30/11_41_52.jpg" and c1 is None
    reserved.add(p1)
    p2, c2 = unique_dest(tmp_path, when, "", ".jpg", reserved)
    assert p2.name == "11_41_52_1.jpg" and c2 == p1
    p1.parent.mkdir(parents=True)
    p1.write_bytes(b"x")
    reserved.add(p2)
    p3, _ = unique_dest(tmp_path, when, "", ".jpg", reserved)
    assert p3.name == "11_41_52_2.jpg"


def make_record(sha="a" * 64, **kw):
    base = dict(
        sha256=sha, size=10, src_name="FILE0001.JPG", src_mtime_ns=5, kind="photo",
        src_date=datetime(2024, 7, 17, 21, 1, 21), delta_seconds=0,
        final_date=datetime(2024, 7, 17, 21, 1, 21), suffix=".3D.HSBS", profile="p",
        dest_path="/x/y.jpg", dest_size=10, dest_sha256=sha,
    )
    base.update(kw)
    return Record(**base)


def test_database_roundtrip(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    assert db.find_by_hash("a" * 64) is None
    db.record(make_record())
    rec = db.find_by_hash("a" * 64)
    assert rec.src_date == datetime(2024, 7, 17, 21, 1, 21) and rec.suffix == ".3D.HSBS"
    assert db.find_quick("FILE0001.JPG", 10, 5).sha256 == "a" * 64
    assert db.find_quick("FILE0001.JPG", 11, 5) is None
    # ré-import du même contenu : mise à jour, pas de doublon
    db.record(make_record(dest_path="/z/new.jpg", delta_seconds=60))
    assert db.find_by_hash("a" * 64).dest_path == "/z/new.jpg"
    assert db.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 1
    db.mark_deleted("a" * 64)
    assert db.conn.execute("SELECT deleted_at FROM imports").fetchone()[0] is not None
