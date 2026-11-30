"""Constructeurs de faux fichiers médias (mêmes structures d'octets que les vrais)."""

from __future__ import annotations

import struct
from pathlib import Path


def _ascii(text: str, length: int) -> bytes:
    raw = text.encode("latin-1")
    return raw + b"\x00" * (length - len(raw))


def make_jpeg(
    path: Path,
    dt: str | None = "2024:07:17 21:01:21",
    make: str | None = "DVC",
    model: str | None = "DVC",
    software: str | None = "DVX5F9 V1.23-STD",
    payload: bytes = b"JPEGDATA",
    big_endian: bool = True,
) -> Path:
    """JPEG minimal : SOI + APP1(EXIF) + faux flux + EOI (suffisant pour nos parseurs)."""
    bo = ">" if big_endian else "<"
    ifd0_entries: list[tuple[int, str]] = []
    if make:
        ifd0_entries.append((0x010F, make))
    if model:
        ifd0_entries.append((0x0110, model))
    if software:
        ifd0_entries.append((0x0131, software))
    exif_entries = []
    if dt:
        ifd0_entries.append((0x0132, dt))
        exif_entries = [(0x9003, dt), (0x9004, dt)]
    n0 = len(ifd0_entries) + (1 if exif_entries else 0)
    ifd0_off = 8
    ifd0_size = 2 + 12 * n0 + 4
    exif_off = ifd0_off + ifd0_size
    exif_size = 2 + 12 * len(exif_entries) + 4 if exif_entries else 0
    data_off = exif_off + exif_size
    blob = b""

    def entry(tag: int, text: str) -> bytes:
        nonlocal blob
        length = max(len(text) + 1, 20) if len(text) >= 19 else len(text) + 1
        value = _ascii(text, length)
        if length <= 4:
            return struct.pack(bo + "HHI4s", tag, 2, length, value.ljust(4, b"\x00"))
        off = data_off + len(blob)
        blob += value
        return struct.pack(bo + "HHII", tag, 2, length, off)

    ifd0 = b"".join(entry(t, v) for t, v in sorted(ifd0_entries))
    if exif_entries:
        ifd0 += struct.pack(bo + "HHII", 0x8769, 4, 1, exif_off)
    # les entrées doivent être triées par tag : 0x8769 est après 0x0132, donc OK
    ifd0 = struct.pack(bo + "H", n0) + ifd0 + struct.pack(bo + "I", 0)
    exif = b""
    if exif_entries:
        exif = (
            struct.pack(bo + "H", len(exif_entries))
            + b"".join(entry(t, v) for t, v in exif_entries)
            + struct.pack(bo + "I", 0)
        )
    tiff = (b"MM\x00*" if big_endian else b"II*\x00") + struct.pack(bo + "I", ifd0_off) + ifd0 + exif + blob
    app1 = b"Exif\x00\x00" + tiff
    data = b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1
    data += b"\xff\xda\x00\x02" + payload + b"\xff\xd9"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _chunk(fcc: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if len(payload) & 1 else b""
    return fcc + struct.pack("<I", len(payload)) + payload + pad


def _list(kind: bytes, payload: bytes) -> bytes:
    return b"LIST" + struct.pack("<I", len(payload) + 4) + kind + payload


def make_avi(
    path: Path,
    date: str | None = "2024-05-06",
    time: str | None = "11:41:52",
    payload: bytes = b"\x00" * 64,
) -> Path:
    """AVI minimal avec LIST INFO (ICRD/ICRT), JUNK 'AMBA' et LIST movi."""
    hdrl = _list(b"hdrl", _chunk(b"avih", b"\x00" * 56))
    info_payload = b""
    if date:
        info_payload += _chunk(b"ICRD", date.encode() + b"\x00")
    if time:
        info_payload += _chunk(b"ICRT", time.encode() + b"\x00")
    info = _list(b"INFO", info_payload) if info_payload else b""
    junk = _chunk(b"JUNK", b"AMBA" + b"\x00" * 20)
    movi = _list(b"movi", _chunk(b"00dc", payload))
    body = b"AVI " + hdrl + info + junk + movi
    data = b"RIFF" + struct.pack("<I", len(body)) + body
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
