"""Journal SQLite des imports : l'identité d'un fichier est le SHA-256 de son contenu d'origine."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_DB_PATH = Path("~/.dcim-import.db").expanduser()

SCHEMA = """
CREATE TABLE IF NOT EXISTS imports (
    id            INTEGER PRIMARY KEY,
    sha256        TEXT NOT NULL UNIQUE,   -- contenu d'origine (identité du fichier)
    size          INTEGER NOT NULL,
    src_name      TEXT NOT NULL,
    src_mtime_ns  INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    src_date      TEXT NOT NULL,          -- date de l'appareil
    delta_seconds INTEGER NOT NULL DEFAULT 0,
    final_date    TEXT NOT NULL,          -- date après correction
    suffix        TEXT NOT NULL DEFAULT '',
    profile       TEXT,
    dest_path     TEXT NOT NULL,
    dest_size     INTEGER NOT NULL,
    dest_sha256   TEXT NOT NULL,
    imported_at   TEXT NOT NULL,
    deleted_at    TEXT
);
CREATE INDEX IF NOT EXISTS imports_quick ON imports (src_name, size, src_mtime_ns);
"""


@dataclass(frozen=True)
class Record:
    sha256: str
    size: int
    src_name: str
    src_mtime_ns: int
    kind: str
    src_date: datetime
    delta_seconds: int
    final_date: datetime
    suffix: str
    profile: str | None
    dest_path: str
    dest_size: int
    dest_sha256: str


def _row_to_record(row: sqlite3.Row) -> Record:
    return Record(
        sha256=row["sha256"], size=row["size"], src_name=row["src_name"],
        src_mtime_ns=row["src_mtime_ns"], kind=row["kind"],
        src_date=datetime.fromisoformat(row["src_date"]), delta_seconds=row["delta_seconds"],
        final_date=datetime.fromisoformat(row["final_date"]), suffix=row["suffix"],
        profile=row["profile"], dest_path=row["dest_path"], dest_size=row["dest_size"],
        dest_sha256=row["dest_sha256"],
    )


class Database:
    def __init__(self, path: Path = DEFAULT_DB_PATH):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def find_by_hash(self, sha256: str) -> Record | None:
        row = self.conn.execute("SELECT * FROM imports WHERE sha256 = ?", (sha256,)).fetchone()
        return _row_to_record(row) if row else None

    def find_quick(self, name: str, size: int, mtime_ns: int) -> Record | None:
        """Reconnaissance rapide (sans lire le fichier). N'autorise jamais une suppression seule."""
        row = self.conn.execute(
            "SELECT * FROM imports WHERE src_name = ? AND size = ? AND src_mtime_ns = ? "
            "ORDER BY id DESC LIMIT 1",
            (name, size, mtime_ns),
        ).fetchone()
        return _row_to_record(row) if row else None

    def record(self, rec: Record) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO imports (sha256,size,src_name,src_mtime_ns,kind,src_date,delta_seconds,"
                "final_date,suffix,profile,dest_path,dest_size,dest_sha256,imported_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(sha256) DO UPDATE SET src_name=excluded.src_name, "
                "src_mtime_ns=excluded.src_mtime_ns, src_date=excluded.src_date, "
                "delta_seconds=excluded.delta_seconds, final_date=excluded.final_date, "
                "suffix=excluded.suffix, profile=excluded.profile, dest_path=excluded.dest_path, "
                "dest_size=excluded.dest_size, dest_sha256=excluded.dest_sha256, "
                "imported_at=excluded.imported_at, deleted_at=NULL",
                (rec.sha256, rec.size, rec.src_name, rec.src_mtime_ns, rec.kind,
                 rec.src_date.isoformat(), rec.delta_seconds, rec.final_date.isoformat(),
                 rec.suffix, rec.profile, rec.dest_path, rec.dest_size, rec.dest_sha256,
                 datetime.now().isoformat(timespec="seconds")),
            )

    def find_by_dest(self, dest_path: str) -> Record | None:
        row = self.conn.execute(
            "SELECT * FROM imports WHERE dest_path = ? ORDER BY id DESC LIMIT 1", (dest_path,)).fetchone()
        return _row_to_record(row) if row else None

    def update_dest(self, sha256: str, dest_path: str, dest_size: int, dest_sha256: str) -> None:
        """Après conversion : le fichier d'arrivée change, l'identité d'origine (sha256) reste."""
        with self.conn:
            self.conn.execute(
                "UPDATE imports SET dest_path = ?, dest_size = ?, dest_sha256 = ? WHERE sha256 = ?",
                (dest_path, dest_size, dest_sha256, sha256))

    def mark_deleted(self, sha256: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE imports SET deleted_at = ? WHERE sha256 = ?",
                (datetime.now().isoformat(timespec="seconds"), sha256),
            )
