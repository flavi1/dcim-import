import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from dcim_import import importer, meta as m
from dcim_import.cli import main
from dcim_import.db import Database
from dcim_import.devices import UsbIdentity, Volume
from dcim_import.importer import IO, Options, run_import, verify_deletable
from dcim_import.profiles import DEFAULT_CONFIG, parse_config
from tests.fixtures import make_avi, make_jpeg

NOW = datetime(2026, 11, 30, 12, 0, 0)
DVC = UsbIdentity("0d64", "5566", "DVC", "Mass Storage", "0123456789")


class Console:
    def __init__(self, answers=()):
        self.lines: list[str] = []
        self.answers = list(answers)
        self.prompts: list[str] = []

    def io(self) -> IO:
        def ask(prompt):
            self.prompts.append(prompt)
            if not self.answers:
                raise EOFError
            return self.answers.pop(0)

        return IO(out=self.lines.append, ask=ask)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def env(tmp_path):
    cfg = parse_config(DEFAULT_CONFIG)
    cfg.photo_format = cfg.video_format = "none"  # ces tests vérifient la copie brute ; la chaîne est testée à part
    for prof in cfg.profiles:
        prof.photo_postprocess = prof.video_postprocess = ""
    cfg.photos_dir = tmp_path / "Photos"
    cfg.videos_dir = tmp_path / "Videos"
    db = Database(tmp_path / "db.sqlite")
    yield tmp_path, cfg, db
    db.close()


def card(tmp_path, name="card", usb=DVC) -> Volume:
    root = tmp_path / name
    (root / "DCIM" / "100MEDIA").mkdir(parents=True, exist_ok=True)
    return Volume(root, root / "DCIM", usb)


def files_under(path: Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*") if p.is_file())


def test_import_copy_name_and_delete_only_copied(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:29 10:00:00")
    make_avi(media / "FILE0002.AVI", date="2026-11-29", time="09:00:00")
    (media / "notes.docx").write_bytes(b"un document word oublie")
    console = Console()
    code = run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), console.io())
    assert code == 0, console.text
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.3D.HSBS.jpg"]
    assert files_under(cfg.videos_dir) == ["2026/11/29/09_00_00.3D.HSBS.avi"]
    # seuls les médias copiés disparaissent : le .docx reste
    assert files_under(vol.dcim) == ["100MEDIA/notes.docx"]
    assert db.conn.execute("SELECT COUNT(*) FROM imports WHERE deleted_at IS NOT NULL").fetchone()[0] == 2
    # contenu identique à la source (delta nul)
    assert (cfg.photos_dir / "2026/11/29/10_00_00.3D.HSBS.jpg").read_bytes().endswith(b"JPEGDATA\xff\xd9")


def test_dry_run_changes_nothing(env):
    tmp, cfg, db = env
    vol = card(tmp)
    make_jpeg(vol.dcim / "100MEDIA/FILE0001.JPG", dt="2026:11:29 10:00:00")
    console = Console()
    run_import(cfg, db, [vol], Options(dry_run=True, use_ffprobe=False, now=NOW), console.io())
    assert not cfg.photos_dir.exists()
    assert (vol.dcim / "100MEDIA/FILE0001.JPG").exists()
    assert "10_00_00.3D.HSBS.jpg" in console.text
    assert db.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


def test_declined_deletion_keeps_card(env):
    tmp, cfg, db = env
    vol = card(tmp)
    make_jpeg(vol.dcim / "100MEDIA/FILE0001.JPG", dt="2026:11:29 10:00:00")
    console = Console(answers=["n"])
    run_import(cfg, db, [vol], Options(use_ffprobe=False, now=NOW), console.io())
    assert (vol.dcim / "100MEDIA/FILE0001.JPG").exists()
    assert len(files_under(cfg.photos_dir)) == 1


def test_reimport_same_content_is_duplicate_not_copied_twice(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:29 10:00:00")
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), Console().io())
    # même contenu, autre mtime : reconnu par son hash, pas recopié
    os.utime(media / "FILE0001.JPG", (1, 1))
    console = Console()
    run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), console.io())
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.3D.HSBS.jpg"]
    assert not (media / "FILE0001.JPG").exists()  # déjà sauvegardé : peut être vidé


def test_known_file_is_recognized_without_rehash_and_deleted_after_verification(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:29 10:00:00")
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), Console().io())
    console = Console()
    run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), console.io())
    assert "déjà importés" in console.text
    assert not (media / "FILE0001.JPG").exists()


def test_known_file_kept_if_library_copy_is_gone(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:29 10:00:00")
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), Console().io())
    (cfg.photos_dir / "2026/11/29/10_00_00.3D.HSBS.jpg").unlink()
    run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), Console().io())
    # la copie manquait : elle est refaite, puis la carte peut être vidée
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.3D.HSBS.jpg"]


