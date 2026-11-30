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


def make_phone(tmp_path: Path, host: str):
    gvfs = tmp_path / "run/user/1000/gvfs"
    for storage in ("Internal shared storage", "Carte SD"):
        (gvfs / host / storage / "DCIM/Camera").mkdir(parents=True)
    (gvfs / "smb-share:server=nas").mkdir()
    (gvfs / "mtp:host=verrouille").mkdir()
    usb = tmp_path / "sys/bus/usb/devices/3-2"
    usb.mkdir(parents=True)
    for name, value in {"idVendor": "18d1", "idProduct": "4ee1", "manufacturer": "Google",
                        "product": "Pixel 7", "serial": "28071FDH3", "busnum": "3", "devnum": "14"}.items():
        (usb / name).write_text(value + "\n")
    return gvfs, tmp_path / "sys/bus/usb/devices"


def test_android_by_bus_and_device(tmp_path):
    gvfs, sysusb = make_phone(tmp_path, "mtp:host=%5Busb%3A003%2C014%5D")
    vols = devices.discover_volumes([], tmp_path / "none", tmp_path / "none", gvfs, sysusb)
    assert [v.root.name for v in vols] == ["Carte SD", "Internal shared storage"]
    assert all(v.usb.usb_id == "18d1:4ee1" and v.usb.product == "Pixel 7" for v in vols)
    assert vols[0].label == "[usb:003,014] / Carte SD"


def test_android_by_serial_name(tmp_path):
    gvfs, sysusb = make_phone(tmp_path, "mtp:host=Google_Pixel_7_28071FDH3")
    vols = devices.discover_volumes([], tmp_path / "none", tmp_path / "none", gvfs, sysusb)
    assert len(vols) == 2 and vols[0].usb.usb_id == "18d1:4ee1"


def test_android_vid_pid_name_without_sysfs(tmp_path):
    gvfs, _ = make_phone(tmp_path, "mtp:host=18D1_4EE1_XYZ")
    vols = devices.discover_volumes([], tmp_path / "none", tmp_path / "none", gvfs, tmp_path / "nosys")
    assert vols[0].usb.usb_id == "18d1:4ee1"


def test_android_source_option_resolves_identity(tmp_path):
    gvfs, sysusb = make_phone(tmp_path, "mtp:host=%5Busb%3A003%2C014%5D")
    root = gvfs / "mtp:host=%5Busb%3A003%2C014%5D" / "Internal shared storage"
    vol = devices.volume_from_root(root, tmp_path / "none", tmp_path / "none", sysusb)
    assert vol.usb.usb_id == "18d1:4ee1"


def test_android_dcim_scan_skips_hidden_thumbnails(tmp_path):
    gvfs, sysusb = make_phone(tmp_path, "mtp:host=%5Busb%3A003%2C014%5D")
    root = gvfs / "mtp:host=%5Busb%3A003%2C014%5D" / "Internal shared storage"
    (root / "DCIM/Camera/IMG_20260101_120000.jpg").write_bytes(b"x")
    (root / "DCIM/.thumbnails").mkdir()
    (root / "DCIM/.thumbnails/1.jpg").write_bytes(b"x")
    (root / "DCIM/Camera/.trashed-1-IMG_1.jpg").write_bytes(b"x")
    vol = devices.volume_from_root(root, tmp_path / "none", tmp_path / "none", sysusb)
    found, _ = scan_volume(vol)
    assert [c.name for c in found] == ["IMG_20260101_120000.jpg"]
