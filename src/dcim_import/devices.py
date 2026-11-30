"""Détection des volumes contenant un dossier DCIM et identité USB de l'appareil.

L'identité USB est lue directement dans sysfs (aucune commande externe) :
point de montage -> major:minor (/proc/self/mountinfo) -> /sys/dev/block/M:m
-> remontée des répertoires parents jusqu'au périphérique USB (idVendor/idProduct).

Les téléphones Android (MTP/PTP) ne sont pas des périphériques de stockage de masse : pas de
point de montage sous /media, pas de périphérique bloc. gvfs les expose sous
/run/user/UID/gvfs/mtp:host=<nom>/<stockage>/DCIM (une entrée par stockage : mémoire interne,
carte SD). Leur identité USB est retrouvée à partir du nom de l'hôte gvfs.
"""

from __future__ import annotations

import getpass
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

MOUNTINFO = Path("/proc/self/mountinfo")
SYS_DEV_BLOCK = Path("/sys/dev/block")
SYS_USB_DEVICES = Path("/sys/bus/usb/devices")
GVFS_PREFIXES = ("mtp:host=", "gphoto2:host=")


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
        host = gvfs_host(self.root)
        if host:
            return f"{unquote(host.split('=', 1)[1])} / {self.root.name}"
        return self.root.name or str(self.root)


def gvfs_host(path: Path) -> str | None:
    """Composant `mtp:host=…` (ou `gphoto2:host=…`) d'un chemin gvfs, sinon None."""
    for part in (path, *path.parents):
        if part.name.startswith(GVFS_PREFIXES):
            return part.name
    return None


def default_gvfs_dir() -> Path:
    return Path(f"/run/user/{os.getuid()}/gvfs")


def identity_for_gvfs_host(host: str, sys_usb: Path = SYS_USB_DEVICES) -> UsbIdentity | None:
    """Identité USB d'un hôte gvfs.

    Deux formes de nom existent : `mtp:host=%5Busb%3A001%2C019%5D` (bus, périphérique ; change à
    chaque branchement) et `mtp:host=MARQUE_MODELE_SERIE` (ou `vvvv_pppp_SERIE` selon la version).
    """
    name = unquote(host.split("=", 1)[1])
    m = re.fullmatch(r"\[usb:(\d+),(\d+)\]", name)
    try:
        nodes = sorted(sys_usb.iterdir())
    except OSError:
        nodes = []
    for node in nodes:
        if m:
            bus, dev = _read(node / "busnum"), _read(node / "devnum")
            if bus and dev and int(bus) == int(m.group(1)) and int(dev) == int(m.group(2)):
                return identity_from_syspath(node.resolve())
            continue
        serial = _read(node / "serial")
        if serial and (name == serial or name.endswith("_" + serial)):
            return identity_from_syspath(node.resolve())
    m = re.fullmatch(r"([0-9a-fA-F]{4})_([0-9a-fA-F]{4})_.+", name)
    if m:
        return UsbIdentity(vendor_id=m.group(1).lower(), product_id=m.group(2).lower())
    return None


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
    sys_usb: Path = SYS_USB_DEVICES,
) -> Volume | None:
    dcim = find_dcim(root)
    if dcim is None:
        return None
    usb = usb_identity_for_path(root, mountinfo, sys_dev_block)
    if usb is None:
        host = gvfs_host(root)
        if host:
            usb = identity_for_gvfs_host(host, sys_usb)
    return Volume(root, dcim, usb)


def gvfs_storage_roots(gvfs_dir: Path) -> list[Path]:
    """Stockages des appareils MTP/PTP montés par gvfs (mémoire interne, carte SD…)."""
    roots: list[Path] = []
    try:
        hosts = sorted(h for h in gvfs_dir.iterdir() if h.name.startswith(GVFS_PREFIXES))
    except OSError:
        return roots
    for host in hosts:
        try:
            roots.extend(sorted(c for c in host.iterdir() if c.is_dir()))
        except OSError:  # téléphone verrouillé ou mode « charge seule »
            continue
    return roots


def discover_volumes(
    bases: list[Path] | None = None,
    mountinfo: Path = MOUNTINFO,
    sys_dev_block: Path = SYS_DEV_BLOCK,
    gvfs_dir: Path | None = None,
    sys_usb: Path = SYS_USB_DEVICES,
) -> list[Volume]:
    roots: list[Path] = []
    for base in bases if bases is not None else default_bases():
        if not base.is_dir():
            continue
        try:
            roots.extend(c for c in sorted(base.iterdir()) if c.is_dir())
        except OSError:
            continue
    roots.extend(gvfs_storage_roots(gvfs_dir if gvfs_dir is not None else default_gvfs_dir()))
    volumes: list[Volume] = []
    for root in roots:
        vol = volume_from_root(root, mountinfo, sys_dev_block, sys_usb)
        if vol:
            volumes.append(vol)
    return volumes
