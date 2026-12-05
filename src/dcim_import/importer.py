"""Cœur de l'import : analyse, planification, copie vérifiée, suppression sûre."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import clock
from .db import Database, Record
from .devices import Volume
from .meta import Meta, read_meta, shift_dates
from .naming import unique_dest
from .process import Bar, ProcessError, check_tools, final_ext, needs_processing, transform
from .profiles import (
    Config,
    Profile,
    StereoDecision,
    decide_stereo,
    match_profile,
    suffix_from_name,
    toml_snippet,
)
from .scan import Candidate, scan_volume

CHUNK = 1024 * 1024
SPACE_MARGIN = 50 * 1024 * 1024
log = logging.getLogger("dcim_import")


@dataclass
class IO:
    out: Callable[[str], None] = print
    ask: Callable[[str], str] = input


@dataclass
class Options:
    dry_run: bool = False
    no_delete: bool = False
    assume_yes: bool = False
    use_ffprobe: bool = True
    now: datetime | None = None
    since: datetime | None = None  # ignore les fichiers dont la date (corrigée) est antérieure


@dataclass
class Item:
    cand: Candidate
    meta: Meta
    facts: dict[str, str]
    profile: Profile | None
    decision: StereoDecision
    status: str = "new"  # new | known | copied | duplicate | error
    record: Record | None = None
    final: datetime | None = None
    dest: Path | None = None
    collided_with: Path | None = None
    sha256: str | None = None
    error: str | None = None
    unpatched: bool = False  # dates internes non modifiables (format sans champ de date)


def human_size(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n:.0f} {unit}" if unit == "o" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} Go"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def copy_with_hash(src: Path, part: Path) -> str:
    """Copie `src` vers `part` en calculant le SHA-256 de la source au passage."""
    h = hashlib.sha256()
    with open(src, "rb") as fi, open(part, "wb") as fo:
        while chunk := fi.read(CHUNK):
            h.update(chunk)
            fo.write(chunk)
        fo.flush()
        os.fsync(fo.fileno())
    return h.hexdigest()


# --------------------------------------------------------------------------- analyse


def facts_for(volume: Volume, meta: Meta) -> dict[str, str]:
    facts: dict[str, str] = {}
    if volume.usb:
        facts["usb_id"] = volume.usb.usb_id
        if volume.usb.manufacturer:
            facts["usb_vendor"] = volume.usb.manufacturer
        if volume.usb.product:
            facts["usb_product"] = volume.usb.product
    for key in ("make", "model", "software"):
        value = getattr(meta, key)
        if value:
            facts[f"exif_{key}"] = value
    return facts


def build_items(
    volumes: list[Volume], cfg: Config, db: Database, opts: Options
) -> tuple[list[Item], dict[str, list[Path]]]:
    items: list[Item] = []
    ignored: dict[str, list[Path]] = {}
    for vol in volumes:
        cands, skipped = scan_volume(vol)
        ignored[vol.label] = skipped
        for cand in cands:
            meta = read_meta(cand.path, cand.kind, cand.mtime_ns, use_ffprobe=opts.use_ffprobe)
            facts = facts_for(vol, meta)
            profile = match_profile(cfg.profiles, facts)
            decision = decide_stereo(profile, meta.stereo_suffix, suffix_from_name(cand.name))
            item = Item(cand, meta, facts, profile, decision)
            rec = db.find_quick(cand.name, cand.size, cand.mtime_ns)
            if rec is not None:
                dest = Path(rec.dest_path)
                if dest.is_file() and dest.stat().st_size == rec.dest_size:
                    item.status, item.record = "known", rec
            items.append(item)
    return items, ignored


# --------------------------------------------------------------------------- planification


def plan_destinations(items: list[Item], cfg: Config) -> None:
    reserved: set[Path] = set()
    for item in sorted((i for i in items if i.status == "new"), key=lambda i: (i.final, str(i.cand.path))):
        base = cfg.photos_dir if item.cand.kind == "photo" else cfg.videos_dir
        item.dest, item.collided_with = unique_dest(
            base, item.final, item.decision.suffix, final_ext(cfg, item.cand.kind, item.cand.path.suffix), reserved
        )
        reserved.add(item.dest)


def _nearest_existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def check_space(items: list[Item], cfg: Config) -> str | None:
    """Retourne un message d'erreur si l'espace disque est insuffisant."""
    need: dict[int, tuple[int, Path]] = {}
    for item in items:
        if item.status != "new" or item.dest is None:
            continue
        anchor = _nearest_existing(item.dest.parent)
        dev = os.stat(anchor).st_dev
        total, _ = need.get(dev, (0, anchor))
        need[dev] = (total + item.cand.size, anchor)
    for total, anchor in need.values():
        free = shutil.disk_usage(anchor).free
        if total + SPACE_MARGIN > free:
            return (
                f"Espace insuffisant sous {anchor} : {human_size(total)} à copier, "
                f"{human_size(free)} disponibles."
            )
    return None


# --------------------------------------------------------------------------- copie


def _find_identical(item: Item, sha: str) -> Path | None:
    dest = item.dest
    when = item.final
    pattern = re.compile(
        rf"^{when:%H_%M_%S}(_\d+)?{re.escape(item.decision.suffix + dest.suffix)}$"
    )
    for sibling in dest.parent.iterdir():
        if pattern.match(sibling.name) and sibling.is_file() and sibling.stat().st_size == item.cand.size:
            if sha256_file(sibling) == sha:
                return sibling
    return None


def copy_item(item: Item, db: Database, delta: timedelta, cfg: Config | None = None) -> None:
    cand, dest = item.cand, item.dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    out_part = dest.with_name(dest.name + ".part")
    processing = cfg is not None and needs_processing(cfg, item.profile, cand.kind)
    # avec traitement : copie de travail à l'extension d'origine (les outils s'y fient), le résultat va dans out_part
    part = dest.with_name(f".{dest.stem}.work{cand.path.suffix.lower()}") if processing else out_part
    try:
        sha = copy_with_hash(cand.path, part)
        if sha256_file(part) != sha:
            raise OSError("la copie ne correspond pas à la source (vérification SHA-256)")
        st = cand.path.stat()
        if st.st_size != cand.size or st.st_mtime_ns != cand.mtime_ns:
            raise OSError("le fichier source a changé pendant la copie")
        item.sha256 = sha

        known = db.find_by_hash(sha)
        if known and Path(known.dest_path).is_file() and Path(known.dest_path).stat().st_size == known.dest_size:
            part.unlink()
            item.status, item.record = "duplicate", known
            return
        if item.collided_with is not None:
            twin = _find_identical(item, sha)
            if twin is not None:
                part.unlink()
                rec = _record(item, sha, delta, twin, twin.stat().st_size, sha)
                db.record(rec)
                item.status, item.record = "duplicate", rec
                return

        if delta:
            if shift_dates(part, item.meta, delta) == 0:
                item.unpatched = True
            ts = item.final.timestamp()
            os.utime(part, (ts, ts))
            dest_sha = sha256_file(part)
        else:
            os.utime(part, ns=(cand.mtime_ns, cand.mtime_ns))
            dest_sha = sha
        if processing:
            bar = Bar(dest.name)
            try:
                transform(cand.kind, part, out_part, cfg=cfg, profile=item.profile, suffix=item.decision.suffix, progress=bar)
            finally:
                bar.clear()
            os.utime(out_part, ns=(os.stat(part).st_mtime_ns,) * 2)
            part.unlink()
            part = out_part
            dest_sha = sha256_file(out_part)
        if dest.exists():
            raise FileExistsError(f"{dest} existe déjà")
        size = part.stat().st_size
        os.replace(part, dest)
        rec = _record(item, sha, delta, dest, size, dest_sha)
        db.record(rec)
        item.status, item.record = "copied", rec
    except Exception as exc:  # une erreur sur un fichier ne doit pas arrêter les autres
        item.status, item.error = "error", str(exc)
        log.error("échec de copie %s : %s", cand.path, exc)
        for leftover in {part, out_part}:
            try:
                leftover.unlink()
            except OSError:
                pass


def _record(item: Item, sha: str, delta: timedelta, dest: Path, size: int, dest_sha: str) -> Record:
    return Record(
        sha256=sha, size=item.cand.size, src_name=item.cand.name, src_mtime_ns=item.cand.mtime_ns,
        kind=item.cand.kind, src_date=item.meta.capture, delta_seconds=int(delta.total_seconds()),
        final_date=item.final, suffix=item.decision.suffix,
        profile=item.decision.profile, dest_path=str(dest), dest_size=size, dest_sha256=dest_sha,
    )


# --------------------------------------------------------------------------- suppression


def verify_deletable(item: Item, db: Database) -> str | None:
    """None si la suppression de la source est sûre, sinon la raison du refus."""
    if item.status not in ("copied", "duplicate", "known"):
        return "non copié"
    try:
        st = item.cand.path.stat()
    except OSError:
        return "source illisible"
    if st.st_size != item.cand.size or st.st_mtime_ns != item.cand.mtime_ns:
        return "modifié depuis l'analyse"
    rec = item.record or (db.find_by_hash(item.sha256) if item.sha256 else None)
    if rec is None:
        return "absent du journal"
    dest = Path(rec.dest_path)
    if not dest.is_file() or dest.stat().st_size != rec.dest_size:
        return "copie introuvable"
    try:
        sha = item.sha256 or sha256_file(item.cand.path)
    except OSError:
        return "source illisible"
    if sha != rec.sha256:
        return "contenu différent du journal"
    return None


# --------------------------------------------------------------------------- orchestration


def _log_unknown_devices(items: list[Item]) -> None:
    seen: set[tuple] = set()
    for item in items:
        if item.decision.source == "aucun" and item.status == "copied":
            key = tuple(sorted(item.facts.items()))
            if key not in seen:
                seen.add(key)
                if item.facts:
                    log.info("Appareil sans profil, copié en 2D. Bloc de configuration possible :\n%s",
                             toml_snippet(item.facts))
                else:
                    log.info("Fichier copié en 2D (%s) : aucun identifiant exploitable "
                             "(carte lue sans lien USB et fichier sans EXIF).", item.cand.name)


def run_import(cfg: Config, db: Database, volumes: list[Volume], opts: Options, io: IO) -> int:
    out = io.out
    now = (opts.now or datetime.now()).replace(microsecond=0)
    for warning in cfg.warnings:
        out(f"Avertissement (configuration) : {warning}")
    if not volumes:
        out("Aucune carte avec un dossier DCIM trouvée (/media/$USER, /run/media/$USER, "
            "téléphones MTP montés par gvfs).")
        out("Téléphone Android : déverrouillez-le, choisissez « Transfert de fichiers » dans la "
            "notification USB, puis ouvrez-le une fois dans le gestionnaire de fichiers "
            "(ou : gio mount -li).")
        return 0

    items, ignored = build_items(volumes, cfg, db, opts)
    for vol in volumes:
        mine = [i for i in items if i.cand.volume is vol]
        usb = f" (USB {vol.usb.usb_id})" if vol.usb else ""
        out(
            f"{vol.label}{usb} : {sum(i.cand.kind == 'photo' for i in mine)} photo(s), "
            f"{sum(i.cand.kind == 'video' for i in mine)} vidéo(s), "
            f"{len(ignored[vol.label])} autre(s) fichier(s) ignoré(s)."
        )
    new = [i for i in items if i.status == "new"]
    known = [i for i in items if i.status == "known"]
    if known:
        out(f"{len(known)} fichier(s) déjà importés (reconnus dans le journal).")

    delta = timedelta(0)
    if new:
        newest = max(new, key=lambda i: i.meta.capture)
        if clock.is_suspect(newest.meta.capture, now, cfg.stale_days):
            if opts.assume_yes:
                out("Horloge de l'appareil suspecte, mais --yes est actif : dates conservées.")
            else:
                delta = clock.ask_delta(
                    newest.cand.name, newest.meta.capture, now, cfg.stale_days, io.ask, out
                )
    for item in items:
        item.final = item.meta.capture + delta

    if opts.since:
        older = [i for i in items if i.final < opts.since]
        if older:
            items = [i for i in items if i.final >= opts.since]
            new = [i for i in items if i.status == "new"]
            known = [i for i in items if i.status == "known"]
            out(f"--since {opts.since:%Y-%m-%d %H:%M:%S} : {len(older)} fichier(s) antérieur(s) "
                "ignoré(s) (ni copiés ni supprimés).")

    plan_destinations(items, cfg)
    for item in new:
        if item.decision.conflict:
            out(f"Avertissement {item.cand.name} : {item.decision.conflict}")
    odd = [i for i in new if i.final > now + timedelta(days=1) or i.final.year < 2010]
    if odd:
        names = ", ".join(i.cand.name for i in odd[:5]) + ("…" if len(odd) > 5 else "")
        out(f"Avertissement : {len(odd)} fichier(s) auraient une date hors plage "
            f"(avant 2010 ou dans le futur) : {names}")

    space_error = check_space(items, cfg)
    if space_error:
        out(space_error)
        return 2

    wanted = [(i.profile, i.cand.kind) for i in new if needs_processing(cfg, i.profile, i.cand.kind)]
    problems = check_tools(cfg, wanted)
    if problems:
        for problem in problems:
            out(f"Impossible de traiter les fichiers : {problem}")
        out("Rien n'a été copié ni supprimé.")
        return 2

    if opts.dry_run:
        for item in sorted(new, key=lambda i: str(i.dest)):
            out(f"  {item.cand.name} -> {item.dest}")
        out(f"Simulation : {len(new)} fichier(s) seraient copiés, rien n'a été modifié.")
        return 0

    for n, item in enumerate(sorted(new, key=lambda i: (i.final, str(i.cand.path))), start=1):
        out(f"[{n}/{len(new)}] {item.cand.name} -> {item.dest}")
        copy_item(item, db, delta, cfg)
        if item.status == "error":
            out(f"    ERREUR : {item.error}")

    copied = [i for i in new if i.status == "copied"]
    dups = [i for i in new if i.status == "duplicate"]
    errors = [i for i in new if i.status == "error"]
    out(f"Terminé : {len(copied)} copié(s), {len(dups) + len(known)} déjà présent(s), {len(errors)} erreur(s).")
    unknown_2d = [i for i in copied if i.decision.source == "aucun"]
    if unknown_2d:
        out(f"{len(unknown_2d)} fichier(s) copié(s) en 2D (appareil sans profil).")
        _log_unknown_devices(items)
    unpatched = [i for i in copied if i.unpatched]
    if unpatched:
        out(f"{len(unpatched)} fichier(s) : nom et date de fichier corrigés, mais ce format n'a pas de "
            "date interne modifiable.")

    _offer_deletion(items, db, opts, io)
    return 1 if errors else 0


def _offer_deletion(items: list[Item], db: Database, opts: Options, io: IO) -> None:
    out = io.out
    safe = [i for i in items if i.status in ("copied", "duplicate", "known")]
    if not safe:
        return
    if opts.no_delete:
        out("--no-delete : la carte n'est pas vidée.")
        return
    size = sum(i.cand.size for i in safe)
    others = len(items) - len(safe)
    out(
        f"{len(safe)} fichier(s) ({human_size(size)}) sont copiés et vérifiés ; "
        f"{others} autre(s) fichier(s) de la carte ne seront pas touchés."
    )
    if opts.assume_yes:
        answer = "o"
    else:
        try:
            answer = io.ask("Supprimer ces fichiers de la carte ? [o/N] ")
        except EOFError:
            answer = ""
    if answer.strip().lower() not in ("o", "oui", "y", "yes"):
        out("Carte conservée telle quelle.")
        return
    deleted, kept = 0, []
    for item in safe:
        vol_root = item.cand.volume.root
        if not os.access(vol_root, os.W_OK):
            kept.append((item, "carte en lecture seule"))
            continue
        reason = verify_deletable(item, db)
        if reason:
            kept.append((item, reason))
            continue
        try:
            item.cand.path.unlink()
        except OSError as exc:
            kept.append((item, str(exc)))
            continue
        db.mark_deleted(item.record.sha256)
        deleted += 1
    if hasattr(os, "sync"):
        os.sync()
    out(f"{deleted} fichier(s) supprimé(s) de la carte.")
    for item, reason in kept:
        out(f"  conservé : {item.cand.name} ({reason})")