def test_verify_deletable_refuses_when_copy_missing_or_source_changed(env):
    tmp, cfg, db = env
    vol = card(tmp)
    src = make_jpeg(vol.dcim / "100MEDIA/FILE0001.JPG", dt="2026:11:29 10:00:00")
    items, _ = importer.build_items([vol], cfg, db, Options(use_ffprobe=False))
    item = items[0]
    item.final = item.meta.capture
    importer.plan_destinations(items, cfg)
    importer.copy_item(item, db, timedelta(0))
    assert item.status == "copied" and verify_deletable(item, db) is None
    item.dest.unlink()
    assert verify_deletable(item, db) == "copie introuvable"
    assert verify_deletable(importer.Item(item.cand, item.meta, {}, None, item.decision), db) == "non copié"
    src.write_bytes(src.read_bytes() + b"x")
    assert verify_deletable(item, db) in ("modifié depuis l'analyse", "copie introuvable")


def test_clock_correction_applies_delta_to_names_and_metadata(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2020:01:01 09:00:00", payload=b"A")
    make_jpeg(media / "FILE0002.JPG", dt="2020:01:01 10:00:00", payload=b"B")
    make_avi(media / "FILE0003.AVI", date="2020-01-01", time="09:30:00")
    console = Console(answers=["2026-11-30 11:00:00", "o"])  # le plus récent (10:00) est en fait 11:00 aujourd'hui
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), console.io())
    delta = datetime(2026, 11, 30, 11, 0) - datetime(2020, 1, 1, 10, 0)
    assert files_under(cfg.photos_dir) == ["2026/11/30/10_00_00.3D.HSBS.jpg", "2026/11/30/11_00_00.3D.HSBS.jpg"]
    assert files_under(cfg.videos_dir) == ["2026/11/30/10_30_00.3D.HSBS.avi"]
    # métadonnées de la copie corrigées…
    copy = cfg.photos_dir / "2026/11/30/11_00_00.3D.HSBS.jpg"
    assert m.read_meta(copy, "photo", 0, use_ffprobe=False).capture == datetime(2026, 11, 30, 11, 0)
    avi = cfg.videos_dir / "2026/11/30/10_30_00.3D.HSBS.avi"
    assert m.read_meta(avi, "video", 0, use_ffprobe=False).capture == datetime(2026, 11, 30, 10, 30)
    # …mais la source n'a pas bougé, et le journal garde l'identité d'origine
    assert m.read_meta(media / "FILE0002.JPG", "photo", 0, use_ffprobe=False).capture == datetime(2020, 1, 1, 10)
    row = db.conn.execute("SELECT src_date, final_date, delta_seconds FROM imports WHERE src_name='FILE0002.JPG'").fetchone()
    assert row["src_date"].startswith("2020-01-01T10:00:00")
    assert row["final_date"].startswith("2026-11-30T11:00:00")
    assert row["delta_seconds"] == int(delta.total_seconds())


def test_clock_check_skipped_with_yes_and_dates_kept(env):
    tmp, cfg, db = env
    vol = card(tmp)
    make_jpeg(vol.dcim / "100MEDIA/FILE0001.JPG", dt="2020:01:01 09:00:00")
    console = Console()
    run_import(cfg, db, [vol], Options(assume_yes=True, no_delete=True, use_ffprobe=False, now=NOW), console.io())
    assert files_under(cfg.photos_dir) == ["2020/01/01/09_00_00.3D.HSBS.jpg"]
    assert "suspecte" in console.text and console.prompts == []


def test_same_second_collisions_and_identical_content(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:29 10:00:00", payload=b"AAA")
    make_jpeg(media / "FILE0002.JPG", dt="2026:11:29 10:00:00", payload=b"BBB")
    make_jpeg(media / "FILE0003.JPG", dt="2026:11:29 10:00:00", payload=b"AAA")  # identique à FILE0001
    run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), Console().io())
    assert files_under(cfg.photos_dir) == [
        "2026/11/29/10_00_00.3D.HSBS.jpg",
        "2026/11/29/10_00_00_1.3D.HSBS.jpg",
    ]
    assert files_under(vol.dcim) == []  # les trois sources sont sauvegardées


def test_unknown_device_is_copied_in_2d_and_reported(env, tmp_path):
    tmp, cfg, db = env
    vol = card(tmp, usb=UsbIdentity("1234", "abcd", "Acme", "Cam", None))
    make_jpeg(vol.dcim / "100MEDIA/IMG_1.JPG", dt="2026:11:29 10:00:00", make="Acme", model="X1", software=None)
    console = Console()
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), console.io())
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.jpg"]
    assert "copié(s) en 2D (appareil sans profil)" in console.text
    assert "profile.match" not in console.text  # le bloc TOML va dans le journal, pas à l'écran


def test_unknown_device_with_3d_name_keeps_the_info(env):
    tmp, cfg, db = env
    vol = card(tmp, usb=None)
    make_jpeg(vol.dcim / "100MEDIA/shot.3D.HTAB.JPG", dt="2026:11:29 10:00:00", make=None, model=None, software=None)
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), Console().io())
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.3D.HTAB.jpg"]


def test_file_indication_wins_over_profile_with_warning(env):
    tmp, cfg, db = env
    vol = card(tmp)  # profil DVC = HSBS
    make_jpeg(vol.dcim / "100MEDIA/shot.3D.HTAB.JPG", dt="2026:11:29 10:00:00")
    console = Console()
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), console.io())
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.3D.HTAB.jpg"]
    assert "l'indication du fichier est retenue" in console.text


