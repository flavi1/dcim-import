"""Détection des volumes contenant un dossier DCIM et identité USB de l'appareil.

L'identité USB est lue directement dans sysfs (aucune commande externe) :
point de montage -> major:minor (/proc/self/mountinfo) -> /sys/dev/block/M:m
-> remontée des répertoires parents jusqu'au périphérique USB (idVendor/idProduct).
"""

from __future__ import annotations

import getpass
import re
from dataclasses import dataclass
from pathlib import Path

MOUNTINFO = Path("/proc/self/mountinfo")
SYS_DEV_BLOCK = Path("/sys/dev/block")


@dataclass(frozen=True)
class UsbIdentity:
    vendor_id: str
    product_id: str
    manufacturer: str | None = None
    product: str | None = None
    serial: str | None = None

    @property
    def usb_id(self) -> str:
        return f"{self.vendor_id}:{self.product_id}"


@dataclass(frozen=True)
class Volume:
    root: Path
    dcim: Path
    usb: UsbIdentity | None = None

    @property
    def label(self) -> str:
        return self.root.name or str(self.root)


def default_bases(user: str | None = None) -> list[Path]:
    user = user or getpass.getuser()
    return [Path("/media") / user, Path("/run/media") / user]


def find_dcim(root: Path) -> Path | None:
    """Retourne le dossier DCIM de `root`, sans tenir compte de la casse (FAT)."""
    try:
        for child in root.iterdir():
            if child.name.lower() == "dcim" and child.is_dir():
                return child
    except OSError:
        return None
    return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return None


def identity_from_syspath(real: Path) -> UsbIdentity | None:
    """Remonte depuis un chemin sysfs jusqu'au périphérique USB parent."""
    for node in (real, *real.parents):
        vid = _read(node / "idVendor")
        pid = _read(node / "idProduct")
        if vid and pid:
            return UsbIdentity(
                vendor_id=vid.lower(),
                product_id=pid.lower(),
                manufacturer=_read(node / "manufacturer"),
                product=_read(node / "product"),
                serial=_read(node / "serial"),
            )
    return None


def _unescape_mountpoint(raw: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), raw)


def _device_numbers(path: Path, mountinfo: Path) -> str | None:
    """major:minor du système de fichiers monté qui contient `path`."""
    try:
        text = mountinfo.read_text()
    except OSError:
        return None
    target = path.resolve()
    best: tuple[int, str] | None = None
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        mountpoint = Path(_unescape_mountpoint(fields[4]))
        if target == mountpoint or mountpoint in target.parents:
            depth = len(mountpoint.parts)
            if best is None or depth >= best[0]:
                best = (depth, fields[2])
    return best[1] if best else None


def usb_identity_for_path(
    path: Path,
    mountinfo: Path = MOUNTINFO,
    sys_dev_block: Path = SYS_DEV_BLOCK,
) -> UsbIdentity | None:
    numbers = _device_numbers(path, mountinfo)
    if numbers is None:
        return None
    node = sys_dev_block / numbers
    try:
        real = node.resolve(strict=True)
    except OSError:
        return None
    return identity_from_syspath(real)


def volume_from_root(
    root: Path,
    mountinfo: Path = MOUNTINFO,
    sys_dev_block: Path = SYS_DEV_BLOCK,
) -> Volume | None:
    dcim = find_dcim(root)
    if dcim is None:
        return None
    return Volume(root, dcim, usb_identity_for_path(root, mountinfo, sys_dev_block))


def discover_volumes(
    bases: list[Path] | None = None,
    mountinfo: Path = MOUNTINFO,
    sys_dev_block: Path = SYS_DEV_BLOCK,
) -> list[Volume]:
    volumes: list[Volume] = []
    for base in bases if bases is not None else default_bases():
        if not base.is_dir():
            continue
        try:
            children = sorted(base.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir():
                vol = volume_from_root(child, mountinfo, sys_dev_block)
                if vol:
                    volumes.append(vol)
    return volumes
