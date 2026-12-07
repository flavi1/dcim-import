"""Post-traitement externe puis compression d'un fichier copié (photo → AVIF, vidéo → MP4/H.264 ou WebM).

Chaîne appliquée à UN fichier, indépendamment de tout dossier ou de la base :
    fichier copié ──[commande du profil, facultative]──▶ .png / .nut ──[compression]──▶ .avif / .webm
La commande est un programme externe (voir sample-postprocess/) : il lit {in}, écrit {out}, c'est tout.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

from .profiles import Config, Profile

Progress = Callable[[float, str], None]


class ProcessError(Exception):
    pass


def final_ext(cfg: Config, kind: str, current_ext: str) -> str:
    """Extension du fichier une fois traité (celle d'origine si aucune compression n'est configurée)."""
    fmt = cfg.photo_format if kind == "photo" else cfg.video_format
    return {"avif": ".avif", "webm": ".webm", "mp4": ".mp4"}.get(fmt, current_ext.lower())


def command_for(profile: Profile | None, kind: str) -> str:
    if profile is None:
        return ""
    return profile.photo_postprocess if kind == "photo" else profile.video_postprocess


def needs_processing(cfg: Config, profile: Profile | None, kind: str) -> bool:
    fmt = cfg.photo_format if kind == "photo" else cfg.video_format
    return fmt != "none" or bool(command_for(profile, kind))


def check_tools(cfg: Config, profiles_and_kinds: list[tuple[Profile | None, str]]) -> list[str]:
    """Problèmes (programmes ou modules manquants) qui empêcheraient la chaîne de fonctionner."""
    problems: list[str] = []
    kinds = {k for _, k in profiles_and_kinds}
    if "photo" in kinds and cfg.photo_format == "avif":
        try:
            from PIL import features

            if not features.check("avif"):
                problems.append("Pillow est installé mais sans AVIF (Pillow ≥ 11.3 ou paquet python3-pil récent requis)")
        except ImportError:
            problems.append("module Pillow absent (sudo apt install python3-pil)")
    if "video" in kinds and cfg.video_format in ("webm", "mp4"):
        for tool in ("ffmpeg", "ffprobe"):
            if not shutil.which(tool):
                problems.append(f"{tool} introuvable (sudo apt install ffmpeg)")
        if shutil.which("ffmpeg") and cfg.video_format == "mp4":
            enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
            if "libx264" not in enc:
                problems.append("ffmpeg est installé sans l'encodeur libx264 (nécessaire pour video = \"mp4\")")
    seen: set[tuple[int, str]] = set()
    for profile, kind in profiles_and_kinds:
        if (id(profile), kind) in seen:
            continue
        seen.add((id(profile), kind))
        cmd = command_for(profile, kind)
        if cmd:
            head = shlex.split(cmd)[0]
            if not shutil.which(head):
                problems.append(f"commande « {head} » introuvable (profil « {profile.name} », {kind}s) : copiez-la dans ~/.local/bin")
    return problems


def run_command(template: str, src: Path, out: Path, suffix: str) -> None:
    args = [a.replace("{in}", str(src)).replace("{out}", str(out)).replace("{suffix}", suffix) for a in shlex.split(template)]
    try:
        done = subprocess.run(args, stdin=subprocess.DEVNULL)
    except OSError as exc:
        raise ProcessError(f"{args[0]} : {exc}") from exc
    if done.returncode != 0:
        raise ProcessError(f"{args[0]} a échoué (code {done.returncode})")
    if not out.is_file() or out.stat().st_size == 0:
        raise ProcessError(f"{args[0]} n'a rien produit")


def compress_photo(image: Path, out: Path, *, exif_from: Path, upright: bool, quality: int, progress: Progress) -> None:
    """AVIF depuis `image`. EXIF et profil ICC viennent de `exif_from` (le fichier copié) ; l'orientation EXIF,
    ignorée dans l'AVIF, est appliquée aux pixels (si `upright` est faux, le post-traitement l'a déjà fait)."""
    from PIL import Image, ImageOps

    progress(0.0, "lecture")
    with Image.open(exif_from) as meta_im:
        exif = meta_im.getexif()
        icc = meta_im.info.get("icc_profile")
    if 0x0112 in exif:
        exif[0x0112] = 1
    with Image.open(image) as im:
        im.load()
        pixels = ImageOps.exif_transpose(im) if upright else im
        pixels = pixels.convert("RGB")
    progress(0.3, "encodage AVIF")
    kwargs: dict = {"quality": quality, "speed": 6}
    if len(exif):
        kwargs["exif"] = exif.tobytes()
    if icc:
        kwargs["icc_profile"] = icc
    pixels.save(out, "AVIF", **kwargs)
    with Image.open(out) as check:
        check.load()
        if check.size != pixels.size:
            raise ProcessError("dimensions AVIF inattendues")
    progress(1.0, "")


def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    try:
        return float(json.loads(out.stdout)["format"].get("duration") or 0)
    except (ValueError, KeyError, json.JSONDecodeError):
        return 0.0


# Réglages VP9 essayés dans l'ordre : le premier qui fonctionne sert. Les suivants retirent les options que certaines
# versions de ffmpeg/libvpx refusent (« Could not open encoder » / « Invalid argument »).
VP9_SETTINGS = (
    ["-row-mt", "1", "-tile-columns", "2", "-cpu-used", "2"],  # 4 colonnes de tuiles : décodage réparti sur les cœurs
    ["-tile-columns", "2", "-cpu-used", "4"],
    [],
)


def _encode_webm(video: Path, out: Path, crf: int, extra: list[str], metadata: bool, total: float,
                 progress: Progress, piped: bool = False):
    """`piped` : un premier ffmpeg décode en flux brut (NUT) vers le second, qui encode. Contourne
    les échecs du graphe de filtres observés avec ffmpeg 8 sur certains fichiers intermédiaires."""
    meta = ["-map_metadata", "0"] if metadata else ["-map_metadata", "-1"]
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", "pipe:0" if piped else str(video),
           "-map", "0:v:0", "-map", "0:a?", *meta,
           "-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", *extra, "-pix_fmt", "yuv420p",
           "-c:a", "libopus", "-b:a", "128k", "-progress", "pipe:1", "-nostats", "-f", "webm", str(out)]
    errfile = tempfile.TemporaryFile("w+")
    dec = None
    if piped:
        dec = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-map", "0:v:0", "-map", "0:a?",
                                "-map_metadata", "0", "-c:v", "rawvideo", "-c:a", "pcm_s16le", "-f", "nut", "pipe:1"],
                               stdout=subprocess.PIPE, stderr=errfile)
        cmd = ["(décodage en flux brut) |", *cmd]
    proc = subprocess.Popen(cmd[1:] if piped else cmd, stdin=dec.stdout if dec else None,
                            stdout=subprocess.PIPE, stderr=errfile, text=True)
    if dec:
        assert dec.stdout is not None
        dec.stdout.close()
    assert proc.stdout is not None
    for line in proc.stdout:
        if line.startswith("out_time_us=") and total:
            try:
                progress(int(line.split("=")[1]) / 1e6 / total, "encodage WebM")
            except ValueError:
                pass
    code = proc.wait()
    if dec:
        dcode = dec.wait()
        code = code or dcode
    errfile.seek(0)
    err = errfile.read().strip()
    errfile.close()
    return code, err, cmd


def _encode_mp4(video: Path, out: Path, crf: int, metadata: bool, total: float, progress: Progress):
    """H.264 High, niveau 4.1, 4:2:0 8 bits + AAC : profil que décodent les puces graphiques depuis ~2011."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(video), "-map", "0:v:0", "-map", "0:a?",
           *(["-map_metadata", "0"] if metadata else ["-map_metadata", "-1"]),
           "-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-profile:v", "high", "-level:v", "4.1",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
           "-progress", "pipe:1", "-nostats", "-f", "mp4", str(out)]
    errfile = tempfile.TemporaryFile("w+")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errfile, text=True)
    assert proc.stdout is not None
    for line in proc.stdout:
        if line.startswith("out_time_us=") and total:
            try:
                progress(int(line.split("=")[1]) / 1e6 / total, "encodage MP4")
            except ValueError:
                pass
    code = proc.wait()
    errfile.seek(0)
    err = errfile.read().strip()
    errfile.close()
    return code, err, cmd


