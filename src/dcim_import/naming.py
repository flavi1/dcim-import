"""Chemins de destination : AAAA/MM/JJ/HH_MM_SS[_N][.3D.XXX].ext"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path


def dest_dir(base: Path, when: datetime) -> Path:
    return base / f"{when:%Y}" / f"{when:%m}" / f"{when:%d}"


def dest_filename(when: datetime, suffix: str, ext: str, counter: int = 0) -> str:
    """Le compteur est placé avant le suffixe 3D pour que les jetons Kodi restent intacts."""
    n = f"_{counter}" if counter else ""
    return f"{when:%H_%M_%S}{n}{suffix}{ext.lower()}"


def unique_dest(
    base: Path, when: datetime, suffix: str, ext: str, reserved: set[Path]
) -> tuple[Path, Path | None]:
    """Retourne (chemin libre, chemin initial occupé ou None).

    Le second élément n'est renseigné qu'en cas de collision : il permet plus tard de
    vérifier si le contenu est identique (auquel cas le fichier est ignoré).
    """
    folder = dest_dir(base, when)
    first = folder / dest_filename(when, suffix, ext)
    candidate, counter = first, 0
    while candidate in reserved or candidate.exists():
        counter += 1
        candidate = folder / dest_filename(when, suffix, ext, counter)
    return candidate, (first if counter else None)
