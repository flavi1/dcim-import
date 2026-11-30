"""Lecture des métadonnées (date de prise de vue, appareil, indication 3D) et
correction des dates *en place* sur une copie.

- JPEG : segment APP1 EXIF, analysé à la main (bibliothèque standard seule).
- AVI  : chunks RIFF `INFO` (ICRD = date, ICRT = heure), écrits par les caméras Ambarella.
- Vidéos : `ffprobe` (facultatif) pour l'indication « Stereo 3D » et, à défaut, creation_time.

Les champs de date sont de longueur fixe : on les réécrit octet par octet, sans
recompression ni dépendance externe.
"""

from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

EXIF_DT = "%Y:%m:%d %H:%M:%S"
JPEG_EXT = {".jpg", ".jpeg", ".mpo"}

_IFD0_TAGS = {0x010F: "make", 0x0110: "model", 0x0131: "software", 0x0132: "datetime"}
_EXIF_TAGS = {0x9003: "datetime_original", 0x9004: "datetime_digitized"}
_DATE_TAGS = ("datetime", "datetime_original", "datetime_digitized")


@dataclass(frozen=True)
class DateField:
    """Un champ texte de longueur fixe à réécrire dans le fichier."""

    offset: int  # position absolue de la valeur dans le fichier
    length: int  # octets disponibles
    text: str  # valeur actuelle (sans NUL final)


@dataclass
class Meta:
    capture: datetime | None = None
    date_source: str = "mtime"
    make: str | None = None
    model: str | None = None
    software: str | None = None
    exif_fields: list[DateField] = field(default_factory=list)
    riff_date: DateField | None = None
    riff_time: DateField | None = None
    stereo_suffix: str | None = None  # indication 3D trouvée dans les métadonnées


# --------------------------------------------------------------------------- EXIF


def _find_exif_segment(f) -> tuple[int, bytes] | None:
    f.seek(0)
    if f.read(2) != b"\xff\xd8":
        return None
    while True:
        head = f.read(4)
        if len(head) < 4 or head[0] != 0xFF:
            return None
        marker = head[1]
        if marker in (0xDA, 0xD9):
            return None
        length = struct.unpack(">H", head[2:4])[0]
        start = f.tell()
        if marker == 0xE1:
            data = f.read(length - 2)
            if data[:6] == b"Exif\x00\x00":
                return start + 6, data[6:]
        else:
            f.seek(start + length - 2)


def _parse_tiff(tiff: bytes, base: int) -> dict[str, tuple[str, int, int]]:
    """Retourne {nom: (texte, offset absolu, nombre d'octets)} pour les tags ASCII utiles."""
    if tiff[:2] == b"II":
        bo = "<"
    elif tiff[:2] == b"MM":
        bo = ">"
    else:
        return {}
    out: dict[str, tuple[str, int, int]] = {}

    def read_ifd(offset: int, tags: dict[int, str]) -> int | None:
        exif_ptr = None
        try:
            (count,) = struct.unpack(bo + "H", tiff[offset : offset + 2])
            for i in range(count):
                entry = offset + 2 + 12 * i
                tag, typ, cnt, raw = struct.unpack(bo + "HHI4s", tiff[entry : entry + 12])
                if tag == 0x8769:
                    exif_ptr = struct.unpack(bo + "I", raw)[0]
                if tag in tags and typ == 2 and cnt > 0:
                    value_off = entry + 8 if cnt <= 4 else struct.unpack(bo + "I", raw)[0]
                    chunk = tiff[value_off : value_off + cnt]
                    if len(chunk) == cnt:
                        text = chunk.split(b"\x00", 1)[0].decode("latin-1")
                        out[tags[tag]] = (text, base + value_off, cnt)
        except (struct.error, IndexError):
            pass
        return exif_ptr

    try:
        (ifd0,) = struct.unpack(bo + "I", tiff[4:8])
    except struct.error:
        return {}
    exif_ptr = read_ifd(ifd0, _IFD0_TAGS)
    if exif_ptr:
        read_ifd(exif_ptr, _EXIF_TAGS)
    return out


def _parse_exif_datetime(text: str) -> datetime | None:
    try:
        return datetime.strptime(text.strip(), EXIF_DT)
    except ValueError:
        return None


def read_jpeg_meta(path: Path, meta: Meta) -> None:
    with open(path, "rb") as f:
        seg = _find_exif_segment(f)
    if seg is None:
        return
    tags = _parse_tiff(seg[1], seg[0])
    for key in ("make", "model", "software"):
        if key in tags and tags[key][0].strip():
            setattr(meta, key, tags[key][0].strip())
    for key in _DATE_TAGS:
        if key in tags:
            text, offset, length = tags[key]
            if _parse_exif_datetime(text) is not None and length >= len(text):
                meta.exif_fields.append(DateField(offset, length, text))
    for key in ("datetime_original", "datetime_digitized", "datetime"):
        if key in tags:
            dt = _parse_exif_datetime(tags[key][0])
            if dt:
                meta.capture, meta.date_source = dt, "exif"
                break


# --------------------------------------------------------------------------- RIFF / AVI

_RIFF_DATE = re.compile(r"(\d{4})[-:/](\d{2})[-:/](\d{2})")
_RIFF_TIME = re.compile(r"(\d{2}):(\d{2}):(\d{2})")


