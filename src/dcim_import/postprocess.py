"""dcim-postprocess : améliore (appareils anciens) puis compresse les médias déjà importés.

  * toutes les photos  → AVIF (EXIF conservé) ;
  * toutes les vidéos  → WebM (VP9 + Opus) ;
  * les médias dont le profil porte `enhance = true` (ou --enhance-profile) subissent en plus les traitements de
    `enhance.py` avant compression ; les vidéos gardent leurs images (pas de déconvolution).

Le fichier d'arrivée remplace l'original ; la base SQLite garde l'identité d'origine (sha256) et reçoit le nouveau
chemin, la nouvelle taille et le nouveau hash, de sorte que l'importeur continue de reconnaître les fichiers de la carte.
Fais une sauvegarde avant (cp -a), les originaux sont supprimés après vérification du résultat.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Sequence

from . import __version__
from .db import DEFAULT_DB_PATH, Database
from .profiles import DEFAULT_CONFIG_PATH, ConfigError, load_config

PHOTO_EXT = {".jpg", ".jpeg", ".png"}
VIDEO_EXT = {".avi", ".mp4", ".m4v", ".mov", ".mkv", ".mts", ".m2ts", ".mpg", ".mpeg", ".3gp", ".wmv"}


class Bar:
    """Barre de progression d'un fichier (une ligne réécrite sur un terminal, une ligne par fichier sinon)."""

    def __init__(self, label: str, stream=None):
        self.label, self.stream = label, stream or sys.stderr
        self.tty = self.stream.isatty()
        self.t0 = time.monotonic()
        self.last = ""

    def update(self, fraction: float, step: str = "") -> None:
        if not self.tty:
            return
        f = min(max(fraction, 0.0), 1.0)
        width = shutil.get_terminal_size((100, 20)).columns
        bar = "█" * int(f * 24) + "░" * (24 - int(f * 24))
        name = self.label if len(self.label) <= 38 else "…" + self.label[-37:]
        line = f"{bar} {f * 100:3.0f} %  {name}  {step}"[: width - 1]
        self.stream.write("\r\033[K" + line)
        self.stream.flush()

    def done(self, text: str) -> None:
        dt = time.monotonic() - self.t0
        if self.tty:
            self.stream.write("\r\033[K")
        self.stream.write(f"{self.label}: {text} ({dt:.1f} s)\n")
        self.stream.flush()


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def target_for(path: Path, ext: str) -> Path:
    return path.with_suffix(ext)


def suffix_of(path: Path) -> str:
    """`.3D.HSBS` éventuel placé avant l'extension (convention Kodi)."""
    stem = path.stem.upper()
    for s in (".3D.HSBS", ".3D.HTAB", ".3D.FSBS", ".3D.FTAB", ".3D.SBS", ".3D.TAB"):
        if stem.endswith(s):
            return s
    return ""


# ------------------------------------------------------------------ photos

def convert_photo(src: Path, dst: Path, *, enhance: bool, quality: int, bar: Bar) -> None:
    import numpy as np
    from PIL import Image, ImageOps

    from . import enhance as E

    bar.update(0.0, "lecture")
    with Image.open(src) as im:
        im.load()
        icc = im.info.get("icc_profile")
        # l'orientation EXIF n'est pas honorée dans un AVIF : on l'applique aux pixels et on la retire des métadonnées
        upright = ImageOps.exif_transpose(im)
        exif = upright.getexif().tobytes() if len(upright.getexif()) else None
        rgb_im = upright.convert("RGB")
    if enhance:
        arr = np.asarray(rgb_im)
        recipe = E.Recipe()
        geometry = E.Geometry.from_suffix(suffix_of(src))
        params = E.estimate([arr], recipe)
        arr = E.apply_photo(arr, geometry, params, recipe, progress=lambda f, s: bar.update(0.05 + 0.8 * f, s))
        rgb_im = Image.fromarray(arr)
    bar.update(0.88, "encodage AVIF")
    kwargs = {"quality": quality, "speed": 6}
    if exif:
        kwargs["exif"] = exif
    if icc:
        kwargs["icc_profile"] = icc
    rgb_im.save(dst, "AVIF", **kwargs)
    bar.update(0.98, "vérification")
    with Image.open(dst) as check:
        check.load()
        if check.size != rgb_im.size:
            raise RuntimeError("dimensions AVIF inattendues")


# ------------------------------------------------------------------ vidéos

def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    st = data["streams"][0]
    return {"width": int(st["width"]), "height": int(st["height"]), "duration": float(data["format"].get("duration") or 0)}


def sample_frames(path: Path, info: dict, count: int = 8):
    import numpy as np

    scale_w = 960
    scale_h = max(2, round(info["height"] * scale_w / info["width"] / 2) * 2)
    frames = []
    for i in range(count):
        t = info["duration"] * (i + 0.5) / count
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
             "-vf", f"scale={scale_w}:{scale_h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True).stdout
        if len(raw) == scale_w * scale_h * 3:
            frames.append(np.frombuffer(raw, np.uint8).reshape(scale_h, scale_w, 3))
    return frames