def compress_video(video: Path, out: Path, *, crf: int, progress: Progress, fmt: str = "webm") -> None:
    total = _duration(video)
    if fmt == "mp4":
        failures: list[str] = []
        for metadata in (True, False):
            out.unlink(missing_ok=True)
            code, err, cmd = _encode_mp4(video, out, crf, metadata, total, progress)
            if code == 0 and out.is_file() and out.stat().st_size > 0:
                got = _duration(out)
                if total and abs(got - total) > max(1.0, total * 0.02):
                    raise ProcessError(f"durée inattendue après compression ({got:.1f} s au lieu de {total:.1f} s)")
                return
            failures.append(f"{' '.join(cmd)}\n{err}")
        out.unlink(missing_ok=True)
        raise ProcessError("ffmpeg a échoué (H.264)\n" + failures[-1])
    failures = []
    s0, s1, s2 = VP9_SETTINGS
    # (réglages, métadonnées, flux brut) : du plus rapide au dernier recours
    attempts = [(s0, True, False), (s0, True, True), (s1, True, False), (s1, True, True),
                (s2, True, False), (s2, False, False), (s2, False, True)]
    for extra, metadata, piped in attempts:
        out.unlink(missing_ok=True)
        code, err, cmd = _encode_webm(video, out, crf, extra, metadata, total, progress, piped)
        if code == 0 and out.is_file() and out.stat().st_size > 0:
            got = _duration(out)
            if total and abs(got - total) > max(1.0, total * 0.02):
                raise ProcessError(f"durée inattendue après compression ({got:.1f} s au lieu de {total:.1f} s)")
            return
        failures.append(f"{' '.join(cmd)}\n{err}")
    out.unlink(missing_ok=True)
    version = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[:1]
    raise ProcessError("ffmpeg a échoué avec tous les réglages VP9 (" + (version[0] if version else "version inconnue")
                       + ")\nDernière tentative :\n" + failures[-1])