def read_avi_meta(path: Path, meta: Meta) -> None:
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"AVI ":
            return
        pos = 12
        while pos + 8 <= size:
            f.seek(pos)
            ck = f.read(12)
            if len(ck) < 8:
                break
            fcc, csz = ck[:4], struct.unpack("<I", ck[4:8])[0]
            if fcc == b"LIST":
                if ck[8:12] == b"INFO":
                    _walk_info(f, pos + 12, min(pos + 8 + csz, size), meta)
                elif ck[8:12] == b"movi":
                    break
            pos += 8 + csz + (csz & 1)
    if meta.riff_date:
        d = _RIFF_DATE.search(meta.riff_date.text)
        if d:
            t = _RIFF_TIME.search(meta.riff_time.text) if meta.riff_time else None
            hh, mm, ss = (int(x) for x in t.groups()) if t else (0, 0, 0)
            try:
                meta.capture = datetime(int(d[1]), int(d[2]), int(d[3]), hh, mm, ss)
                meta.date_source = "riff"
            except ValueError:
                pass


def _walk_info(f, start: int, end: int, meta: Meta) -> None:
    p = start
    while p + 8 <= end:
        f.seek(p)
        sub = f.read(8)
        if len(sub) < 8:
            break
        fcc, sz = sub[:4], struct.unpack("<I", sub[4:8])[0]
        if fcc in (b"ICRD", b"ICRT") and sz > 0:
            text = f.read(sz).split(b"\x00", 1)[0].decode("latin-1")
            fld = DateField(p + 8, sz, text)
            if fcc == b"ICRD":
                meta.riff_date = fld
            else:
                meta.riff_time = fld
        p += 8 + sz + (sz & 1)


# --------------------------------------------------------------------------- ffprobe


def ffprobe_info(path: Path) -> dict | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
             "-select_streams", "v:0", str(path)],
            capture_output=True, text=True, timeout=60, check=False,
        )
        return json.loads(res.stdout) if res.returncode == 0 and res.stdout else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def stereo_suffix_from_ffprobe(info: dict) -> str | None:
    """Mappe l'indication 3D de ffprobe vers un suffixe (frame packing => moitié de résolution)."""
    for stream in info.get("streams", []):
        for side in stream.get("side_data_list", []) or []:
            if side.get("side_data_type") == "Stereo 3D":
                kind = str(side.get("type", "")).lower()
                if kind.startswith("side by side"):
                    return ".3D.HSBS"
                if kind.startswith("top and bottom"):
                    return ".3D.HTAB"
        mode = str((stream.get("tags") or {}).get("stereo_mode", "")).lower()
        if mode in ("left_right", "right_left"):
            return ".3D.HSBS"
        if mode in ("top_bottom", "bottom_top"):
            return ".3D.HTAB"
    return None


def _creation_time(info: dict) -> datetime | None:
    raw = (info.get("format", {}).get("tags") or {}).get("creation_time")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


# --------------------------------------------------------------------------- API publique


def read_meta(path: Path, kind: str, mtime_ns: int, use_ffprobe: bool = True) -> Meta:
    meta = Meta()
    ext = path.suffix.lower()
    try:
        if ext in JPEG_EXT:
            read_jpeg_meta(path, meta)
        elif ext == ".avi":
            read_avi_meta(path, meta)
    except OSError:
        pass
    if kind == "video" and use_ffprobe:
        info = ffprobe_info(path)
        if info:
            meta.stereo_suffix = stereo_suffix_from_ffprobe(info)
            if meta.capture is None:
                created = _creation_time(info)
                if created:
                    meta.capture, meta.date_source = created, "ffprobe"
    if meta.capture is None:
        meta.capture = datetime.fromtimestamp(mtime_ns / 1e9)
        meta.date_source = "mtime"
    return meta


def _fmt_like(old: str, dt: datetime) -> str:
    sep = old[4] if len(old) > 4 and not old[4].isdigit() else "-"
    return f"{dt:%Y}{sep}{dt:%m}{sep}{dt:%d}"


def _write_field(f, fld: DateField, new: str) -> None:
    raw = new.encode("latin-1")
    if len(raw) > fld.length:
        raise ValueError("nouvelle valeur trop longue pour le champ")
    f.seek(fld.offset)
    current = f.read(fld.length)
    if not current.startswith(fld.text.encode("latin-1")):
        raise ValueError("métadonnées modifiées depuis la lecture, correction annulée")
    f.seek(fld.offset)
    f.write(raw + b"\x00" * (fld.length - len(raw)))


def shift_dates(path: Path, meta: Meta, delta: timedelta) -> int:
    """Décale les dates de métadonnées de la copie. Retourne le nombre de champs réécrits."""
    written = 0
    with open(path, "r+b") as f:
        for fld in meta.exif_fields:
            dt = _parse_exif_datetime(fld.text)
            if dt is not None:
                _write_field(f, fld, (dt + delta).strftime(EXIF_DT))
                written += 1
        if meta.riff_date is not None and meta.capture is not None and meta.date_source == "riff":
            shifted = meta.capture + delta
            _write_field(f, meta.riff_date, _fmt_like(meta.riff_date.text, shifted))
            written += 1
            if meta.riff_time is not None:
                _write_field(f, meta.riff_time, shifted.strftime("%H:%M:%S"))
                written += 1
    return written