def convert_video(src: Path, dst: Path, *, enhance: bool, crf: int, bar: Bar) -> None:
    from . import enhance as E

    info = probe(src)
    vf = []
    if enhance:
        bar.update(0.0, "analyse")
        frames = sample_frames(src, info)
        if frames:
            params = E.estimate(frames)
            vf = ["-vf", E.ffmpeg_filter(E.Geometry.from_suffix(suffix_of(src)), params)]
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a?",
           "-map_metadata", "0", *vf,
           "-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-row-mt", "1", "-cpu-used", "2",
           "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "128k",
           "-progress", "pipe:1", "-nostats", "-f", "webm", str(dst)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if line.startswith("out_time_us=") and info["duration"]:
            try:
                bar.update(int(line.split("=")[1]) / 1e6 / info["duration"], "encodage WebM")
            except ValueError:
                pass
    err = proc.stderr.read() if proc.stderr else ""
    if proc.wait() != 0:
        raise RuntimeError(err.strip() or "ffmpeg a échoué")
    out = probe(dst)
    if info["duration"] and abs(out["duration"] - info["duration"]) > max(1.0, info["duration"] * 0.02):
        raise RuntimeError(f"durée inattendue ({out['duration']:.1f} s au lieu de {info['duration']:.1f} s)")


# ------------------------------------------------------------------ commande

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dcim-postprocess",
        description="Améliore (appareils à profil « enhance ») et compresse les médias importés : photos → AVIF, vidéos → WebM.")
    p.add_argument("paths", nargs="*", type=Path, help="dossiers ou fichiers (défaut : dossiers photos et vidéos de la configuration)")
    p.add_argument("--dry-run", action="store_true", help="liste ce qui serait fait sans rien écrire")
    p.add_argument("--no-enhance", action="store_true", help="compresse seulement, sans aucune amélioration")
    p.add_argument("--enhance-profile", action="append", default=[], metavar="NOM",
                   help="améliore aussi les médias de ce profil (répétable), en plus de ceux marqués `enhance = true`")
    p.add_argument("--enhance-all", action="store_true", help="améliore tous les médias, quel que soit l'appareil")
    p.add_argument("--no-photos", action="store_true")
    p.add_argument("--no-videos", action="store_true")
    p.add_argument("--keep-originals", action="store_true",
                   help="garde les fichiers d'origine à côté (la base pointe quand même vers les nouveaux)")
    p.add_argument("--quality", type=int, help="qualité AVIF 0–100 (défaut : configuration, 60)")
    p.add_argument("--crf", type=int, help="CRF VP9 0–63 (défaut : configuration, 33)")
    p.add_argument("--config", type=Path, help=f"fichier de configuration (défaut : {DEFAULT_CONFIG_PATH})")
    p.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    p.add_argument("--version", action="version", version=f"dcim-postprocess {__version__}")
    return p


def collect(paths: Sequence[Path], want_photos: bool, want_videos: bool) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for root in paths:
        files = [root] if root.is_file() else sorted(q for q in root.rglob("*") if q.is_file())
        for f in files:
            ext = f.suffix.lower()
            if want_photos and ext in PHOTO_EXT:
                found.append(("photo", f))
            elif want_videos and ext in VIDEO_EXT:
                found.append(("video", f))
    return found


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"dcim-postprocess : {exc}", file=sys.stderr)
        return 2
    if not args.dry_run:
        missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
        try:
            import numpy  # noqa: F401
            import PIL  # noqa: F401
        except ImportError:
            print("dcim-postprocess : installez numpy et Pillow (pip install 'dcim-import[postprocess]')", file=sys.stderr)
            return 2
        if missing:
            print(f"dcim-postprocess : {', '.join(missing)} introuvable", file=sys.stderr)
            return 2
    quality = args.quality if args.quality is not None else cfg.avif_quality
    crf = args.crf if args.crf is not None else cfg.webm_crf
    paths = args.paths or [cfg.photos_dir, cfg.videos_dir]
    enhanced_profiles = {p.name for p in cfg.profiles if p.enhance} | set(args.enhance_profile)
    db = Database(args.db)
    todo = collect(paths, not args.no_photos, not args.no_videos)
    if not todo:
        print("Rien à convertir.")
        return 0
    ok = failed = skipped = 0
    saved = 0
    for n, (kind, src) in enumerate(todo, start=1):
        rec = db.find_by_dest(str(src))
        enhance = (not args.no_enhance) and (args.enhance_all or (rec is not None and rec.profile in enhanced_profiles))
        dst = target_for(src, ".avif" if kind == "photo" else ".webm")
        label = f"[{n}/{len(todo)}] {src.name}"
        tag = "amélioration + " if enhance else ""
        if dst.exists():
            print(f"{label}: ignoré ({dst.name} existe déjà)")
            skipped += 1
            continue
        if args.dry_run:
            print(f"{label}: {tag}{'AVIF' if kind == 'photo' else 'WebM'}" + ("" if rec else "  (hors base)"))
            continue
        bar = Bar(label)
        tmp = Path(tempfile.mkstemp(dir=src.parent, prefix=".pp-", suffix=dst.suffix)[1])
        try:
            if kind == "photo":
                convert_photo(src, tmp, enhance=enhance, quality=quality, bar=bar)
            else:
                convert_video(src, tmp, enhance=enhance, crf=crf, bar=bar)
            st = src.stat()
            shutil.copymode(src, tmp)
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            tmp.replace(dst)
            if rec is not None:
                db.update_dest(rec.sha256, str(dst), dst.stat().st_size, sha256_of(dst))
            if not args.keep_originals:
                src.unlink()
            saved += st.st_size - dst.stat().st_size
            ok += 1
            bar.done(f"{tag}{dst.suffix[1:].upper()} {st.st_size / 1e6:.1f} → {dst.stat().st_size / 1e6:.1f} Mo")
        except Exception as exc:  # noqa: BLE001 — on continue avec les fichiers suivants
            tmp.unlink(missing_ok=True)
            failed += 1
            bar.done(f"ÉCHEC ({exc})")
    if not args.dry_run:
        print(f"{ok} converti(s), {skipped} ignoré(s), {failed} échec(s) ; {saved / 1e6:.0f} Mo gagnés.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