def transform(kind: str, src: Path, out: Path, *, cfg: Config, profile: Profile | None, suffix: str,
              progress: Progress = lambda f, s: None) -> None:
    """`src` (format d'origine) → `out` (format final). Lève ProcessError ; `out` n'existe pas en cas d'échec."""
    command = command_for(profile, kind)
    fmt = cfg.photo_format if kind == "photo" else cfg.video_format
    if fmt == "none":
        raise ProcessError("aucune compression configurée")
    work = Path(tempfile.mkdtemp(prefix=".dcim-", dir=out.parent))
    try:
        step, upright = src, True
        if command:
            progress(0.0, "post-traitement")
            step = work / ("step.png" if kind == "photo" else "step.nut")
            run_command(command, src, step, suffix)
            upright = False
        scaled: Progress = lambda f, s: progress((0.1 if command else 0.0) + f * (0.9 if command else 1.0), s)
        if kind == "photo":
            compress_photo(step, out, exif_from=src, upright=upright, quality=cfg.photo_quality, progress=scaled)
        else:
            compress_video(step, out, crf=cfg.video_crf, progress=scaled, fmt=cfg.video_format)
    except Exception:
        out.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


class Bar:
    """Barre de progression d'un fichier sur stderr (une ligne réécrite, terminal seulement)."""

    def __init__(self, label: str):
        self.label, self.tty, self.t0 = label, sys.stderr.isatty(), time.monotonic()

    def __call__(self, fraction: float, step: str = "") -> None:
        if not self.tty:
            return
        f = min(max(fraction, 0.0), 1.0)
        width = shutil.get_terminal_size((100, 20)).columns
        name = self.label if len(self.label) <= 34 else "…" + self.label[-33:]
        line = f"{'█' * int(f * 24)}{'░' * (24 - int(f * 24))} {f * 100:3.0f} %  {name}  {step}"
        sys.stderr.write("\r\033[K" + line[: width - 1])
        sys.stderr.flush()

    def clear(self) -> None:
        if self.tty:
            sys.stderr.write("\r\033[K")
            sys.stderr.flush()
