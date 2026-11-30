"""Inventaire des fichiers médias d'un dossier DCIM (liste blanche d'extensions)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .devices import Volume

PHOTO_EXT = {".jpg", ".jpeg", ".mpo", ".png", ".heic", ".dng", ".cr2", ".nef", ".arw", ".tif", ".tiff"}
VIDEO_EXT = {".avi", ".mp4", ".mov", ".mkv", ".mts", ".m2ts", ".3gp", ".mpg", ".mpeg"}


@dataclass(frozen=True)
class Candidate:
    path: Path
    volume: Volume
    kind: str  # "photo" | "video"
    size: int
    mtime_ns: int

    @property
    def name(self) -> str:
        return self.path.name


def kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    return None


def scan_volume(volume: Volume) -> tuple[list[Candidate], list[Path]]:
    """Retourne (médias à traiter, fichiers ignorés). Les dossiers/fichiers cachés sont passés."""
    found: list[Candidate] = []
    ignored: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(volume.dcim):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = Path(dirpath) / name
            kind = kind_of(path)
            if kind is None:
                ignored.append(path)
                continue
            try:
                st = path.stat()
            except OSError:
                ignored.append(path)
                continue
            found.append(Candidate(path, volume, kind, st.st_size, st.st_mtime_ns))
    return found, ignored
