"""Configuration TOML, profils d'appareils et décision du suffixe 3D.

Précédence du suffixe 3D, pour chaque fichier :
  1. indication propre au fichier (métadonnées vidéo, puis jeton dans le nom) ;
  2. suffixe du profil de l'appareil ;
  3. aucun suffixe (2D).
En cas de désaccord entre le fichier et le profil, le fichier l'emporte (avertissement).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("~/.config/dcim-import/config.toml").expanduser()

DEFAULT_CONFIG = """\
# Configuration de dcim-import (TOML)

[paths]
photos = "~/Images/Photos"
videos = "~/Videos"

[compression]
# Appliquée à TOUS les fichiers, après l'éventuel post-traitement du profil.
photo = "avif"        # "avif" (nécessite Pillow) ou "none"
photo_quality = 60    # 0–100
video = "mp4"         # "mp4" (H.264 + AAC : décodage matériel sur presque tous les ordinateurs), "webm" (VP9 + Opus : décodé
                      # par le processeur seul sur un vieux portable) ou "none". Nécessite ffmpeg.
# video_crf : qualité, plus petit = meilleure qualité mais fichier plus gros. mp4 : 0–51, défaut 32 (capteur bruité ;
# 28 = 2× plus gros). webm : 0–63, défaut 45.

[clock]
# Si le fichier le plus récent de la carte a plus de N jours (ou est dans le futur),
# le programme demande sa vraie date et en déduit un décalage appliqué à toute la session.
stale_days = 90

# `photo_postprocess` / `video_postprocess` (facultatifs) : commande lancée sur CHAQUE fichier de l'appareil,
# {in} = fichier copié, {out} = fichier à produire (.png pour une photo, .nut pour une vidéo), {suffix} = ex. .3D.HSBS.
# Le script ne connaît ni dossier ni base (voir sample-postprocess/enhance-media). Exige une compression.
#
# Un profil associe un appareil à un suffixe 3D (convention Kodi/Emby) :
#   ".3D.HSBS" (side-by-side demi-résolution)   ".3D.HTAB" (top-and-bottom demi-résolution)
#   ".3D.FSBS" / ".3D.FTAB" (pleine résolution)
# Sans `suffix` : appareil 2D. Dans un bloc [[profile.match]], toutes les clés doivent
# correspondre (ET) ; plusieurs blocs = alternatives (OU). Jokers acceptés (*, ?).
# Clés : usb_id, usb_vendor, usb_product, exif_make, exif_model, exif_software.

[[profile]]
name = "Caméra 3D DVC (Ambarella)"
suffix = ".3D.HSBS"
photo_postprocess = "enhance-media --suffix={suffix} {in} {out}"

  [[profile.match]]          # branchée en USB (les deux unités : carte et mémoire interne)
  usb_id = "0d64:5566"

  [[profile.match]]          # photo lue depuis un lecteur de cartes
  exif_make = "DVC"
  exif_software = "DVX5F9*"
