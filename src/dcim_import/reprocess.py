"""Applique la chaîne (post-traitement du profil + compression) aux fichiers DÉJÀ importés, récursivement.

Même chaîne que pour un import (`process.transform`) ; le profil vient de la base (chemin du fichier), à défaut du suffixe
3D du nom (`….3D.HSBS.jpg` → profil qui porte ce suffixe), à défaut le fichier est seulement compressé.
Le nouveau fichier remplace l'ancien après vérification ; la base garde l'identité d'origine (sha256) et reçoit le
nouveau chemin, la nouvelle taille et le nouveau hash.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Sequence

from .db import Database
from .process import Bar, ProcessError, check_tools, final_ext, needs_processing, transform
from .profiles import Config, Profile

PHOTO_EXT = {".jpg", ".jpeg", ".png"}
VIDEO_EXT = {".avi", ".mp4", ".m4v", ".mov", ".mkv", ".mts", ".m2ts", ".mpg", ".mpeg", ".3gp", ".wmv"}
_SUFFIX = re.compile(r"(\.3D\.[HF]?(?:SBS|TAB))\.[^.]+$", re.IGNORECASE)


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def collect(paths: Sequence[Path]) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for root in paths:
        files = [root] if root.is_file() else sorted(q for q in root.rglob("*") if q.is_file() and not q.name.startswith("."))
        for f in files:
            ext = f.suffix.lower()
            if ext in PHOTO_EXT:
                found.append(("photo", f))
            elif ext in VIDEO_EXT:
                found.append(("video", f))
    return found


def profile_for(cfg: Config, db: Database, path: Path):
    """(profil, enregistrement de la base ou None, suffixe 3D)."""
    rec = db.find_by_dest(str(path))
    m = _SUFFIX.search(path.name)
    suffix = m.group(1).upper() if m else ""
    profile: Profile | None = None
    if rec is not None:
        profile = next((p for p in cfg.profiles if p.name == rec.profile), None)
        suffix = rec.suffix or suffix
    if profile is None and suffix:
        profile = next((p for p in cfg.profiles if p.suffix.upper() == suffix), None)
    return profile, rec, suffix


def reprocess(cfg: Config, db: Database, paths: Sequence[Path], *, dry_run: bool = False, keep_originals: bool = False,
              out: Callable[[str], None] = print) -> int:
    todo = [(k, p) for k, p in collect(paths) if final_ext(cfg, k, p.suffix) != p.suffix.lower()]
    if not todo:
        out("Rien à traiter (fichiers déjà au format final, ou aucune photo/vidéo trouvée).")
        return 0
    plan = [(k, p, *profile_for(cfg, db, p)) for k, p in todo]
    problems = check_tools(cfg, [(prof, k) for k, _, prof, _, _ in plan if needs_processing(cfg, prof, k)])
    if problems:
        for problem in problems:
            out(f"Impossible de traiter les fichiers : {problem}")
        return 2
    ok = failed = skipped = 0
    for n, (kind, src, profile, rec, suffix) in enumerate(plan, start=1):
        dst = src.with_suffix(final_ext(cfg, kind, src.suffix))
        label = f"[{n}/{len(plan)}] {src.name}"
        steps = ("post-traitement + " if (profile and (profile.photo_postprocess if kind == "photo" else profile.video_postprocess)) else "") \
            + dst.suffix[1:].upper()
        if dst.exists():
            out(f"{label} : ignoré ({dst.name} existe déjà)")
            skipped += 1
            continue
        if dry_run:
            out(f"{label} : {steps}" + ("" if rec else "  (hors base)") + (f"  [profil : {profile.name}]" if profile else ""))
            continue
        tmp = dst.with_name(dst.name + ".part")
        bar = Bar(src.name)
        try:
            transform(kind, src, tmp, cfg=cfg, profile=profile, suffix=suffix, progress=bar)
            st = src.stat()
            os.chmod(tmp, st.st_mode & 0o777)
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(tmp, dst)
            if rec is not None:
                db.update_dest(rec.sha256, str(dst), dst.stat().st_size, _sha(dst))
            if not keep_originals:
                src.unlink()
            bar.clear()
            out(f"{label} : {steps}, {st.st_size / 1e6:.1f} → {dst.stat().st_size / 1e6:.1f} Mo")
            ok += 1
        except (ProcessError, OSError) as exc:
            bar.clear()
            tmp.unlink(missing_ok=True)
            out(f"{label} : ÉCHEC ({exc})")
            failed += 1
    if not dry_run:
        out(f"{ok} traité(s), {skipped} ignoré(s), {failed} échec(s).")
    return 1 if failed else 0