def test_corrupt_copy_is_detected_and_source_kept(env, monkeypatch):
    tmp, cfg, db = env
    vol = card(tmp)
    src = make_jpeg(vol.dcim / "100MEDIA/FILE0001.JPG", dt="2026:11:29 10:00:00")
    real = importer.sha256_file
    monkeypatch.setattr(importer, "sha256_file", lambda p: "0" * 64 if str(p).endswith(".part") else real(p))
    console = Console()
    code = run_import(cfg, db, [vol], Options(assume_yes=True, use_ffprobe=False, now=NOW), console.io())
    assert code == 1 and "ERREUR" in console.text
    assert src.exists()
    assert files_under(cfg.photos_dir) == []  # ni copie finale, ni .part


def test_cli_dry_run_with_source(tmp_path, capsys):
    root = tmp_path / "card"
    (root / "DCIM/100MEDIA").mkdir(parents=True)
    make_jpeg(root / "DCIM/100MEDIA/FILE0001.JPG", dt="2026:11:29 10:00:00")
    cfg = tmp_path / "config.toml"
    cfg.write_text(DEFAULT_CONFIG.replace("~/Images/Photos", str(tmp_path / "P")).replace("~/Videos", str(tmp_path / "V")).replace('"avif"', '"none"').replace('"webm"', '"none"')
                   .replace('photo_postprocess = "enhance-media --suffix={suffix} {in} {out}"', "")
                   .replace('video_postprocess = "enhance-media --suffix={suffix} {in} {out}"', ""))
    code = main(
        ["--dry-run", "--source", str(root), "--config", str(cfg), "--db", str(tmp_path / "d.db"),
         "--log", str(tmp_path / "l.log"), "--no-ffprobe"],
        now=NOW,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "10_00_00.3D.HSBS.jpg" in out and not (tmp_path / "P").exists()


def test_cli_init_config(tmp_path, capsys):
    target = tmp_path / "sub/config.toml"
    assert main(["--init-config", "--config", str(target)]) == 0
    assert "profile" in target.read_text()
    assert main(["--init-config", "--config", str(target)]) == 1


def test_since_ignores_older_files_and_never_deletes_them(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:20 10:00:00", payload=b"A")
    make_jpeg(media / "FILE0002.JPG", dt="2026:11:29 10:00:00", payload=b"B")
    make_avi(media / "FILE0003.AVI", date="2026-11-10", time="09:00:00")
    console = Console()
    opts = Options(assume_yes=True, use_ffprobe=False, now=NOW, since=datetime(2026, 11, 25))
    assert run_import(cfg, db, [vol], opts, console.io()) == 0, console.text
    assert files_under(cfg.photos_dir) == ["2026/11/29/10_00_00.3D.HSBS.jpg"]
    assert files_under(cfg.videos_dir) == []
    assert files_under(vol.dcim) == ["100MEDIA/FILE0001.JPG", "100MEDIA/FILE0003.AVI"]
    assert "2 fichier(s) antérieur(s) ignoré(s)" in console.text
    assert db.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 1


def test_since_boundary_is_inclusive_and_uses_corrected_date(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2020:01:01 09:00:00", payload=b"A")
    make_jpeg(media / "FILE0002.JPG", dt="2020:01:01 10:00:00", payload=b"B")
    # horloge corrigée : le plus récent devient le 30/11/2026 11:00, l'autre 10:00
    console = Console(answers=["2026-11-30 11:00:00", "o"])
    opts = Options(no_delete=True, use_ffprobe=False, now=NOW, since=datetime(2026, 11, 30, 11, 0))
    run_import(cfg, db, [vol], opts, console.io())
    assert files_under(cfg.photos_dir) == ["2026/11/30/11_00_00.3D.HSBS.jpg"]


def test_since_dry_run_and_known_files(env):
    tmp, cfg, db = env
    vol = card(tmp)
    media = vol.dcim / "100MEDIA"
    make_jpeg(media / "FILE0001.JPG", dt="2026:11:20 10:00:00", payload=b"A")
    run_import(cfg, db, [vol], Options(no_delete=True, use_ffprobe=False, now=NOW), Console().io())
    console = Console()
    opts = Options(assume_yes=True, use_ffprobe=False, now=NOW, since=datetime(2026, 11, 25))
    run_import(cfg, db, [vol], opts, console.io())
    # déjà importé mais antérieur à --since : la carte n'est pas touchée
    assert files_under(vol.dcim) == ["100MEDIA/FILE0001.JPG"]


def test_cli_since_parsing():
    from dcim_import.cli import build_parser

    p = build_parser()
    assert p.parse_args(["--since", "2026-11-25"]).since == datetime(2026, 11, 25)
    assert p.parse_args(["--since", "2026-11-25 14:30"]).since == datetime(2026, 11, 25, 14, 30)
    with pytest.raises(SystemExit):
        p.parse_args(["--since", "hier"])
