from pathlib import Path

from dcim_import import devices
from dcim_import.scan import scan_volume


def make_sysfs(tmp_path: Path):
    """Reproduit l'arborescence sysfs d'une caméra USB à deux LUN."""
    usb = tmp_path / "sys/devices/pci0000:00/0000:00:14.0/usb1/1-5"
    (usb).mkdir(parents=True)
    for name, value in {
        "idVendor": "0d64",
        "idProduct": "5566",
        "manufacturer": "DVC",
        "product": "Mass Storage",
        "serial": "0123456789",
    }.items():
        (usb / name).write_text(value + "\n")
    part = usb / "1-5:1.0/host4/target4:0:0/4:0:0:0/block/sda/sda1"
    part.mkdir(parents=True)
    blockdir = tmp_path / "sys/dev/block"
    blockdir.mkdir(parents=True)
    (blockdir / "8:1").symlink_to(part)
    # un disque interne, sans parent USB
    internal = tmp_path / "sys/devices/platform/mmc/mmcblk0p2"
    internal.mkdir(parents=True)
    (blockdir / "179:2").symlink_to(internal)
    return blockdir


def make_mountinfo(tmp_path: Path, card: Path) -> Path:
    mi = tmp_path / "mountinfo"
    mi.write_text(
        f"26 1 179:2 / / rw - ext4 /dev/mmcblk0p2 rw\n"
        f"90 26 8:1 / {str(card).replace(' ', chr(92) + '040')} rw - exfat /dev/sda1 rw\n"
    )
    return mi


def test_find_dcim_case_insensitive(tmp_path):
    (tmp_path / "dcim").mkdir()
    assert devices.find_dcim(tmp_path).name == "dcim"
    assert devices.find_dcim(tmp_path / "nothing") is None


def test_identity_from_syspath(tmp_path):
    blockdir = make_sysfs(tmp_path)
    ident = devices.identity_from_syspath((blockdir / "8:1").resolve())
    assert ident.usb_id == "0d64:5566"
    assert ident.manufacturer == "DVC"
    assert ident.product == "Mass Storage"
    assert devices.identity_from_syspath((blockdir / "179:2").resolve()) is None


def test_discover_volumes_with_usb_identity(tmp_path):
    blockdir = make_sysfs(tmp_path)
    base = tmp_path / "run/media/user"
    card = base / "0123-4567"
    (card / "DCIM/100MEDIA").mkdir(parents=True)
    (base / "NO-DCIM").mkdir()
    mi = make_mountinfo(tmp_path, card)
    vols = devices.discover_volumes([base, tmp_path / "absent"], mi, blockdir)
    assert [v.label for v in vols] == ["0123-4567"]
    assert vols[0].usb.usb_id == "0d64:5566"


def test_mountpoint_with_space(tmp_path):
    blockdir = make_sysfs(tmp_path)
    card = tmp_path / "my card"
    (card / "DCIM").mkdir(parents=True)
    mi = make_mountinfo(tmp_path, card)
    vol = devices.volume_from_root(card, mi, blockdir)
    assert vol.usb.usb_id == "0d64:5566"


def test_volume_on_internal_disk_has_no_usb(tmp_path):
    blockdir = make_sysfs(tmp_path)
    plain = tmp_path / "plain"
    (plain / "DCIM").mkdir(parents=True)
    mi = make_mountinfo(tmp_path, tmp_path / "elsewhere")
    vol = devices.volume_from_root(plain, mi, blockdir)
    assert vol is not None and vol.usb is None


def test_scan_whitelist_and_hidden(tmp_path):
    dcim = tmp_path / "DCIM"
    (dcim / "100MEDIA").mkdir(parents=True)
    (dcim / ".hidden").mkdir()
    (dcim / ".hidden/x.jpg").write_bytes(b"x")
    (dcim / "100MEDIA/FILE0001.JPG").write_bytes(b"jpg")
    (dcim / "100MEDIA/FILE0002.AVI").write_bytes(b"avi")
    (dcim / "100MEDIA/notes.docx").write_bytes(b"doc")
    (dcim / "100MEDIA/._FILE0001.JPG").write_bytes(b"mac")
    vol = devices.Volume(tmp_path, dcim)
    found, ignored = scan_volume(vol)
    assert [(c.name, c.kind) for c in found] == [("FILE0001.JPG", "photo"), ("FILE0002.AVI", "video")]
    assert [p.name for p in ignored] == ["notes.docx"]