"""

MATCH_KEYS = {"usb_id", "usb_vendor", "usb_product", "exif_make", "exif_model", "exif_software"}
_SUFFIX_RE = re.compile(r"^\.3D\.[HF]?(SBS|TAB)$", re.IGNORECASE)


@dataclass
class Profile:
    name: str
    suffix: str = ""
    matches: list[dict[str, str]] = field(default_factory=list)
    photo_postprocess: str = ""  # commande appliquée à chaque photo de cet appareil ({in} {out} {suffix})
    video_postprocess: str = ""


@dataclass
class Config:
    photos_dir: Path
    videos_dir: Path
    stale_days: int = 90
    photo_format: str = "none"   # compression finale : "avif" | "none"
    photo_quality: int = 60
    video_format: str = "none"   # "mp4" | "webm" | "none"
    video_crf: int = 32
    profiles: list[Profile] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class ConfigError(Exception):
    pass


def parse_config(text: str) -> Config:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"configuration TOML invalide : {exc}") from exc
    paths = data.get("paths", {})
    cfg = Config(
        photos_dir=Path(paths.get("photos", "~/Images/Photos")).expanduser(),
        videos_dir=Path(paths.get("videos", "~/Videos")).expanduser(),
        stale_days=int(data.get("clock", {}).get("stale_days", 90)),
        photo_format=str(data.get("compression", {}).get("photo", "none")).lower(),
        photo_quality=int(data.get("compression", {}).get("photo_quality", 60)),
        video_format=str(data.get("compression", {}).get("video", "none")).lower(),
        video_crf=int(data.get("compression", {}).get("video_crf", -1)),
    )
    for key, allowed in (("photo_format", ("avif", "none")), ("video_format", ("mp4", "webm", "none"))):
        if getattr(cfg, key) not in allowed:
            raise ConfigError(f"[compression] {key[:5]} : « {getattr(cfg, key)} » inconnu (attendu : {' ou '.join(allowed)})")
    if cfg.video_crf < 0:  # absent : défaut propre au format
        cfg.video_crf = 45 if cfg.video_format == "webm" else 32
    if cfg.video_format == "mp4" and not 0 <= cfg.video_crf <= 40:
        raise ConfigError(f"[compression] video_crf = {cfg.video_crf} : pour mp4 (H.264) attendu entre 0 et 40, "
                          "typiquement 28–34 (la valeur 45 était celle du WebM) ; supprimez la ligne pour le défaut")
    if cfg.video_format == "webm" and not 0 <= cfg.video_crf <= 63:
        raise ConfigError(f"[compression] video_crf = {cfg.video_crf} : pour webm attendu entre 0 et 63")
    for i, raw in enumerate(data.get("profile", []), start=1):
        name = str(raw.get("name", f"profil {i}"))
        suffix = str(raw.get("suffix", ""))
        if suffix and not _SUFFIX_RE.match(suffix):
            cfg.warnings.append(
                f"profil « {name} » : suffixe « {suffix} » hors convention Kodi "
                "(attendu : .3D.HSBS, .3D.HTAB, .3D.FSBS, .3D.FTAB)"
            )
        blocks: list[dict[str, str]] = []
        for block in raw.get("match", []):
            unknown = set(block) - MATCH_KEYS
            if unknown:
                cfg.warnings.append(
                    f"profil « {name} » : clé(s) inconnue(s) {sorted(unknown)} — bloc ignoré"
                )
                continue
            if block:
                blocks.append({k: str(v) for k, v in block.items()})
        if not blocks:
            cfg.warnings.append(f"profil « {name} » : aucun critère de correspondance, il ne sera jamais utilisé")
        pp, vp = str(raw.get("photo_postprocess", "")), str(raw.get("video_postprocess", ""))
        cfg.profiles.append(Profile(name, suffix, blocks, pp, vp))
    for profile in cfg.profiles:
        if profile.photo_postprocess and cfg.photo_format == "none":
            raise ConfigError(f"profil « {profile.name} » : photo_postprocess exige [compression] photo = \"avif\"")
        if profile.video_postprocess and cfg.video_format == "none":
            raise ConfigError(f"profil « {profile.name} » : video_postprocess exige une compression vidéo (mp4 ou webm)")
    return cfg


def load_config(path: Path | None = None) -> Config:
    """`path` explicite : doit exister. Sinon : fichier par défaut, ou configuration intégrée."""
    if path is not None:
        try:
            return parse_config(Path(path).read_text())
        except OSError as exc:
            raise ConfigError(f"configuration illisible : {exc}") from exc
    if DEFAULT_CONFIG_PATH.is_file():
        return parse_config(DEFAULT_CONFIG_PATH.read_text())
    return parse_config(DEFAULT_CONFIG)


def match_profile(profiles: list[Profile], facts: dict[str, str]) -> Profile | None:
    """`facts` : usb_id, usb_vendor, usb_product, exif_make, exif_model, exif_software (si connus)."""
    lowered = {k: v.lower() for k, v in facts.items() if v}
    for profile in profiles:
        for block in profile.matches:
            if all(k in lowered and fnmatchcase(lowered[k], v.lower()) for k, v in block.items()):
                return profile
    return None


_TOKEN_3D = re.compile(r"(?i)(?<![a-z0-9])3d(?![a-z0-9])")
_TOKEN_MODE = re.compile(r"(?i)(?<![a-z0-9])([hf]?)(sbs|tab)(?![a-z0-9])")


def suffix_from_name(filename: str) -> str | None:
    """Détecte un jeton 3D dans un nom de fichier, façon Kodi (« 3D » + SBS/TAB)."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    if not _TOKEN_3D.search(stem):
        return None
    mode = _TOKEN_MODE.search(stem)
    if not mode:
        return None
    return f".3D.{mode.group(1).upper()}{mode.group(2).upper()}"


@dataclass(frozen=True)
class StereoDecision:
    suffix: str
    source: str  # "fichier" | "profil" | "aucun"
    profile: str | None = None
    conflict: str | None = None


def decide_stereo(profile: Profile | None, meta_suffix: str | None, name_suffix: str | None) -> StereoDecision:
    own = meta_suffix or name_suffix
    pname = profile.name if profile else None
    if own:
        conflict = None
        if profile is not None and profile.suffix.upper() != own.upper():
            conflict = (
                f"le fichier indique « {own} » mais le profil « {profile.name} » "
                f"prévoit « {profile.suffix or '2D'} » : l'indication du fichier est retenue"
            )
        return StereoDecision(own, "fichier", pname, conflict)
    if profile is not None:
        return StereoDecision(profile.suffix, "profil", pname)
    return StereoDecision("", "aucun")


def toml_snippet(facts: dict[str, str]) -> str:
    """Bloc de profil prêt à coller pour un appareil inconnu."""
    lines = ["[[profile]]", 'name = "Mon appareil"', 'suffix = ".3D.HSBS"   # à adapter, ou supprimer pour de la 2D']
    if facts.get("usb_id"):
        lines += ["", "  [[profile.match]]", f'  usb_id = "{facts["usb_id"]}"']
    exif = [(k, facts[k]) for k in ("exif_make", "exif_model", "exif_software") if facts.get(k)]
    if exif:
        lines += ["", "  [[profile.match]]"] + [f'  {k} = "{v}"' for k, v in exif]
    return "\n".join(lines)
