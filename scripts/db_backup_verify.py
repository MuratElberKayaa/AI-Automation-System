"""Veritabanı mantıksal yedekleme (gzip + SHA-256) ve izole geri yükleme bütünlük doğrulayıcısı (FAZ 5.7 & 5.8).

Hem SQLite izole test veritabanları üzerinde (otomatik test süiti için) hem de
SQL arşivlerinin bütünlük doğrulamasında kullanılır; canlı veritabanına dokunmaz.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class BackupArtifact:
    archive_path: Path
    checksum_path: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class RestoreVerificationResult:
    verified: bool
    table_counts_source: dict[str, int]
    table_counts_restored: dict[str, int]
    sha256_matched: bool


def create_sqlite_compressed_backup(
    source_db_path: Path, backup_dir: Path, prefix: str = "bogazici_outreach"
) -> BackupArtifact:
    """SQLite veritabanının tam SQL dökümünü zaman damgalı .sql.gz + .sha256 olarak üretir."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    archive_path = backup_dir / f"{prefix}_{ts}.sql.gz"
    checksum_path = Path(f"{archive_path}.sha256")

    conn = sqlite3.connect(str(source_db_path))
    try:
        sql_dump = "\n".join(conn.iterdump())
    finally:
        conn.close()

    raw_bytes = sql_dump.encode("utf-8")
    with gzip.open(archive_path, "wb", compresslevel=9) as gz:
        gz.write(raw_bytes)

    os.chmod(archive_path, 0o600)

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")

    return BackupArtifact(
        archive_path=archive_path,
        checksum_path=checksum_path,
        sha256=digest,
        size_bytes=archive_path.stat().st_size,
    )


def _collect_table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    cur = conn.cursor()
    tables = [
        row[0]
        for row in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    counts: dict[str, int] = {}
    for tbl in tables:
        cnt = cur.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
        counts[tbl] = int(cnt)
    return counts


def verify_sqlite_backup_restore(
    source_db_path: Path, artifact: BackupArtifact, work_dir: Path
) -> RestoreVerificationResult:
    """Üretilen .sql.gz yedeğini yepyeni izole bir veritabanına geri yükleyip birebir doğrular."""
    expected_sha = artifact.checksum_path.read_text(encoding="utf-8").split()[0].strip().lower()
    actual_sha = hashlib.sha256(artifact.archive_path.read_bytes()).hexdigest().lower()
    sha_ok = expected_sha == actual_sha
    if not sha_ok:
        return RestoreVerificationResult(
            verified=False,
            table_counts_source={},
            table_counts_restored={},
            sha256_matched=False,
        )

    with gzip.open(artifact.archive_path, "rb") as gz:
        sql_script = gz.read().decode("utf-8")

    work_dir.mkdir(parents=True, exist_ok=True)
    restored_db_path = work_dir / "restored_verify.db"
    if restored_db_path.exists():
        restored_db_path.unlink()

    src_conn = sqlite3.connect(str(source_db_path))
    dst_conn = sqlite3.connect(str(restored_db_path))
    try:
        dst_conn.executescript(sql_script)
        src_counts = _collect_table_counts(src_conn)
        dst_counts = _collect_table_counts(dst_conn)
    finally:
        src_conn.close()
        dst_conn.close()
        if restored_db_path.exists():
            restored_db_path.unlink()

    return RestoreVerificationResult(
        verified=sha_ok and (src_counts == dst_counts) and len(dst_counts) > 0,
        table_counts_source=src_counts,
        table_counts_restored=dst_counts,
        sha256_matched=sha_ok,
    )
