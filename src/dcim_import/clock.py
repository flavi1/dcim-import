"""Contrôle de l'horloge de l'appareil et calcul du décalage de la session.

Si le fichier le plus récent de la carte a plus de `stale_days` jours (ou est dans le futur),
l'horloge de l'appareil est probablement fausse : on demande la vraie date de ce fichier,
d'où un décalage appliqué à tous les fichiers de la session (rien n'est mémorisé ensuite).
Les calculs se font sur des dates « naïves » (heure locale de l'appareil, sans fuseau).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
_YES = {"o", "oui", "y", "yes"}


def is_suspect(newest: datetime, now: datetime, stale_days: int) -> bool:
    return newest < now - timedelta(days=stale_days) or newest > now + timedelta(days=1)


def parse_real_datetime(text: str, now: datetime) -> datetime | None:
    """None = garder les dates de l'appareil. ValueError si le format est incompris."""
    value = text.strip()
    if not value:
        return None
    if value.lower() in ("maintenant", "now"):
        return now.replace(microsecond=0)
    for fmt in _FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(value)


def describe_delta(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{sign}{days} j {hours:02d}:{minutes:02d}:{seconds:02d}"


def ask_delta(
    newest_name: str,
    newest_date: datetime,
    now: datetime,
    stale_days: int,
    ask: Callable[[str], str],
    out: Callable[[str], None],
) -> timedelta:
    age = (now - newest_date).days
    when = f"il y a {age} jours" if age >= 0 else "dans le futur"
    out(
        f"Horloge de l'appareil suspecte : le fichier le plus récent ({newest_name}) est daté du "
        f"{newest_date:%Y-%m-%d %H:%M:%S}, soit {when} (seuil : {stale_days} jours)."
    )
    while True:
        try:
            raw = ask(
                "Date et heure réelles de ce fichier (AAAA-MM-JJ HH:MM:SS ou « maintenant »), "
                "Entrée pour garder les dates de l'appareil : "
            )
        except EOFError:
            return timedelta(0)
        try:
            real = parse_real_datetime(raw, now)
        except ValueError:
            out("Format non reconnu. Exemple : 2026-11-30 11:20:00")
            continue
        if real is None:
            out("Dates de l'appareil conservées.")
            return timedelta(0)
        delta = real - newest_date
        out(
            f"Décalage : {describe_delta(delta)}  ({newest_name} : "
            f"{newest_date:%Y-%m-%d %H:%M:%S} -> {real:%Y-%m-%d %H:%M:%S})"
        )
        try:
            answer = ask("Appliquer ce décalage à tous les fichiers de cette session ? [o/N] ")
        except EOFError:
            return timedelta(0)
        if answer.strip().lower() in _YES:
            return delta
