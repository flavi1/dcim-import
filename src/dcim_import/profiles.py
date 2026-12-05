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

[clock]
# Si le fichier le plus récent de la carte a plus de N jours (ou est dans le futur),
# le programme demande sa vraie date et en déduit un décalage appliqué à toute la session.
stale_days = 90

# Un profil associe un appareil à un suffixe 3D (convention Kodi/Emby) :
#   ".3D.HSBS" (side-by-side demi-résolution)   ".3D.HTAB" (top-and-bottom demi-résolution)
#   ".3D.FSBS" / ".3D.FTAB" (pleine résolution)
# Sans `suffix` : appareil 2D. Dans un bloc [[profile.match]], toutes les clés doivent
# correspondre (ET) ; plusieurs blocs = alternatives (OU). Jokers acceptés (*, ?).
# [postprocess]
# avif_quality = 60   # 0–100 (dcim-postprocess)
# webm_crf = 33       # 0–63, plus petit = meilleure qualité
#
# Clés : usb_id, usb_vendor, usb_product, exif_make, exif_model, exif_software.

[[profile]]
name = "Caméra 3D DVC (Ambarella)"
suffix = ".3D.HSBS"
enhance = true               # dcim-postprocess : niveaux, saturation, désembuage, netteté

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
    enhance: bool = False  # dcim-postprocess : niveaux, saturation, désembuage, netteté pour cet appareil


@dataclass
class Config:
    photos_dir: Path
    videos_dir: Path
    stale_days: int = 90
    avif_quality: int = 60
    webm_crf: int = 33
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
        avif_quality=int(data.get("postprocess", {}).get("avif_quality", 60)),
        webm_crf=int(data.get("postprocess", {}).get("webm_crf", 33)),
    )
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
        cfg.profiles.append(Profile(name, suffix, blocks, bool(raw.get("enhance", False))))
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
