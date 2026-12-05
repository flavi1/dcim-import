"""Ligne de commande : dcim-import"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from . import __version__
from .db import DEFAULT_DB_PATH, Database
from .devices import discover_volumes, volume_from_root
from .importer import IO, Options, run_import
from .profiles import DEFAULT_CONFIG, DEFAULT_CONFIG_PATH, ConfigError, load_config

DEFAULT_LOG_PATH = Path("~/.dcim-import.log").expanduser()


def parse_since(text: str) -> datetime:
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"date invalide : {text!r} (attendu AAAA-MM-JJ ou AAAA-MM-JJ HH:MM[:SS])")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dcim-import",
        description="Copie les photos/vidéos des cartes DCIM vers ~/Images/Photos et ~/Videos "
        "(AAAA/MM/JJ/HH_MM_SS.ext), avec suffixe 3D selon les profils d'appareils, "
        "puis propose de vider la carte (uniquement les fichiers copiés et vérifiés).",
    )
    p.add_argument("--dry-run", action="store_true", help="affiche le plan sans rien copier ni supprimer")
    p.add_argument("--no-delete", action="store_true", help="ne propose pas de vider la carte")
    p.add_argument("-y", "--yes", action="store_true",
                   help="répond oui à la suppression ; ignore la correction d'horloge (non interactif)")
    p.add_argument("--since", type=parse_since, metavar="DATE",
                   help="date de départ (AAAA-MM-JJ ou AAAA-MM-JJ HH:MM[:SS]) : les photos et vidéos "
                   "antérieures sont ignorées, jamais copiées ni supprimées de la carte")
    p.add_argument("--config", type=Path, help=f"fichier de configuration (défaut : {DEFAULT_CONFIG_PATH})")
    p.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help=f"base SQLite (défaut : {DEFAULT_DB_PATH})")
    p.add_argument("--log", type=Path, default=DEFAULT_LOG_PATH, help=f"fichier journal (défaut : {DEFAULT_LOG_PATH})")
    p.add_argument("--source", type=Path, action="append",
                   help="racine d'une carte à traiter (contenant DCIM) au lieu de la détection automatique")
    p.add_argument("--no-ffprobe", action="store_true", help="n'utilise pas ffprobe (détection 3D des vidéos)")
    p.add_argument("--reprocess", type=Path, nargs="+", metavar="CHEMIN",
                   help="applique la chaîne (post-traitement du profil + compression) aux fichiers déjà importés, "
                        "récursivement dans ces dossiers ou fichiers, puis quitte")
    p.add_argument("--keep-originals", action="store_true", help="avec --reprocess : garde les fichiers d'origine")
    p.add_argument("--init-config", action="store_true", help="écrit la configuration par défaut puis quitte")
    p.add_argument("--version", action="version", version=f"dcim-import {__version__}")
    return p


def _setup_logging(path: Path) -> None:
    logger = logging.getLogger("dcim_import")
    logger.setLevel(logging.INFO)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.handlers = [handler]


def main(argv: Sequence[str] | None = None, *, io: IO | None = None, now: datetime | None = None) -> int:
    args = build_parser().parse_args(argv)
    io = io or IO()

    if args.init_config:
        target = args.config or DEFAULT_CONFIG_PATH
        if target.exists():
            io.out(f"{target} existe déjà : rien n'a été écrit.")
            return 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(DEFAULT_CONFIG)
        io.out(f"Configuration par défaut écrite dans {target}")
        return 0

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        io.out(f"Erreur : {exc}")
        return 2

    _setup_logging(args.log)

    if args.reprocess:
        from .reprocess import reprocess

        db = Database(args.db.expanduser())
        try:
            return reprocess(cfg, db, [p.expanduser() for p in args.reprocess], dry_run=args.dry_run,
                             keep_originals=args.keep_originals, out=io.out)
        finally:
            db.close()

    if args.source:
        volumes = []
        for root in args.source:
            vol = volume_from_root(root.expanduser())
            if vol is None:
                io.out(f"Pas de dossier DCIM dans {root}")
                return 2
            volumes.append(vol)
    else:
        volumes = discover_volumes()

    opts = Options(
        dry_run=args.dry_run,
        no_delete=args.no_delete,
        assume_yes=args.yes,
        use_ffprobe=not args.no_ffprobe,
        now=now,
        since=args.since,
    )
    db = Database(args.db.expanduser())
    try:
        return run_import(cfg, db, volumes, opts, io)
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
