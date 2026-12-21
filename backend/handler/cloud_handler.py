"""Minerva Archive torrent indexing and on-demand Aria2 single-file download handler."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx2

from adapters.services.aria2 import Aria2Error, aria2_client
from config import LIBRARY_BASE_PATH, RESOURCES_BASE_PATH
from handler import cloud_archive_minerva
from logger.logger import log

ARIA2_STATUS_KEYS = [
    "gid",
    "status",
    "infoHash",
    "totalLength",
    "completedLength",
    "downloadSpeed",
    "connections",
    "numSeeders",
    "errorCode",
    "errorMessage",
]


def _extract_info_hash(magnet: str) -> str:
    """Extract lowercase 40-char hex info_hash from a magnet URI (hex or Base32)."""
    m_hex = re.search(r"btih:([0-9a-fA-F]{40})", magnet)
    if m_hex:
        return m_hex.group(1).lower()
    m_b32 = re.search(r"btih:([A-Za-z2-7]{32})(?:&|$)", magnet)
    if m_b32:
        try:
            return base64.b32decode(m_b32.group(1).upper()).hex().lower()
        except Exception:
            return ""
    return ""


def _extract_magnet_so_index(magnet: str) -> int | None:
    """Extract Minerva's 0-based `so=` file index if present in the magnet URI."""
    m = re.search(r"[?&]so=(\d+)(?:&|$)", magnet)
    return int(m.group(1)) if m else None


def _torrent_cache_dir() -> Path:
    d = _torrents_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cached_torrent_path(info_hash: str) -> Path:
    return _torrent_cache_dir() / f"{info_hash.strip().lower()}.torrent"


def _save_cached_torrent(info_hash: str, data: bytes) -> None:
    ih = info_hash.strip().lower()
    if not ih or not data:
        return
    try:
        dest = _cached_torrent_path(ih)
        tmp = dest.with_suffix(".torrent.tmp")
        tmp.write_bytes(data)
        tmp.replace(dest)
    except Exception as exc:
        log.warning(f"Minerva: failed to cache torrent {ih}: {exc}")


async def _has_active_infohash_task(info_hash: str, exclude_gid: str = "") -> bool:
    """Return True if another live download/paused task currently occupies this infoHash."""
    ih = info_hash.strip().lower()
    if not ih:
        return False
    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT gid FROM download_tasks
            WHERE lower(info_hash) = ?
              AND status IN ('downloading', 'paused')
              AND gid != ?
            LIMIT 1
            """,
            (ih, exclude_gid),
        ).fetchone()
        if row:
            return True
        live_gids = {
            r["gid"]
            for r in conn.execute(
                "SELECT gid FROM download_tasks WHERE status IN ('downloading', 'paused')"
            ).fetchall()
        }
    try:
        active = await aria2_client.tell_active(["gid", "status", "infoHash"])
        waiting = await aria2_client.tell_waiting(0, 100, ["gid", "status", "infoHash"])
    except Aria2Error:
        return False
    for item in [*active, *waiting]:
        if (item.get("infoHash") or "").strip().lower() != ih:
            continue
        igid = item["gid"]
        if igid != exclude_gid and igid in live_gids:
            return True
    return False


async def _cleanup_aria2_infohash(info_hash: str, force_gid: str = "") -> None:
    """Clear stale/finished Aria2 tasks sharing the same infoHash before registering a new one."""
    ih = info_hash.strip().lower()
    if not ih:
        return
    try:
        active = await aria2_client.tell_active(["gid", "status", "infoHash"])
        waiting = await aria2_client.tell_waiting(0, 100, ["gid", "status", "infoHash"])
        stopped = await aria2_client.tell_stopped(0, 100, ["gid", "status", "infoHash"])
    except Aria2Error:
        return

    with _get_conn() as conn:
        live_gids = {
            r["gid"]
            for r in conn.execute(
                "SELECT gid FROM download_tasks WHERE status IN ('downloading', 'paused')"
            ).fetchall()
        }

    for item in [*active, *waiting, *stopped]:
        if (item.get("infoHash") or "").strip().lower() != ih:
            continue
        igid = item["gid"]
        istatus = item.get("status", "")
        if istatus in {"active", "waiting", "paused"}:
            if igid != force_gid and igid in live_gids:
                raise ValueError(
                    "同一個平台種子包目前已有另一款遊戲正在下載中，請等它完成或取消後再下載下一款"
                )
            try:
                await aria2_client.force_remove(igid)
            except Aria2Error:
                pass
        try:
            await aria2_client.remove_download_result(igid)
        except Aria2Error:
            pass


def _minerva_base() -> Path:
    base = Path(RESOURCES_BASE_PATH) / "minerva"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _torrents_dir() -> Path:
    d = _minerva_base() / "torrents"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _tmp_base_dir() -> Path:
    custom = os.getenv("MINERVA_TMP_DIR", "").strip()
    d = Path(custom) if custom else (_minerva_base() / "tmp")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _covers_dir() -> Path:
    d = _minerva_base() / "covers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _db_path() -> Path:
    return _minerva_base() / "index.db"


_SCHEMA_READY_PATH: str | None = None


def _get_conn() -> sqlite3.Connection:
    global _SCHEMA_READY_PATH
    db_file = _db_path()
    conn = sqlite3.connect(db_file, timeout=60.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 60000")
    if _SCHEMA_READY_PATH == db_file and os.path.exists(db_file):
        return conn
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS torrents (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            info_hash TEXT NOT NULL,
            file_count INTEGER NOT NULL,
            total_size INTEGER NOT NULL,
            torrent_path TEXT NOT NULL,
            source_type TEXT NOT NULL DEFAULT 'torrent',
            created_at INTEGER NOT NULL
        )
        """
    )
    try:
        conn.execute(
            "ALTER TABLE torrents ADD COLUMN source_type TEXT NOT NULL DEFAULT 'torrent'"
        )
    except sqlite3.OperationalError:
        pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS online_platforms (
            path TEXT PRIMARY KEY,
            group_name TEXT NOT NULL,
            name TEXT NOT NULL,
            size_text TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS torrent_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            torrent_id TEXT NOT NULL,
            file_index INTEGER NOT NULL,
            file_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            size INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tf_torrent ON torrent_files(torrent_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tf_name ON torrent_files(file_name)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS download_tasks (
            gid TEXT PRIMARY KEY,
            torrent_id TEXT NOT NULL,
            file_index INTEGER NOT NULL,
            file_name TEXT NOT NULL,
            platform_folder TEXT NOT NULL,
            tmp_dir TEXT NOT NULL,
            status TEXT NOT NULL,
            total_length INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            rom_id INTEGER DEFAULT NULL,
            firmware_id INTEGER DEFAULT NULL,
            stage TEXT NOT NULL DEFAULT 'downloading',
            full_path TEXT NOT NULL DEFAULT '',
            info_hash TEXT NOT NULL DEFAULT '',
            magnet TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        )
        """
    )
    for alter_sql in (
        "ALTER TABLE download_tasks ADD COLUMN rom_id INTEGER DEFAULT NULL",
        "ALTER TABLE download_tasks ADD COLUMN firmware_id INTEGER DEFAULT NULL",
        "ALTER TABLE download_tasks ADD COLUMN stage TEXT NOT NULL DEFAULT 'downloading'",
        "ALTER TABLE download_tasks ADD COLUMN full_path TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE download_tasks ADD COLUMN info_hash TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE download_tasks ADD COLUMN magnet TEXT NOT NULL DEFAULT ''",
    ):
        try:
            conn.execute(alter_sql)
        except sqlite3.OperationalError:
            pass
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS platform_cover_sync_state (
            platform_id INTEGER PRIMARY KEY,
            last_completed_at INTEGER NOT NULL DEFAULT 0,
            last_total INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS synced_platform_paths (
            platform_id INTEGER NOT NULL,
            path TEXT NOT NULL,
            PRIMARY KEY (platform_id, path)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS minerva_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_jobs (
            platform_id INTEGER PRIMARY KEY,
            display_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'idle',
            added INTEGER NOT NULL DEFAULT 0,
            removed INTEGER NOT NULL DEFAULT 0,
            bios_added INTEGER NOT NULL DEFAULT 0,
            total_catalog INTEGER NOT NULL DEFAULT 0,
            total_bios INTEGER NOT NULL DEFAULT 0,
            error TEXT DEFAULT NULL,
            updated_at INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    for alter_sql in (
        "ALTER TABLE sync_jobs ADD COLUMN total_bios INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE sync_jobs ADD COLUMN removed INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute(alter_sql)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    _SCHEMA_READY_PATH = db_file
    return conn


# ── Minimal bencode parser ───────────────────────────────────────────────────


def _bdecode_at(data: bytes, idx: int) -> tuple[Any, int]:
    ch = data[idx : idx + 1]
    if ch == b"i":
        end = data.index(b"e", idx + 1)
        return int(data[idx + 1 : end]), end + 1
    if ch == b"l":
        items: list[Any] = []
        idx += 1
        while data[idx : idx + 1] != b"e":
            val, idx = _bdecode_at(data, idx)
            items.append(val)
        return items, idx + 1
    if ch == b"d":
        out: dict[bytes, Any] = {}
        idx += 1
        while data[idx : idx + 1] != b"e":
            key, idx = _bdecode_at(data, idx)
            val, idx = _bdecode_at(data, idx)
            out[key] = val
        return out, idx + 1
    if ch.isdigit():
        colon = data.index(b":", idx)
        length = int(data[idx:colon])
        start = colon + 1
        return data[start : start + length], start + length
    raise ValueError(f"Invalid bencode token at byte {idx}: {ch!r}")


def _extract_info_raw(data: bytes) -> bytes:
    """Return raw bencoded bytes of the top-level 'info' dictionary for info_hash."""
    if data[:1] != b"d":
        raise ValueError("Torrent root must be a bencode dict")
    idx = 1
    while data[idx : idx + 1] != b"e":
        key, idx = _bdecode_at(data, idx)
        val_start = idx
        _, idx = _bdecode_at(data, idx)
        if key == b"info":
            return data[val_start:idx]
    raise ValueError("Missing 'info' dictionary in torrent")


def parse_torrent_bytes(raw: bytes, filename_hint: str = "") -> dict[str, Any]:
    """Parse a .torrent file into metadata and 1-based file entries."""
    root, _ = _bdecode_at(raw, 0)
    if not isinstance(root, dict) or b"info" not in root:
        raise ValueError("Invalid .torrent file")

    info_raw = _extract_info_raw(raw)
    info_hash = hashlib.sha1(info_raw).hexdigest()
    info = root[b"info"]

    raw_name = info.get(b"name.utf-8") or info.get(b"name") or b""
    name = raw_name.decode("utf-8", errors="replace") if raw_name else filename_hint
    if not name:
        name = info_hash

    files: list[tuple[int, str, int]] = []
    if b"files" in info:
        for i, entry in enumerate(info[b"files"], start=1):
            parts_raw = entry.get(b"path.utf-8") or entry.get(b"path") or []
            parts = [p.decode("utf-8", errors="replace") for p in parts_raw]
            rel_path = "/".join(parts)
            size = int(entry.get(b"length", 0))
            files.append((i, rel_path, size))
    else:
        size = int(info.get(b"length", 0))
        files.append((1, name, size))

    total_size = sum(f[2] for f in files)
    return {
        "id": info_hash,
        "name": name,
        "info_hash": info_hash,
        "files": files,
        "file_count": len(files),
        "total_size": total_size,
    }


# ── Torrent index management ─────────────────────────────────────────────────


def import_torrent_bytes(raw: bytes, filename_hint: str = "") -> dict[str, Any]:
    """Save .torrent file and index its file list into SQLite."""
    parsed = parse_torrent_bytes(raw, filename_hint=filename_hint)
    torrent_id = parsed["id"]
    torrent_path = _torrents_dir() / f"{torrent_id}.torrent"
    torrent_path.write_bytes(raw)

    now = int(time.time())
    with _get_conn() as conn:
        conn.execute("DELETE FROM torrent_files WHERE torrent_id = ?", (torrent_id,))
        conn.execute(
            """
            INSERT OR REPLACE INTO torrents
                (id, name, info_hash, file_count, total_size, torrent_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                torrent_id,
                parsed["name"],
                parsed["info_hash"],
                parsed["file_count"],
                parsed["total_size"],
                str(torrent_path),
                now,
            ),
        )
        conn.executemany(
            """
            INSERT INTO torrent_files (torrent_id, file_index, file_path, file_name, size)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    torrent_id,
                    idx,
                    rel_path,
                    Path(rel_path).name,
                    size,
                )
                for idx, rel_path, size in parsed["files"]
            ],
        )
        conn.commit()

    return {
        "id": torrent_id,
        "name": parsed["name"],
        "info_hash": parsed["info_hash"],
        "file_count": parsed["file_count"],
        "total_size": parsed["total_size"],
        "created_at": now,
    }


async def fetch_torrent_url(url: str) -> dict[str, Any]:
    """Download a .torrent file from a URL and index it."""
    async with httpx2.AsyncClient(follow_redirects=True, timeout=60.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        raw = resp.content
    hint = Path(url.split("?")[0]).name
    return import_torrent_bytes(raw, filename_hint=hint)


def get_cloud_config() -> dict[str, Any]:
    with _get_conn() as conn:
        return cloud_archive_minerva.load_cloud_config(conn).to_dict()


_CLOUD_ENABLED_CACHE: bool | None = None


def is_cloud_enabled() -> bool:
    """Return cached Minerva cloud module enabled flag (True during pytest)."""
    global _CLOUD_ENABLED_CACHE
    if os.environ.get("IS_PYTEST_RUN") == "true" or os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if _CLOUD_ENABLED_CACHE is not None:
        return _CLOUD_ENABLED_CACHE
    try:
        with _get_conn() as conn:
            cfg = cloud_archive_minerva.load_cloud_config(conn)
            _CLOUD_ENABLED_CACHE = bool(cfg.enabled)
    except Exception:
        _CLOUD_ENABLED_CACHE = False
    return _CLOUD_ENABLED_CACHE


def update_cloud_config(payload: dict[str, Any]) -> dict[str, Any]:
    global _CLOUD_ENABLED_CACHE
    with _get_conn() as conn:
        cfg = cloud_archive_minerva.save_cloud_config(conn, payload)
        _CLOUD_ENABLED_CACHE = bool(cfg.enabled)
        result = cfg.to_dict()
    try:
        from handler.database import db_rom_handler

        db_rom_handler.invalidate_filter_values_cache()
    except Exception:
        pass
    return result


def _require_cloud_config() -> cloud_archive_minerva.CloudSourceConfig:
    with _get_conn() as conn:
        cfg = cloud_archive_minerva.load_cloud_config(conn)
    if not cfg.enabled:
        raise ValueError("尚未設定雲端清單網址，請先在設定中輸入雲端清單來源網址以啟用此功能")
    return cfg


def _parse_human_size(text: str) -> int:
    m = re.match(r"^\s*([0-9.]+)\s*([KMGT]?B)\s*$", text, re.IGNORECASE)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}.get(
        unit, 1
    )
    return int(num * mult)


async def fetch_online_catalog(force_refresh: bool = False) -> list[dict[str, Any]]:
    """Fetch platform list from the configured Cloud Catalog URL."""
    cfg = _require_cloud_config()
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT path, group_name, name, size_text, updated_at FROM online_platforms ORDER BY group_name, name"
        ).fetchall()
    if rows and not force_refresh:
        age = time.time() - int(rows[0]["updated_at"])
        if age < 86400 * 7:
            return [dict(r) for r in rows]

    now = int(time.time())
    entries = await cloud_archive_minerva.fetch_catalog_groups(cfg, now)

    if entries:
        with _get_conn() as conn:
            conn.execute("DELETE FROM online_platforms")
            conn.executemany(
                "INSERT INTO online_platforms (path, group_name, name, size_text, updated_at) VALUES (?, ?, ?, ?, ?)",
                entries,
            )
            conn.commit()

    return [
        {
            "path": e[0],
            "group_name": e[1],
            "name": e[2],
            "size_text": e[3],
            "updated_at": e[4],
        }
        for e in entries
    ]


async def sync_online_platform(path: str, name: str = "") -> dict[str, Any]:
    """Fetch all ROM entries for a Cloud Catalog platform page and index into SQLite."""
    cfg = _require_cloud_config()
    clean_path = path.strip()
    if not clean_path.startswith("/"):
        raise ValueError("Invalid Cloud Catalog path")

    matches = await cloud_archive_minerva.fetch_platform_rom_entries(cfg, clean_path)
    if not matches:
        raise ValueError("No ROM entries found on Cloud Catalog platform page")

    torrent_id = f"online:{hashlib.sha1(clean_path.encode('utf-8')).hexdigest()[:16]}"
    display_name = name.strip() or clean_path.rstrip("/").split("/")[-1]
    now = int(time.time())

    rows_to_insert: list[tuple[str, int, str, str, int]] = []
    total_size = 0
    for rom_id_str, raw_fname, size_text in matches:
        fname = html_lib.unescape(raw_fname).strip()
        fsize = _parse_human_size(size_text)
        total_size += fsize
        rows_to_insert.append((torrent_id, int(rom_id_str), fname, fname, fsize))

    def _save_online_platform_sqlite() -> None:
        with _get_conn() as conn:
            conn.execute("DELETE FROM torrent_files WHERE torrent_id = ?", (torrent_id,))
            conn.execute(
                """
                INSERT OR REPLACE INTO torrents
                    (id, name, info_hash, file_count, total_size, torrent_path, source_type, created_at)
                VALUES (?, ?, ?, ?, ?, '', 'online', ?)
                """,
                (
                    torrent_id,
                    display_name,
                    torrent_id,
                    len(rows_to_insert),
                    total_size,
                    now,
                ),
            )
            conn.executemany(
                """
                INSERT INTO torrent_files (torrent_id, file_index, file_path, file_name, size)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            conn.commit()

    await asyncio.to_thread(_save_online_platform_sqlite)

    return {
        "id": torrent_id,
        "name": display_name,
        "info_hash": torrent_id,
        "file_count": len(rows_to_insert),
        "total_size": total_size,
        "source_type": "online",
        "created_at": now,
    }


def list_torrents() -> list[dict[str, Any]]:
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, name, info_hash, file_count, total_size, source_type, created_at
            FROM torrents
            ORDER BY created_at DESC, name ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def delete_torrent(torrent_id: str) -> bool:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT torrent_path FROM torrents WHERE id = ?", (torrent_id,)
        ).fetchone()
        if not row:
            return False
        tpath = Path(row["torrent_path"])
        if tpath.exists():
            tpath.unlink(missing_ok=True)
        conn.execute("DELETE FROM torrent_files WHERE torrent_id = ?", (torrent_id,))
        conn.execute("DELETE FROM torrents WHERE id = ?", (torrent_id,))
        conn.commit()
    return True


def search_files(
    query: str,
    torrent_id: str | None = None,
    region: str | None = None,
    limit: int = 48,
    offset: int = 0,
) -> dict[str, Any]:
    tokens = [t.strip() for t in query.split() if t.strip()]
    where_clauses: list[str] = []
    params: list[Any] = []

    if torrent_id:
        where_clauses.append("f.torrent_id = ?")
        params.append(torrent_id)
    for tok in tokens:
        where_clauses.append("f.file_path LIKE ?")
        params.append(f"%{tok}%")

    region_map: dict[str, list[str]] = {
        "USA": ["(USA)", "(U)", "(USA,"],
        "Japan": ["(Japan)", "(J)", "(Japan,"],
        "Asia": ["(Taiwan)", "(China)", "(Hong Kong)", "(Asia)", "(Zh", "(Ch)"],
        "Europe": ["(Europe)", "(E)", "(Europe,"],
    }
    if region and region in region_map:
        sub = " OR ".join("f.file_name LIKE ?" for _ in region_map[region])
        where_clauses.append(f"({sub})")
        params.extend(f"%{pat}%" for pat in region_map[region])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    with _get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM torrent_files f {where_sql}",
            params,
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT f.torrent_id, t.name AS torrent_name, f.file_index,
                   f.file_path, f.file_name, f.size
            FROM torrent_files f
            JOIN torrents t ON t.id = f.torrent_id
            {where_sql}
            ORDER BY f.file_name ASC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

    return {"total": total, "items": [dict(r) for r in rows]}


_LIBRETRO_RULES: list[tuple[tuple[str, ...], str]] = [
    (("game boy advance", "gba"), "Nintendo - Game Boy Advance"),
    (("game boy color", "gbc"), "Nintendo - Game Boy Color"),
    (("game boy", "gb"), "Nintendo - Game Boy"),
    (("super nintendo", "super famicom", "snes", "sfc"), "Nintendo - Super Nintendo Entertainment System"),
    (("nintendo entertainment system", "famicom", "nes", "fc"), "Nintendo - Nintendo Entertainment System"),
    (("nintendo 64", "n64"), "Nintendo - Nintendo 64"),
    (("nintendo 3ds", "3ds"), "Nintendo - Nintendo 3DS"),
    (("nintendo ds", "nds"), "Nintendo - Nintendo DS"),
    (("gamecube", "ngc"), "Nintendo - GameCube"),
    (("wii u", "wiiu"), "Nintendo - Wii U"),
    (("wii",), "Nintendo - Wii"),
    (("playstation portable", "psp"), "Sony - PlayStation Portable"),
    (("playstation vita", "psvita", "ps vita"), "Sony - PlayStation Vita"),
    (("playstation 3", "ps3"), "Sony - PlayStation 3"),
    (("playstation 2", "ps2"), "Sony - PlayStation 2"),
    (("playstation", "ps1", "psx"), "Sony - PlayStation"),
    (("mega drive", "genesis", "md"), "Sega - Mega Drive - Genesis"),
    (("game gear", "gg"), "Sega - Game Gear"),
    (("dreamcast", "dc"), "Sega - Dreamcast"),
    (("saturn",), "Sega - Saturn"),
    (("pc engine", "turbografx", "pce"), "NEC - PC Engine - TurboGrafx 16"),
    (("finalburn", "fbneo", "mame"), "FBNeo - Arcade Games"),
]


def guess_libretro_system(hint: str) -> str:
    low = f" {hint.lower()} "
    for keywords, system in _LIBRETRO_RULES:
        for kw in keywords:
            if len(kw) <= 3:
                if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", low):
                    return system
            elif kw in low:
                return system
    return ""


def resolve_libretro_system(
    platform_slug: str = "",
    fs_slug: str = "",
    catalog_name: str = "",
    platform_libretro_slug: str | None = None,
) -> str:
    """Resolve Libretro thumbnails folder name using RomM's full LIBRETRO_PLATFORM_LIST first."""
    if platform_libretro_slug:
        return platform_libretro_slug
    try:
        from handler.metadata.libretro_handler import LibretroHandler

        lh = LibretroHandler()
        for slug_candidate in (platform_slug, fs_slug):
            if not slug_candidate:
                continue
            info = lh.get_platform(slug_candidate)
            if info.get("libretro_slug"):
                return str(info["libretro_slug"])
    except Exception:
        pass
    return (
        guess_libretro_system(catalog_name)
        or guess_libretro_system(platform_slug)
        or guess_libretro_system(fs_slug)
    )


def _libretro_sanitize_stem(file_name: str) -> str:
    cleaned = re.sub(r"\.[a-z0-9]+\.partial$", "", file_name, flags=re.IGNORECASE)
    stem = Path(cleaned).stem
    return re.sub(r'[&*/:`<>?\\|"]', "_", stem)


def _detect_image_ext(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _find_cached_cover(covers: Path, key: str) -> Path | None:
    for ext in (".png", ".jpg", ".webp"):
        p = covers / f"{key}{ext}"
        if p.is_file():
            return p
    return None





async def get_or_fetch_cover(system_name: str, file_name: str) -> Path | None:
    """Return cached cover image path without fetching/writing new minerva cache files."""
    if not system_name or not file_name:
        return None
    stem = _libretro_sanitize_stem(file_name)
    key = hashlib.sha1(f"v3:{system_name}/{stem}".encode("utf-8")).hexdigest()
    covers = _covers_dir()
    return _find_cached_cover(covers, key)


def _parse_minerva_cover_url(url_cover: str) -> tuple[str, str] | None:
    if not url_cover or not url_cover.startswith("/api/minerva/cover"):
        return None
    from urllib.parse import parse_qs, urlparse

    qs = parse_qs(urlparse(url_cover).query)
    name = (qs.get("name") or [""])[0]
    system = (qs.get("system") or [""])[0]
    if not name or not system:
        return None
    return system, name


def get_cover_prefetch_status(platform_id: int) -> dict[str, Any]:
    """Return native cover count for this platform."""
    try:
        from sqlalchemy import func, select
        from handler.database.base_handler import sync_session
        from models.rom import Rom

        with sync_session.begin() as session:
            native_ready = session.scalar(
                select(func.count(Rom.id)).where(
                    Rom.platform_id == platform_id,
                    Rom.path_cover_s.is_not(None),
                    Rom.path_cover_s != "",
                )
            ) or 0
            total_roms = session.scalar(
                select(func.count(Rom.id)).where(Rom.platform_id == platform_id)
            ) or 0
    except Exception:
        native_ready = 0
        total_roms = 0

    return {
        "platform_id": platform_id,
        "total": int(total_roms),
        "ready": int(native_ready),
        "miss": 0,
        "done": int(native_ready),
        "running": False,
    }


def _share_existing_covers_for_platform(platform_id: int) -> int:
    """Reuse an already-fetched cover (local or cloud) across sibling/same-title ROMs."""
    from sqlalchemy import select, update
    from handler.database.base_handler import sync_session
    from models.rom import Rom, RomSiblingGroup

    covers = _covers_dir()
    with sync_session.begin() as session:
        rows = session.execute(
            select(
                Rom.id,
                Rom.name,
                Rom.fs_name_no_tags,
                Rom.fs_name,
                Rom.url_cover,
                Rom.path_cover_s,
                Rom.path_cover_l,
                RomSiblingGroup.group_id,
            )
            .outerjoin(RomSiblingGroup, RomSiblingGroup.rom_id == Rom.id)
            .where(Rom.platform_id == platform_id)
        ).all()
        if not rows:
            return 0

        def _has_ready_cover(
            url_cover: str | None,
            small: str | None,
            large: str | None,
        ) -> bool:
            if small or large:
                return True
            if not url_cover:
                return False
            parsed = _parse_minerva_cover_url(url_cover)
            if not parsed:
                return True
            sys_name, fname = parsed
            stem = _libretro_sanitize_stem(fname)
            key = hashlib.sha1(f"v3:{sys_name}/{stem}".encode("utf-8")).hexdigest()
            return _find_cached_cover(covers, key) is not None

        best_by_group: dict[int, tuple[str | None, str | None, str | None]] = {}
        best_by_title: dict[str, tuple[str | None, str | None, str | None]] = {}

        for _rid, rname, rnotags, rfsname, ucov, psmall, plarge, gid in rows:
            if not _has_ready_cover(ucov, psmall, plarge):
                continue
            cand = (ucov, psmall, plarge)
            if gid is not None:
                prev = best_by_group.get(gid)
                if prev is None or (not prev[1] and psmall):
                    best_by_group[gid] = cand
            for t in (rname or "", rnotags or "", rfsname or ""):
                ck = _canonical_group_id(t)
                if ck:
                    prev = best_by_title.get(ck)
                    if prev is None or (not prev[1] and psmall):
                        best_by_title[ck] = cand

        updates: list[dict[str, Any]] = []
        for rid, rname, rnotags, rfsname, ucov, psmall, plarge, gid in rows:
            if _has_ready_cover(ucov, psmall, plarge):
                continue
            donor = best_by_group.get(gid) if gid is not None else None
            if donor is None:
                for t in (rname or "", rnotags or "", rfsname or ""):
                    ck = _canonical_group_id(t)
                    if ck and ck in best_by_title:
                        donor = best_by_title[ck]
                        break
            if donor is None:
                continue
            d_ucov, d_small, d_large = donor
            patch: dict[str, Any] = {"id": rid}
            if d_small:
                patch["path_cover_s"] = d_small
                if ucov and ucov.startswith("/api/minerva/cover"):
                    patch["url_cover"] = ""
            if d_large:
                patch["path_cover_l"] = d_large
            if d_ucov and not d_small:
                patch["url_cover"] = d_ucov
            if len(patch) > 1:
                updates.append(patch)

        if updates:
            session.execute(update(Rom), updates)
        return len(updates)


def find_existing_cover_for_rom(
    platform_id: int,
    titles: list[str],
    exclude_rom_id: int | None = None,
) -> tuple[str | None, str | None, str | None] | None:
    """Return (url_cover, path_cover_small, path_cover_large) if a same-title ROM already has a cover."""
    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from models.rom import Rom

    target_keys = {k for k in (_canonical_group_id(t) for t in titles) if k}
    if not target_keys:
        return None

    covers = _covers_dir()
    with sync_session.begin() as session:
        stmt = select(
            Rom.id,
            Rom.name,
            Rom.fs_name_no_tags,
            Rom.fs_name,
            Rom.url_cover,
            Rom.path_cover_s,
            Rom.path_cover_l,
        ).where(Rom.platform_id == platform_id)
        if exclude_rom_id is not None:
            stmt = stmt.where(Rom.id != exclude_rom_id)

        best_url: tuple[str | None, str | None, str | None] | None = None
        for _rid, rname, rnotags, rfsname, ucov, psmall, plarge in session.execute(stmt).all():
            if not (psmall or plarge or ucov):
                continue
            rom_keys = {
                k
                for k in (
                    _canonical_group_id(t)
                    for t in (rname or "", rnotags or "", rfsname or "")
                )
                if k
            }
            if not (target_keys & rom_keys):
                continue
            if psmall or plarge:
                return (ucov, psmall, plarge)
            parsed = _parse_minerva_cover_url(ucov or "")
            if parsed:
                sys_name, fname = parsed
                stem = _libretro_sanitize_stem(fname)
                key = hashlib.sha1(f"v3:{sys_name}/{stem}".encode("utf-8")).hexdigest()
                if _find_cached_cover(covers, key) is not None and best_url is None:
                    best_url = (ucov, None, None)
            elif best_url is None:
                best_url = (ucov, None, None)
        return best_url


def regroup_and_share_covers_for_platforms(platform_ids: list[int]) -> None:
    """Regroup same-title/zh-TW ROMs and share existing covers across platforms."""
    from handler.database.base_handler import sync_session

    seen: set[int] = set()
    for pid in platform_ids:
        if pid in seen:
            continue
        seen.add(pid)
        try:
            with sync_session.begin() as session:
                _regroup_platform_roms_by_title(session, pid)
            _share_existing_covers_for_platform(pid)
        except Exception as exc:
            log.warning(f"Minerva: regroup/share failed for platform {pid}: {exc}")


_CATALOG_ALIASES: list[tuple[tuple[str, ...], str]] = [
    (("gba", "game boy advance"), "Nintendo - Game Boy Advance"),
    (("gbc", "game boy color"), "Nintendo - Game Boy Color"),
    (("gb", "game boy"), "Nintendo - Game Boy"),
    (("sfc", "snes", "super nintendo"), "Nintendo - Super Nintendo Entertainment System"),
    (("fc", "nes", "famicom", "nintendo entertainment system"), "Nintendo - Nintendo Entertainment System"),
    (("n64", "nintendo 64"), "Nintendo - Nintendo 64"),
    (("3ds", "nintendo 3ds"), "Nintendo - Nintendo 3DS"),
    (("nds", "nintendo ds"), "Nintendo - Nintendo DS"),
    (("ngc", "gc", "gamecube", "nintendo gamecube"), "Nintendo - GameCube"),
    (("wiiu", "wii u"), "Nintendo - Wii U"),
    (("wii",), "Nintendo - Wii"),
    (("psvita", "vita", "playstation vita"), "Sony - PlayStation Vita"),
    (("psp", "playstation portable"), "Sony - PlayStation Portable"),
    (("ps3", "playstation 3"), "Sony - PlayStation 3"),
    (("ps2", "playstation 2"), "Sony - PlayStation 2"),
    (("ps1", "psx", "playstation"), "Sony - PlayStation"),
    (("md", "genesis", "mega drive", "megadrive"), "Sega - Mega Drive - Genesis"),
    (("sms", "mastersystem", "master system"), "Sega - Master System - Mark III"),
    (("gg", "game gear", "gamegear"), "Sega - Game Gear"),
    (("saturn", "sega saturn"), "Sega - Saturn"),
    (("dc", "dreamcast"), "Sega - Dreamcast"),
    (("xbox360", "xbox 360"), "Microsoft - Xbox 360"),
    (("xbox",), "Microsoft - Xbox"),
    (("tg16", "pcengine", "turbografx"), "NEC - PC Engine - TurboGrafx 16"),
    (("neo-geo-pocket-color", "ngpc", "pocket color"), "SNK - Neo Geo Pocket Color"),
    (("neo-geo-pocket", "ngp", "neo geo pocket"), "SNK - Neo Geo Pocket"),
    (("neogeoaes", "neogeo", "neo geo"), "SNK - Neo Geo"),
    (("wonderswan-color", "wsc", "wonderswan color"), "Bandai - WonderSwan Color"),
    (("wonderswan", "ws"), "Bandai - WonderSwan"),
    (("lynx", "atari lynx"), "Atari - Atari Lynx (LNX)"),
    (("arcade", "mame"), "ROMs (non-merged)"),
    (("fds", "famicom disk"), "Nintendo - Family Computer Disk System (FDS)"),
    (("virtualboy", "virtual boy"), "Nintendo - Virtual Boy"),
    (("segacd", "sega cd", "mega-cd", "megacd"), "Sega - Mega-CD - Sega CD"),
    (("sega32x", "32x"), "Sega - 32X"),
    (("sg1000", "sg-1000"), "Sega - SG-1000"),
    (("tgcd", "pcenginecd", "turbografx cd"), "NEC - PC Engine CD - TurboGrafx-CD"),
    (("neogeocd", "neo geo cd"), "SNK - Neo Geo CD"),
    (("pcfx", "pc-fx"), "NEC - PC-FX"),
    (("atari2600", "2600"), "Atari - Atari 2600"),
    (("atari5200", "5200"), "Atari - Atari 5200"),
    (("atari7800", "7800"), "Atari - Atari 7800"),
    (("jaguar",), "Atari - Atari Jaguar (J64)"),
    (("3do",), "Panasonic - 3DO Interactive Multiplayer"),
    (("cdi", "cd-i"), "Philips - CD-i"),
    (("msx",), "Microsoft - MSX"),
]


def _norm_catalog_key(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (val or "").lower())


def _build_catalog_indexes(
    catalog: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_path = {str(item.get("path") or ""): item for item in catalog if item.get("path")}
    by_norm_name: dict[str, dict[str, Any]] = {}
    for item in catalog:
        nk = _norm_catalog_key(str(item.get("name") or ""))
        if nk and nk not in by_norm_name:
            by_norm_name[nk] = item
    return by_path, by_norm_name


def _resolve_platform_cloud_paths(
    pid: int,
    plat: Any,
    catalog: list[dict[str, Any]],
    by_norm_name: dict[str, dict[str, Any]],
) -> list[str]:
    paths = get_synced_paths(pid)
    if paths or not catalog or not plat:
        return paths
    cands = [
        plat.custom_name or "",
        plat.name or "",
        plat.slug or "",
        plat.fs_slug or "",
    ]
    for cand in cands:
        matched = by_norm_name.get(_norm_catalog_key(cand))
        if matched and matched.get("path"):
            return [str(matched["path"])]
    low_cands = [c.lower() for c in cands if c]
    for keys, target_name in _CATALOG_ALIASES:
        if any(k == h or k in h for h in low_cands for k in keys):
            matched = by_norm_name.get(_norm_catalog_key(target_name))
            if matched and matched.get("path"):
                return [str(matched["path"])]
    return []


async def sync_single_platform(
    platform_id: int,
    on_progress: Any = None,
) -> dict[str, Any]:
    """Sync cloud ROMs/BIOS for a single platform and return explicit per-platform status."""
    from handler.database import db_platform_handler

    base: dict[str, Any] = {
        "platform_id": platform_id,
        "fs_slug": "",
        "slug": "",
        "display_name": str(platform_id),
        "added": 0,
        "removed": 0,
        "bios_added": 0,
        "total_catalog": 0,
        "total_bios": 0,
        "status": "no_match",
        "error": None,
    }
    try:
        plat = db_platform_handler.get_platform(platform_id)
        display_name = (plat.custom_name or plat.name) if plat else str(platform_id)
        base["fs_slug"] = plat.fs_slug if plat else ""
        base["slug"] = plat.slug if plat else ""
        base["display_name"] = display_name
        if not is_cloud_enabled():
            base["status"] = "error"
            base["error"] = "尚未設定雲端清單網址"
            return base

        catalog = await fetch_online_catalog(force_refresh=False)
        by_path, by_norm_name = _build_catalog_indexes(catalog)
        paths = _resolve_platform_cloud_paths(platform_id, plat, catalog, by_norm_name)
        if not paths:
            return base

        total_added = 0
        total_removed = 0
        total_bios_added = 0
        total_catalog = 0
        total_bios_count = 0
        valid_names_all: set[str] = set()
        last_error: str | None = None
        succeeded = False
        for idx_p, p in enumerate(paths):
            item = by_path.get(p)
            name = str(item.get("name") or "") if item else ""
            is_last_path = idx_p == len(paths) - 1

            def _sub_progress(
                sub_added: int,
                sub_bios_added: int,
                sub_games: int,
                sub_bios: int = 0,
                _base_added: int = total_added,
                _base_bios_added: int = total_bios_added,
                _base_games: int = total_catalog,
                _base_bios: int = total_bios_count,
            ) -> None:
                if on_progress is not None:
                    on_progress(
                        _base_added + sub_added,
                        _base_bios_added + sub_bios_added,
                        _base_games + sub_games,
                        _base_bios + sub_bios,
                    )

            try:
                res = await sync_catalog_to_library(
                    platform_id=platform_id,
                    path=p,
                    name=name,
                    on_progress=_sub_progress if on_progress is not None else None,
                    regroup=is_last_path,
                    out_valid_names=valid_names_all,
                )
                succeeded = True
                total_added += int(res.get("added") or 0)
                total_removed += int(res.get("removed") or 0)
                total_bios_added += int(res.get("bios_added") or 0)
                total_catalog += int(res.get("total_catalog") or 0)
                total_bios_count += int(res.get("total_bios") or 0)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                log.warning(
                    f"Minerva: cloud sync failed for platform {platform_id} ({p}): {exc}"
                )

        if succeeded and not last_error and valid_names_all:
            def _prune_stale_cloud_roms() -> int:
                from sqlalchemy import delete, select
                from handler.database.base_handler import sync_session
                from models.rom import Rom

                with sync_session.begin() as session:
                    existing = set(
                        session.scalars(
                            select(Rom.fs_name).where(
                                Rom.platform_id == platform_id,
                                Rom.missing_from_fs.is_(True),
                                Rom.fs_path.like("%/__cloud__"),
                            )
                        ).all()
                    )
                    stale = list(existing - valid_names_all)
                    for si in range(0, len(stale), 500):
                        session.execute(
                            delete(Rom).where(
                                Rom.platform_id == platform_id,
                                Rom.missing_from_fs.is_(True),
                                Rom.fs_path.like("%/__cloud__"),
                                Rom.fs_name.in_(stale[si : si + 500]),
                            )
                        )
                    return len(stale)

            try:
                pruned = await asyncio.to_thread(_prune_stale_cloud_roms)
                if pruned:
                    total_removed += pruned
                    log.info(
                        f"Minerva: pruned {pruned} stale cloud ROM(s) from platform {platform_id}"
                    )
            except Exception as exc:
                log.warning(f"Minerva: prune stale cloud ROMs failed for {platform_id}: {exc}")

        base["added"] = total_added
        base["removed"] = total_removed
        base["bios_added"] = total_bios_added
        base["total_catalog"] = total_catalog
        base["total_bios"] = total_bios_count
        if succeeded and not last_error:
            base["status"] = "ok"
            base["error"] = None
        else:
            base["status"] = "error"
            base["error"] = last_error or "同步失敗"
        return base
    except Exception as exc:
        log.warning(f"Minerva: sync_single_platform({platform_id}) failed: {exc}")
        base["status"] = "error"
        base["error"] = f"{type(exc).__name__}: {exc}"
        return base


_ACTIVE_SYNC_TASKS: dict[int, asyncio.Task[Any]] = {}


def _write_sync_job(data: dict[str, Any]) -> None:
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO sync_jobs
                (platform_id, display_name, status, added, removed, bios_added, total_catalog, total_bios, error, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(data["platform_id"]),
                str(data.get("display_name") or ""),
                str(data.get("status") or "idle"),
                int(data.get("added") or 0),
                int(data.get("removed") or 0),
                int(data.get("bios_added") or 0),
                int(data.get("total_catalog") or 0),
                int(data.get("total_bios") or 0),
                data.get("error"),
                int(time.time()),
            ),
        )
        conn.commit()


async def _run_sync_platform_job(platform_id: int) -> None:
    def _on_progress(
        added_so_far: int,
        bios_so_far: int,
        total_games_so_far: int,
        total_bios_so_far: int = 0,
    ) -> None:
        _write_sync_job(
            {
                "platform_id": platform_id,
                "display_name": str(platform_id),
                "status": "running",
                "added": added_so_far,
                "bios_added": bios_so_far,
                "total_catalog": total_games_so_far,
                "total_bios": total_bios_so_far,
                "error": None,
            }
        )

    try:
        res = await sync_single_platform(platform_id, on_progress=_on_progress)
        _write_sync_job(res)
    except asyncio.CancelledError:
        _write_sync_job(
            {
                "platform_id": platform_id,
                "display_name": str(platform_id),
                "status": "idle",
                "added": 0,
                "bios_added": 0,
                "total_catalog": 0,
                "total_bios": 0,
                "error": None,
            }
        )
        raise
    except Exception as exc:
        _write_sync_job(
            {
                "platform_id": platform_id,
                "display_name": str(platform_id),
                "status": "error",
                "added": 0,
                "bios_added": 0,
                "total_catalog": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
    finally:
        _ACTIVE_SYNC_TASKS.pop(platform_id, None)


def start_sync_single_platform_job(platform_id: int) -> dict[str, Any]:
    """Queue a background sync job for one platform and return immediately."""
    existing = _ACTIVE_SYNC_TASKS.get(platform_id)
    if existing and not existing.done():
        return get_sync_single_platform_status(platform_id)
    initial = {
        "platform_id": platform_id,
        "display_name": str(platform_id),
        "status": "running",
        "added": 0,
        "removed": 0,
        "bios_added": 0,
        "total_catalog": 0,
        "error": None,
    }
    _write_sync_job(initial)
    task = asyncio.create_task(_run_sync_platform_job(platform_id))
    _ACTIVE_SYNC_TASKS[platform_id] = task
    return initial


def get_sync_single_platform_status(platform_id: int) -> dict[str, Any]:
    """Read the latest sync job status for a platform from SQLite."""
    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT platform_id, display_name, status, added, removed, bios_added, total_catalog, total_bios, error
            FROM sync_jobs
            WHERE platform_id = ?
            """,
            (platform_id,),
        ).fetchone()
    if not row:
        return {
            "platform_id": platform_id,
            "display_name": str(platform_id),
            "status": "idle",
            "added": 0,
            "removed": 0,
            "bios_added": 0,
            "total_catalog": 0,
            "total_bios": 0,
            "error": None,
        }
    return dict(row)


def list_sync_jobs() -> list[dict[str, Any]]:
    """Return persisted per-platform sync job statuses from SQLite."""
    now = int(time.time())
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT platform_id, display_name, status, added, removed, bios_added, total_catalog, total_bios, error, updated_at
            FROM sync_jobs
            """
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        # If a previous container/worker died mid-job (>3 min stale), reset to idle
        if item.get("status") == "running" and (now - int(item.get("updated_at") or 0)) > 180:
            item["status"] = "idle"
        out.append(item)
    return out


def get_cloud_rom_counts_by_platform() -> dict[int, int]:
    """Return count of cloud ROMs (missing_from_fs=True) per platform_id."""
    from sqlalchemy import func, select
    from handler.database.base_handler import sync_session
    from models.rom import Rom

    counts: dict[int, int] = {}
    with sync_session.begin() as session:
        rows = session.execute(
            select(Rom.platform_id, func.count(Rom.id))
            .where(Rom.missing_from_fs.is_(True))
            .group_by(Rom.platform_id)
        ).all()
        for pid, cnt in rows:
            if pid is not None:
                counts[int(pid)] = int(cnt or 0)
    return counts


def cancel_all_sync_jobs() -> int:
    """Cancel active background sync tasks and reset running rows to idle."""
    cancelled = 0
    for pid, task in list(_ACTIVE_SYNC_TASKS.items()):
        if not task.done():
            task.cancel()
            cancelled += 1
    with _get_conn() as conn:
        cur = conn.execute(
            "UPDATE sync_jobs SET status = 'idle', error = NULL WHERE status = 'running'"
        )
        conn.commit()
        return max(cancelled, int(cur.rowcount or 0))


def clear_sync_jobs() -> int:
    """Clear persisted sync job status history without touching library ROMs."""
    with _get_conn() as conn:
        cur = conn.execute("DELETE FROM sync_jobs")
        conn.commit()
        return int(cur.rowcount or 0)


async def sync_cloud_for_platforms(
    platform_ids: list[int],
    on_platform_synced: Any = None,
) -> list[dict[str, Any]]:
    """When cloud module is enabled, sync cloud ROMs/BIOS/zh-TW for scanned platforms."""
    if not is_cloud_enabled() or not platform_ids:
        return []
    from handler.database import db_platform_handler

    try:
        catalog = await fetch_online_catalog(force_refresh=False)
    except Exception as exc:
        log.warning(f"Minerva: cloud catalog fetch skipped during scan: {exc}")
        catalog = []

    by_path, by_norm_name = _build_catalog_indexes(catalog)

    results: list[dict[str, Any]] = []
    seen: set[int] = set()
    for pid in platform_ids:
        if pid in seen:
            continue
        seen.add(pid)
        plat = db_platform_handler.get_platform(pid)
        paths = _resolve_platform_cloud_paths(pid, plat, catalog, by_norm_name)
        for p in paths:
            item = by_path.get(p)
            name = str(item.get("name") or "") if item else ""
            try:
                res = await sync_catalog_to_library(
                    platform_id=pid,
                    path=p,
                    name=name,
                )
                summary = {
                    "platform_id": pid,
                    "fs_slug": plat.fs_slug if plat else "",
                    "slug": plat.slug if plat else "",
                    "display_name": (plat.custom_name or plat.name) if plat else str(pid),
                    "added": int(res.get("added") or 0),
                    "bios_added": int(res.get("bios_added") or 0),
                    "total_catalog": int(res.get("total_catalog") or 0),
                }
                results.append(summary)
                log.info(
                    f"Cloud sync [{summary['display_name']}]: +{summary['added']} ROMs, "
                    f"+{summary['bios_added']} BIOS (catalog: {summary['total_catalog']})"
                )
                if on_platform_synced is not None:
                    await on_platform_synced(summary)
            except Exception as exc:
                log.warning(
                    f"Minerva: cloud sync failed for platform {pid} ({p}): {exc}"
                )
    return results


def scan_debug_log(msg: str) -> None:
    try:
        p = _minerva_base() / "scan_debug.log"
        ts = time.strftime("%H:%M:%S")
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


_CLOUD_JUNK_SUBSTRINGS: tuple[str, ...] = (
    "(program)",
    "(test program)",
    "(diagnostic)",
    "[diagnostic]",
    "(debug)",
    "(utility)",
    "(sdk)",
    "(demo)",
    "(kiosk)",
    "(promo)",
    "(sample)",
    "(bonus disc)",
    "(soundtrack)",
    "(video)",
    "(movie)",
    "(trailer)",
    "(manual)",
    "(e-book)",
    "(magazine)",
    "(catalog)",
    "(dvd-video)",
    "(interactive dvd)",
    "(video cd)",
    "(vcd)",
    "(umd video)",
    "(bd-video)",
    "(audio cd)",
    "(photo cd)",
    "(episode ",
    "(action replay)",
    "(gameshark)",
    "(codebreaker)",
    "(xploder)",
    "(data disc)",
    "(install disc)",
    "(setup)",
    "(karaoke)",
    "(wallpaper)",
    "(theme)",
    "(themes)",
    "(e-reader)",
    "(mechanical)",
    "(slot)",
    "(pachinko)",
    "(pachislot)",
    "(medal)",
    "(redemption)",
)

_CLOUD_JUNK_FOLDERS: frozenset[str] = frozenset({
    "dvd-video",
    "interactive dvd",
    "videonow",
    "vcd",
    "umd video",
    "bd-video",
    "audio cd",
    "photo cd",
    "video",
    "videos",
    "movies",
})

_CLOUD_JUNK_PREFIXES: tuple[str, ...] = (
    "ctr eva",
    "twl eva",
    "ntr eva",
    "ds download station",
    "game boy advance video",
    "dimm firm update",
)

_CLOUD_JUNK_SUFFIXES: tuple[str, ...] = (
    ".partial",
    ".part",
    ".tmp",
    ".crdownload",
)

_CLOUD_JUNK_TORRENT_KEYWORDS: tuple[str, ...] = (
    "videonow",
)


def _merge_rule_list(defaults: tuple[str, ...], extra: Any) -> tuple[str, ...]:
    seen: list[str] = list(defaults)
    seen_set = set(seen)
    if isinstance(extra, list):
        for raw in extra:
            val = str(raw or "").strip().lower()
            if val and val not in seen_set:
                seen.append(val)
                seen_set.add(val)
    return tuple(seen)


def _load_cloud_exclude_rules() -> dict[str, Any]:
    """Load dynamic exclusion rules from minerva/cloud_exclude_rules.json (merged with defaults)."""
    default_payload = {
        "substrings": list(_CLOUD_JUNK_SUBSTRINGS),
        "prefixes": list(_CLOUD_JUNK_PREFIXES),
        "suffixes": list(_CLOUD_JUNK_SUFFIXES),
        "folders": sorted(_CLOUD_JUNK_FOLDERS),
        "torrent_keywords": list(_CLOUD_JUNK_TORRENT_KEYWORDS),
        "cover_skip_prefixes": [],
        "cover_skip_substrings": [],
        "exact_names": [],
    }
    rules_path = _minerva_base() / "cloud_exclude_rules.json"
    data: dict[str, Any] = {}
    try:
        if not rules_path.exists():
            rules_path.write_text(
                json.dumps(default_payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        else:
            parsed = json.loads(rules_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                data = parsed
    except Exception as exc:
        log.warning(f"Minerva: failed to load cloud_exclude_rules.json: {exc}")

    exact_names = _merge_rule_list((), data.get("exact_names"))
    return {
        "substrings": _merge_rule_list(_CLOUD_JUNK_SUBSTRINGS, data.get("substrings")),
        "prefixes": _merge_rule_list(_CLOUD_JUNK_PREFIXES, data.get("prefixes")),
        "suffixes": _merge_rule_list(_CLOUD_JUNK_SUFFIXES, data.get("suffixes")),
        "folders": _merge_rule_list(tuple(sorted(_CLOUD_JUNK_FOLDERS)), data.get("folders")),
        "torrent_keywords": _merge_rule_list(
            _CLOUD_JUNK_TORRENT_KEYWORDS, data.get("torrent_keywords")
        ),
        "cover_skip_prefixes": _merge_rule_list((), data.get("cover_skip_prefixes")),
        "cover_skip_substrings": _merge_rule_list((), data.get("cover_skip_substrings")),
        "exact_names": exact_names,
        "exact_names_set": frozenset(exact_names),
    }


def _cloud_cover_scan_filters(
    platform_id: int,
    include_covered: bool,
    rules: dict[str, Any] | None = None,
) -> list[Any]:
    """Shared WHERE clauses for cloud cover scanning (excludes DLC/Update/non-game items)."""
    from sqlalchemy import or_
    from models.rom import Rom

    active_rules = rules or _load_cloud_exclude_rules()
    clauses: list[Any] = [
        Rom.platform_id == platform_id,
        Rom.missing_from_fs.is_(True),
        Rom.fs_path.like("%/__cloud__"),
        ~Rom.fs_name.ilike("%(dlc)%"),
        ~Rom.fs_name.ilike("%(update)%"),
        ~Rom.fs_name.ilike("%(updates)%"),
        *[~Rom.fs_name.ilike(f"%{tag}%") for tag in active_rules["substrings"]],
        *[~Rom.fs_name.ilike(f"{pfx}%") for pfx in active_rules["prefixes"]],
        *[~Rom.fs_name.ilike(f"%{sfx}") for sfx in active_rules["suffixes"]],
        *[~Rom.fs_name.ilike(f"{pfx}%") for pfx in active_rules["cover_skip_prefixes"]],
        *[~Rom.fs_name.ilike(f"%{tag}%") for tag in active_rules["cover_skip_substrings"]],
    ]
    if not include_covered:
        clauses.append(or_(Rom.path_cover_s.is_(None), Rom.path_cover_s == ""))
    return clauses


def count_cloud_roms_for_scan(platform_id: int, include_covered: bool = False) -> int:
    """Count cloud (missing_from_fs=True) ROMs needing metadata/cover scanning."""
    from sqlalchemy import func, select
    from handler.database.base_handler import sync_session
    from models.rom import Rom

    rules = _load_cloud_exclude_rules()
    exact_names_set = rules.get("exact_names_set", frozenset())
    with sync_session.begin() as session:
        filters = _cloud_cover_scan_filters(platform_id, include_covered, rules=rules)
        if not exact_names_set and include_covered:
            stmt = select(func.count(Rom.id)).where(*filters)
            return int(session.scalar(stmt) or 0)
        stmt = select(Rom.fs_name).where(*filters)
        remaining = [
            str(name)
            for name in session.scalars(stmt)
            if not name or str(name).lower() not in exact_names_set
        ]
    if not include_covered:
        try:
            dump_path = _minerva_base() / "uncovered_roms.json"
            payload: dict[str, list[str]] = {}
            if dump_path.exists():
                parsed = json.loads(dump_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    payload = parsed
            payload[str(platform_id)] = sorted(remaining)
            dump_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception:
            pass
    return len(remaining)


def _get_cached_path_junk_names(
    rules: dict[str, tuple[str, ...]] | None = None,
) -> list[str]:
    """Return file_names in local Minerva torrent_files cache whose path or torrent is junk."""
    active_rules = rules or _load_cloud_exclude_rules()
    conditions: list[str] = []
    params: list[str] = []
    for kw in active_rules["torrent_keywords"]:
        conditions.append("lower(f.file_path) LIKE ?")
        params.append(f"%{kw}%")
        conditions.append("lower(t.name) LIKE ?")
        params.append(f"%{kw}%")
    for folder in active_rules["folders"]:
        conditions.append("lower(f.file_path) LIKE ?")
        params.append(f"%/{folder}/%")
    if not conditions:
        return []
    try:
        with _get_conn() as conn:
            rows = conn.execute(
                f"SELECT f.file_name, f.file_path, t.name "
                f"FROM torrent_files f LEFT JOIN torrents t ON t.id = f.torrent_id "
                f"WHERE {' OR '.join(conditions)}",
                params,
            ).fetchall()
        return list(
            {
                str(r[0]).strip()
                for r in rows
                if r[0]
                and _is_cloud_junk_item(
                    {"file_name": r[0], "file_path": r[1]},
                    catalog_path=str(r[2] or ""),
                    rules=active_rules,
                )
            }
        )
    except Exception:
        return []


def get_cloud_roms_for_scan(platform_id: int, include_covered: bool = False) -> list[Any]:
    """Return cloud (missing_from_fs=True) ROMs for native metadata/cover scanning."""
    from sqlalchemy import delete, func, or_, select
    from handler.database import db_rom_handler
    from handler.database.base_handler import sync_session
    from models.rom import Rom

    rules = _load_cloud_exclude_rules()
    path_junk_names = _get_cached_path_junk_names(rules=rules)
    exact_names_set = rules.get("exact_names_set", frozenset())
    with sync_session.begin() as session:
        session.execute(
            delete(Rom).where(
                Rom.platform_id == platform_id,
                Rom.missing_from_fs.is_(True),
                Rom.fs_path.like("%/__cloud__"),
                or_(
                    *[Rom.fs_name.ilike(f"%{tag}%") for tag in rules["substrings"]],
                    *[Rom.fs_name.ilike(f"{pfx}%") for pfx in rules["prefixes"]],
                    *[Rom.fs_name.ilike(f"%{sfx}") for sfx in rules["suffixes"]],
                ),
            )
        )
        for ji in range(0, len(path_junk_names), 500):
            session.execute(
                delete(Rom).where(
                    Rom.platform_id == platform_id,
                    Rom.missing_from_fs.is_(True),
                    Rom.fs_path.like("%/__cloud__"),
                    Rom.fs_name.in_(path_junk_names[ji : ji + 500]),
                )
            )
        if exact_names_set:
            candidate_rows = session.execute(
                select(Rom.id, Rom.fs_name).where(
                    Rom.platform_id == platform_id,
                    Rom.missing_from_fs.is_(True),
                    Rom.fs_path.like("%/__cloud__"),
                )
            ).all()
            exact_delete_ids = [
                row[0]
                for row in candidate_rows
                if row[1] and str(row[1]).lower() in exact_names_set
            ]
            for ei in range(0, len(exact_delete_ids), 500):
                session.execute(
                    delete(Rom).where(Rom.id.in_(exact_delete_ids[ei : ei + 500]))
                )
        stmt = select(Rom.id).where(
            *_cloud_cover_scan_filters(platform_id, include_covered, rules=rules)
        )
        rom_ids = [int(rid) for rid in session.scalars(stmt).all()]

    if not rom_ids:
        return []
    roms: list[Any] = []
    for i in range(0, len(rom_ids), 2000):
        roms.extend(db_rom_handler.get_roms_by_ids(rom_ids[i : i + 2000]))
    return roms


def start_cover_prefetch(platform_id: int) -> dict[str, Any]:
    """Disabled: cloud covers now use RomM's native scan into resources/roms/."""
    return {"platform_id": platform_id, "running": False, "disabled": True}


async def run_periodic_all_platforms_cover_prefetch() -> None:
    """Background loop that periodically warms cloud catalog and syncs zh-TW."""
    await asyncio.sleep(180)
    while True:
        try:
            try:
                cfg = cloud_archive_minerva.get_cloud_source_config()
                if cfg.is_enabled:
                    await fetch_online_catalog(force_refresh=False)
            except Exception as exc:
                log.debug(f"Minerva: background catalog warmup skipped: {exc}")

            with _get_conn() as conn:
                zh_row = conn.execute(
                    "SELECT value FROM minerva_settings WHERE key = 'last_periodic_zh_sync_at'"
                ).fetchone()
                last_zh_sync_at = int(zh_row["value"]) if zh_row and str(zh_row["value"]).isdigit() else 0

            if _zh_sync_task is None or _zh_sync_task.done():
                try:
                    tw_map, cross_aliases, meta = await _ensure_tw_mapping_cache_with_meta(
                        force_refresh=False,
                        check_source_update=True,
                        platform_id=None,
                    )
                    zh_due = bool(meta.get("source_updated")) or (now_ts - last_zh_sync_at) >= _MONTH_SEC
                    if zh_due and (tw_map or cross_aliases):
                        await asyncio.to_thread(
                            batch_rename_roms_zh,
                            tw_map,
                            None,
                            cross_aliases,
                            True,
                        )
                        with _get_conn() as conn:
                            conn.execute(
                                "INSERT OR REPLACE INTO minerva_settings (key, value) VALUES ('last_periodic_zh_sync_at', ?)",
                                (str(int(time.time())),),
                            )
                            conn.commit()
                except Exception as exc:
                    log.debug(f"Minerva: periodic zh-TW sync warning: {exc}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning(f"Minerva: periodic all-platform cover prefetch error: {exc}")
        await asyncio.sleep(6 * 3600)


# ── Library platform folders & Aria2 download lifecycle ──────────────────────


def _roms_root() -> Path:
    base = Path(LIBRARY_BASE_PATH)
    roms_sub = base / "roms"
    return roms_sub if roms_sub.is_dir() else base


def list_library_platforms() -> list[str]:
    root = _roms_root()
    if not root.is_dir():
        return []
    return sorted(
        entry.name
        for entry in root.iterdir()
        if entry.is_dir() and not entry.name.startswith(".") and entry.name != "@eaDir"
    )


async def init_empty_platforms() -> dict[str, Any]:
    """Ensure every folder under /romm/library/roms has a Platform record in DB."""
    from handler.database import db_platform_handler
    from handler.scan_handler import scan_platform

    folders = list_library_platforms()
    existing_slugs = {
        p.fs_slug for p in db_platform_handler.get_platforms()
    }
    created: list[str] = []
    for fs_slug in folders:
        if fs_slug in existing_slugs:
            continue
        scanned = await scan_platform(fs_slug, [fs_slug])
        db_platform_handler.add_platform(scanned)
        created.append(fs_slug)
    return {"created": created, "total_folders": len(folders)}


def list_downloaded_files(platform_folder: str) -> list[str]:
    cleaned = platform_folder.strip().strip("/\\")
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        return []
    target = (_roms_root() / cleaned).resolve()
    root = _roms_root().resolve()
    if target.parent != root or not target.is_dir():
        return []
    return sorted(
        entry.name
        for entry in target.iterdir()
        if entry.is_file() and not entry.name.startswith(".")
    )


def _safe_platform_dir(platform_folder: str) -> Path:
    cleaned = platform_folder.strip().strip("/\\")
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise ValueError("Invalid platform folder name")
    target = (_roms_root() / cleaned).resolve()
    root = _roms_root().resolve()
    if target.parent != root:
        raise ValueError("Invalid platform folder path")
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_firmware_dir(platform_folder: str, platform_slug: str | None = None) -> Path:
    from handler.filesystem.firmware_handler import platform_firmware_dir

    cleaned = platform_folder.strip().strip("/\\")
    if not cleaned or "/" in cleaned or "\\" in cleaned or cleaned in {".", ".."}:
        raise ValueError("Invalid platform folder name")
    target = platform_firmware_dir(cleaned, slug=platform_slug)
    if target is None:
        raise ValueError("Invalid platform firmware folder path")
    target.mkdir(parents=True, exist_ok=True)
    return target


async def _start_aria2_for_entry(
    *,
    source_type: str,
    torrent_path: str,
    file_index: int,
    file_name: str,
    full_path: str,
    tmp_dir: Path,
    magnet: str,
    info_hash: str,
) -> tuple[str, str, int]:
    """Start Aria2 task, skipping Stage-1 DHT metadata if cached .torrent exists."""
    if source_type == "online":
        if info_hash:
            cached_path = _cached_torrent_path(info_hash)
            if cached_path.is_file():
                try:
                    raw_bytes = cached_path.read_bytes()
                    parsed = parse_torrent_bytes(raw_bytes, filename_hint=file_name)
                    matched = _match_torrent_file_index(
                        parsed["files"], file_name, full_path
                    )
                    if not matched:
                        so_idx = _extract_magnet_so_index(magnet)
                        if so_idx is not None and 0 <= so_idx < len(parsed["files"]):
                            f_idx, _, f_size = parsed["files"][so_idx]
                            matched = (f_idx, f_size)
                    if matched:
                        select_idx, matched_size = matched
                        await _cleanup_aria2_infohash(info_hash)
                        torrent_b64 = base64.b64encode(raw_bytes).decode("ascii")
                        gid = await aria2_client.add_torrent(
                            torrent_b64,
                            options={
                                "dir": str(tmp_dir),
                                "select-file": str(select_idx),
                                "seed-time": "0",
                                "allow-overwrite": "true",
                                "follow-torrent": "false",
                            },
                        )
                        log.info(
                            f"Minerva: cache hit for {info_hash}, skipped Stage-1 metadata (select-file={select_idx}, file={file_name})"
                        )
                        return gid, "downloading", matched_size
                except Exception as exc:
                    log.warning(
                        f"Minerva: cached torrent {info_hash} unusable, falling back to Stage-1: {exc}"
                    )

        if info_hash:
            await _cleanup_aria2_infohash(info_hash)

        # Stage 1: fetch ONLY the .torrent metadata so Aria2 never downloads the full pack.
        gid = await aria2_client.add_uri(
            [magnet],
            options={
                "dir": str(tmp_dir),
                "seed-time": "0",
                "bt-metadata-only": "true",
                "bt-save-metadata": "true",
            },
        )
        return gid, "metadata", 0

    tpath = Path(torrent_path)
    if not tpath.exists():
        raise ValueError("Torrent file missing from disk")

    raw_bytes = tpath.read_bytes()
    parsed_t = parse_torrent_bytes(raw_bytes)
    await _cleanup_aria2_infohash(parsed_t["info_hash"])
    torrent_b64 = base64.b64encode(raw_bytes).decode("ascii")
    gid = await aria2_client.add_torrent(
        torrent_b64,
        options={
            "dir": str(tmp_dir),
            "select-file": str(file_index),
            "seed-time": "0",
            "allow-overwrite": "true",
            "follow-torrent": "false",
        },
    )
    return gid, "downloading", 0


async def start_download(
    torrent_id: str,
    file_index: int,
    platform_folder: str,
    rom_id: int | None = None,
    firmware_id: int | None = None,
) -> dict[str, Any]:
    if firmware_id is not None:
        _safe_firmware_dir(platform_folder)
    else:
        _safe_platform_dir(platform_folder)

    with _get_conn() as conn:
        trow = conn.execute(
            "SELECT torrent_path, source_type FROM torrents WHERE id = ?", (torrent_id,)
        ).fetchone()
        frow = conn.execute(
            """
            SELECT file_name, file_path, size FROM torrent_files
            WHERE torrent_id = ? AND file_index = ?
            """,
            (torrent_id, file_index),
        ).fetchone()
        existing = conn.execute(
            """
            SELECT gid, file_name, platform_folder, rom_id, status
            FROM download_tasks
            WHERE torrent_id = ? AND file_index = ?
              AND status IN ('downloading', 'paused', 'queued')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (torrent_id, file_index),
        ).fetchone()

    if not trow or not frow:
        raise ValueError("Torrent or file index not found")

    if existing:
        return {
            "gid": existing["gid"],
            "file_name": existing["file_name"],
            "platform_folder": existing["platform_folder"],
            "rom_id": existing["rom_id"],
            "status": existing["status"],
        }

    await aria2_client.ensure_running()

    source_type = trow["source_type"] or "torrent"
    full_path = (frow["file_path"] or frow["file_name"] or "").lstrip("./")
    magnet = ""
    info_hash = ""
    if source_type == "online":
        cfg = _require_cloud_config()
        rom_meta = await cloud_archive_minerva.resolve_rom_download_meta(cfg, file_index)
        magnet = (rom_meta.get("magnet") or "").strip()
        if not magnet.startswith("magnet:?"):
            raise ValueError("Minerva Archive did not return a valid magnet link")
        if rom_meta.get("fullPath"):
            full_path = str(rom_meta["fullPath"]).lstrip("./")
        info_hash = _extract_info_hash(magnet)
    else:
        tpath = Path(trow["torrent_path"])
        if not tpath.exists():
            raise ValueError("Torrent file missing from disk")
        parsed_t = parse_torrent_bytes(tpath.read_bytes())
        info_hash = parsed_t["info_hash"].lower()

    now = int(time.time())
    if info_hash and await _has_active_infohash_task(info_hash):
        gid = f"queued-{uuid4().hex[:12]}"
        with _get_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO download_tasks
                    (gid, torrent_id, file_index, file_name, platform_folder, tmp_dir, status, total_length, error, rom_id, firmware_id, stage, full_path, info_hash, magnet, created_at)
                VALUES (?, ?, ?, ?, ?, '', 'queued', ?, '', ?, ?, 'queued', ?, ?, ?, ?)
                """,
                (
                    gid,
                    torrent_id,
                    file_index,
                    frow["file_name"],
                    platform_folder.strip(),
                    int(frow["size"]),
                    rom_id,
                    firmware_id,
                    full_path,
                    info_hash,
                    magnet,
                    now,
                ),
            )
            conn.commit()
        log.info(
            f"Minerva: queued {frow['file_name']} ({gid}) waiting for infoHash {info_hash}"
        )
        return {
            "gid": gid,
            "file_name": frow["file_name"],
            "platform_folder": platform_folder.strip(),
            "rom_id": rom_id,
            "firmware_id": firmware_id,
            "status": "queued",
        }

    tmp_dir = _tmp_base_dir() / uuid4().hex[:12]
    tmp_dir.mkdir(parents=True, exist_ok=True)
    gid, stage, matched_size = await _start_aria2_for_entry(
        source_type=source_type,
        torrent_path=trow["torrent_path"],
        file_index=file_index,
        file_name=frow["file_name"],
        full_path=full_path,
        tmp_dir=tmp_dir,
        magnet=magnet,
        info_hash=info_hash,
    )
    total_len = matched_size if matched_size > 0 else int(frow["size"])

    with _get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO download_tasks
                (gid, torrent_id, file_index, file_name, platform_folder, tmp_dir, status, total_length, error, rom_id, firmware_id, stage, full_path, info_hash, magnet, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'downloading', ?, '', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                gid,
                torrent_id,
                file_index,
                frow["file_name"],
                platform_folder.strip(),
                str(tmp_dir),
                total_len,
                rom_id,
                firmware_id,
                stage,
                full_path,
                info_hash,
                magnet,
                now,
            ),
        )
        conn.commit()

    return {
        "gid": gid,
        "file_name": frow["file_name"],
        "platform_folder": platform_folder.strip(),
        "rom_id": rom_id,
        "firmware_id": firmware_id,
        "status": "downloading",
    }


def _relative_fs_path(platform_fs_slug: str) -> str:
    base = Path(LIBRARY_BASE_PATH)
    if (base / "roms").is_dir():
        return f"roms/{platform_fs_slug}"
    return platform_fs_slug


MINERVA_IDENTITY_PROVIDER = 99


def _canonical_group_id(title: str) -> str:
    """Build a language-independent <=100-char group key for RomIdentityKey."""
    cleaned = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title or "").strip().lower()
    # Normalize trailing/leading English articles ("Zelda, The" <-> "The Zelda")
    cleaned = re.sub(r",\s*(?:the|a|an)$", "", cleaned).strip()
    cleaned = re.sub(r"^(?:the|a|an)\s+", "", cleaned).strip()
    norm = re.sub(r"[^a-z0-9\u4e00-\u9fff\u3040-\u30ff]+", "", cleaned)
    if not norm:
        return ""
    if len(norm) <= 92:
        return f"minerva:{norm}"
    return f"minerva:{hashlib.sha1(norm.encode('utf-8')).hexdigest()}"


def _sync_minerva_sibling_groups(
    session: Any,
    platform_id: int,
    rom_key_pairs: list[tuple[int, str]],
) -> None:
    """Upsert provider=99 RomIdentityKey rows and regroup RomSiblingGroup in-place."""
    from sqlalchemy import select
    from handler.database import sibling_groups
    from models.rom import RomIdentityKey

    if not rom_key_pairs:
        return

    rom_ids = [rid for rid, _ in rom_key_pairs]
    existing_keys = {
        row.rom_id: row
        for row in session.scalars(
            select(RomIdentityKey).where(
                RomIdentityKey.provider == MINERVA_IDENTITY_PROVIDER,
                RomIdentityKey.platform_id == platform_id,
                RomIdentityKey.rom_id.in_(rom_ids),
            )
        ).all()
    }
    changed_ids: list[int] = []
    for rid, pkey in rom_key_pairs:
        if not pkey:
            continue
        cur = existing_keys.get(rid)
        if cur is not None:
            if cur.provider_id == pkey:
                continue
            session.delete(cur)
            session.flush()
        session.add(
            RomIdentityKey(
                provider=MINERVA_IDENTITY_PROVIDER,
                platform_id=platform_id,
                provider_id=pkey,
                rom_id=rid,
            )
        )
        changed_ids.append(rid)

    if changed_ids:
        session.flush()
        sibling_groups.regroup(session, changed_ids)


def _regroup_platform_roms_by_title(session: Any, platform_id: int) -> None:
    """Group ROMs in the same platform sharing any canonical title (zh/en/alias/filename)."""
    from sqlalchemy import select
    from models.rom import Rom

    all_platform_roms = session.execute(
        select(
            Rom.id,
            Rom.name,
            Rom.fs_name_no_tags,
            Rom.fs_name,
            Rom.manual_metadata,
        ).where(Rom.platform_id == platform_id)
    ).all()
    n = len(all_platform_roms)
    if n < 2:
        return
    parent = list(range(n))

    def _uf_find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _uf_union(a: int, b: int) -> None:
        ra, rb = _uf_find(a), _uf_find(b)
        if ra != rb:
            parent[rb] = ra

    token_owner: dict[str, int] = {}
    row_keys: list[str] = []
    for idx, (_rid, rname, rnotags, rfsname, rmanual) in enumerate(all_platform_roms):
        alts = (
            [str(a).strip() for a in (rmanual.get("alternative_names") or []) if str(a).strip()]
            if isinstance(rmanual, dict)
            else []
        )
        cands = [rname or "", rnotags or "", rfsname or "", *alts]
        primary_key = _canonical_group_id(rname or rnotags or rfsname or "")
        row_keys.append(primary_key)
        for cand in cands:
            ck = _canonical_group_id(cand)
            if not ck:
                continue
            owner = token_owner.get(ck)
            if owner is None:
                token_owner[ck] = idx
            else:
                _uf_union(owner, idx)

    comp_buckets: dict[int, list[int]] = {}
    for idx in range(n):
        comp_buckets.setdefault(_uf_find(idx), []).append(idx)

    multi_pairs: list[tuple[int, str]] = []
    for root_idx, idxs in comp_buckets.items():
        if len(idxs) < 2:
            continue
        gkey = row_keys[root_idx] or next((row_keys[i] for i in idxs if row_keys[i]), "")
        if not gkey:
            continue
        for i in idxs:
            multi_pairs.append((all_platform_roms[i][0], gkey))

    if multi_pairs:
        _sync_minerva_sibling_groups(session, platform_id, multi_pairs)


def _extract_region_tags(file_name: str) -> list[str]:
    regions: list[str] = []
    for tag in ("USA", "Japan", "Europe", "Taiwan", "China", "Hong Kong", "Asia", "World"):
        if f"({tag}" in file_name:
            regions.append(tag)
    return regions


async def sync_catalog_to_library(
    platform_id: int,
    path: str,
    name: str = "",
    region: str = "",
    on_progress: Any = None,
    regroup: bool = True,
    out_valid_names: set[str] | None = None,
) -> dict[str, Any]:
    """Import Minerva platform games into RomM `roms` table with missing_from_fs=True."""
    from sqlalchemy import select

    from handler.database import db_platform_handler
    from handler.database.base_handler import sync_session
    from handler.database.roms_handler import FILTER_VALUES_BUMP_KEY
    from handler.filesystem import fs_firmware_handler
    from models.firmware import Firmware
    from models.rom import Rom

    platform = db_platform_handler.get_platform(platform_id)
    if not platform:
        raise ValueError("Platform not found")

    synced = await sync_online_platform(path, name)
    torrent_id = synced["id"]
    libretro_sys = resolve_libretro_system(
        platform_slug=platform.slug,
        fs_slug=platform.fs_slug,
        catalog_name=synced["name"],
        platform_libretro_slug=getattr(platform, "libretro_slug", None),
    )

    search_res = search_files(
        query="",
        torrent_id=torrent_id,
        region=region or None,
        limit=100000,
        offset=0,
    )
    items = search_res["items"]
    exclude_rules = _load_cloud_exclude_rules()
    junk_names: set[str] = set()
    filtered_items: list[dict[str, Any]] = []
    for item in items:
        if _is_cloud_junk_item(item, path, rules=exclude_rules):
            junk_names.add(str(item.get("file_name") or ""))
        else:
            filtered_items.append(item)
    items = filtered_items
    bios_total = sum(
        1
        for item in items
        if _is_cloud_bios_item(item, platform.slug, platform.fs_slug)
    )
    games_total = len(items) - bios_total
    if on_progress is not None:
        try:
            on_progress(0, 0, games_total, bios_total)
        except Exception:
            pass

    rel_fs_path = _relative_fs_path(platform.fs_slug)
    cloud_fs_path = f"{rel_fs_path}/__cloud__"
    fw_rel_path = fs_firmware_handler.get_firmware_fs_structure(
        platform.fs_slug, platform.slug
    )
    def _persist_catalog_sync() -> tuple[int, int, int, int]:
        added_count = 0
        bios_count = 0
        skipped_count = 0
        removed_count = 0
        with sync_session.begin() as session:
            if junk_names:
                from sqlalchemy import delete

                junk_list = list(junk_names)
                for ji in range(0, len(junk_list), 500):
                    del_res = session.execute(
                        delete(Rom).where(
                            Rom.platform_id == platform.id,
                            Rom.missing_from_fs.is_(True),
                            Rom.fs_name.in_(junk_list[ji : ji + 500]),
                        )
                    )
                    removed_count += int(del_res.rowcount or 0)
            from models.rom import compute_full_path_hash

            existing_rows = session.scalars(
                select(Rom.fs_name).where(
                    Rom.platform_id == platform.id,
                    Rom.missing_from_fs.is_(True),
                )
            ).all()
            existing_names = set(existing_rows)

            existing_hashes = set(
                session.scalars(
                    select(Rom.full_path_hash).where(Rom.platform_id == platform.id)
                ).all()
            )

            existing_fw_rows = session.scalars(
                select(Firmware.file_name).where(Firmware.platform_id == platform.id)
            ).all()
            existing_fw_names = set(existing_fw_rows)

            batch: list[Rom] = []
            fw_batch: list[Firmware] = []
            for idx, item in enumerate(items, 1):
                fname = item["file_name"]
                if _is_cloud_bios_item(item, platform.slug, platform.fs_slug):
                    skipped_count += 1
                    if fname not in existing_fw_names:
                        existing_fw_names.add(fname)
                        fw_batch.append(
                            Firmware(
                                platform_id=platform.id,
                                file_name=fname,
                                file_path=fw_rel_path,
                                file_size_bytes=int(item["size"]),
                                crc_hash="",
                                md5_hash="",
                                sha1_hash="",
                                missing_from_fs=True,
                            )
                        )
                        bios_count += 1
                    continue
                if fname in existing_names:
                    skipped_count += 1
                    if idx % 100 == 0 and on_progress is not None:
                        try:
                            on_progress(added_count, bios_count, games_total, bios_total)
                        except Exception:
                            pass
                    continue
                target_hash = compute_full_path_hash(cloud_fs_path, fname)
                if target_hash in existing_hashes:
                    skipped_count += 1
                    if idx % 100 == 0 and on_progress is not None:
                        try:
                            on_progress(added_count, bios_count, games_total, bios_total)
                        except Exception:
                            pass
                    continue
                existing_names.add(fname)
                existing_hashes.add(target_hash)

                rom = Rom(
                    platform_id=platform.id,
                    fs_name=fname,
                    fs_path=cloud_fs_path,
                    fs_size_bytes=int(item["size"]),
                    missing_from_fs=True,
                    url_cover="",
                    regions=_extract_region_tags(fname),
                )
                if not rom.name:
                    rom.name = rom.fs_name_no_tags or rom.fs_name_no_ext or fname
                batch.append(rom)
                added_count += 1

                if len(batch) >= 100:
                    session.add_all(batch)
                    session.flush()
                    batch.clear()
                    if on_progress is not None:
                        try:
                            on_progress(added_count, bios_count, games_total, bios_total)
                        except Exception:
                            pass

            if batch:
                session.add_all(batch)
                session.flush()
            if fw_batch:
                session.add_all(fw_batch)
                session.flush()
            session.info[FILTER_VALUES_BUMP_KEY] = True

            # Auto-group regional/revision variants of the same title in RomM's RomSiblingGroup
            # Links scraped Rom.name, zh-TW aliases, and filename-without-tags so local + cloud ROMs merge cleanly.
            if regroup:
                _regroup_platform_roms_by_title(session, platform.id)

        with _get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO synced_platform_paths (platform_id, path) VALUES (?, ?)",
                (int(platform_id), path),
            )
            conn.commit()
        return added_count, bios_count, skipped_count, removed_count

    added, bios_added, skipped, removed = await asyncio.to_thread(_persist_catalog_sync)

    if regroup:
        try:
            tw_map, cross_aliases = await _ensure_tw_mapping_cache(platform_id=platform.id)
            if tw_map or cross_aliases:
                await asyncio.to_thread(
                    batch_rename_roms_zh,
                    tw_map,
                    platform_id=platform.id,
                    aliases=cross_aliases,
                    preserve_original=True,
                )
        except Exception as exc:
            log.warning(f"Minerva: auto zh-TW alias sync skipped for platform {platform.id}: {exc}")

        try:
            await asyncio.to_thread(_share_existing_covers_for_platform, platform.id)
        except Exception as exc:
            log.warning(f"Minerva: cover share skipped for platform {platform.id}: {exc}")

    if out_valid_names is not None:
        out_valid_names.update(
            str(it.get("file_name") or "") for it in items if it.get("file_name")
        )

    return {
        "platform_id": platform.id,
        "platform_name": platform.custom_name or platform.name,
        "added": added,
        "removed": removed,
        "bios_added": bios_added,
        "skipped": skipped,
        "total_catalog": games_total,
        "total_bios": bios_total,
    }


def get_synced_paths(platform_id: int) -> list[str]:
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT path FROM synced_platform_paths WHERE platform_id = ? ORDER BY path",
            (int(platform_id),),
        ).fetchall()
    return [r["path"] for r in rows]


def list_platform_bindings() -> dict[int, list[str]]:
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT platform_id, path FROM synced_platform_paths ORDER BY platform_id, path"
        ).fetchall()
    out: dict[int, list[str]] = {}
    for r in rows:
        out.setdefault(int(r["platform_id"]), []).append(str(r["path"]))
    return out


def bind_platform_cloud_path(platform_id: int, path: str) -> list[str]:
    cleaned = (path or "").strip()
    if not cleaned:
        raise ValueError("Cloud catalog path is required")
    with _get_conn() as conn:
        conn.execute(
            "DELETE FROM synced_platform_paths WHERE platform_id = ?",
            (int(platform_id),),
        )
        conn.execute(
            "INSERT OR IGNORE INTO synced_platform_paths (platform_id, path) VALUES (?, ?)",
            (int(platform_id), cleaned),
        )
        conn.commit()
    return [cleaned]


def unbind_platform_cloud_path(platform_id: int) -> None:
    with _get_conn() as conn:
        conn.execute(
            "DELETE FROM synced_platform_paths WHERE platform_id = ?",
            (int(platform_id),),
        )
        conn.commit()


def batch_rename_roms_zh(
    names: dict[str, str],
    platform_id: int | None = None,
    aliases: dict[str, list[str]] | None = None,
    preserve_original: bool = True,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Batch-update Rom localized/cross-region aliases (and optionally Rom.name)."""
    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from handler.database.roms_handler import FILTER_VALUES_BUMP_KEY
    from models.rom import Rom, rom_search_titles

    if not names and not aliases:
        return {"updated": 0, "skipped": 0}

    normalized = {k.strip(): v.strip() for k, v in names.items() if k.strip() and v.strip()}
    lower_map = {k.lower(): v for k, v in normalized.items()}
    norm_aliases = {
        k.strip(): [str(a).strip() for a in v if str(a).strip()]
        for k, v in (aliases or {}).items()
        if k.strip() and isinstance(v, list)
    }
    lower_aliases = {k.lower(): v for k, v in norm_aliases.items()}
    updated = 0
    skipped = 0
    updated_roms: list[dict[str, str]] = []
    platform_group_pairs: dict[int, list[tuple[int, str]]] = {}

    with sync_session.begin() as session:
        stmt = select(Rom)
        if platform_id is not None:
            stmt = stmt.where(Rom.platform_id == platform_id)
        roms = session.scalars(stmt).all()
        total_roms = len(roms)
        if progress_cb is not None:
            progress_cb(0, total_roms, 0)
        for idx_rom, rom in enumerate(roms, start=1):
            if progress_cb is not None and (idx_rom % 50 == 0 or idx_rom == total_roms):
                progress_cb(idx_rom, total_roms, updated)
            stem = Path(rom.fs_name).stem if rom.fs_name else ""
            no_tags = (rom.fs_name_no_tags or "").strip()
            candidates = [rom.fs_name or "", stem, no_tags]
            new_name = ""
            for c in candidates:
                if not c:
                    continue
                new_name = normalized.get(c) or lower_map.get(c.lower()) or ""
                if new_name:
                    break

            extra_aliases: list[str] = []
            for c in candidates:
                if not c:
                    continue
                found_a = norm_aliases.get(c) or lower_aliases.get(c.lower())
                if found_a:
                    extra_aliases = found_a
                    break

            if not new_name and not extra_aliases:
                skipped += 1
                continue

            changed = False
            manual = dict(rom.manual_metadata or {})
            raw_alts = [
                str(a).strip()
                for a in (manual.get("alternative_names") or [])
                if str(a).strip()
            ]
            tw_conv = _get_tw_converter()
            existing_alts: list[str] = []
            seen_lower: set[str] = set()
            for a in raw_alts:
                converted_a = _to_tw_text(a, tw_conv) if tw_conv is not None else a
                if converted_a != a:
                    changed = True
                if converted_a and converted_a.lower() not in seen_lower:
                    seen_lower.add(converted_a.lower())
                    existing_alts.append(converted_a)
            merged_alts = list(existing_alts)

            def _add_alt(val: str) -> None:
                nonlocal changed
                clean = val.strip()
                if not clean:
                    return
                if clean.lower() not in seen_lower:
                    seen_lower.add(clean.lower())
                    merged_alts.append(clean)
                    changed = True

            if preserve_original:
                if new_name and new_name != rom.name:
                    _add_alt(new_name)
                for a in extra_aliases:
                    if a != rom.name:
                        _add_alt(a)
            else:
                if rom.name and rom.name != new_name:
                    _add_alt(rom.name)
                for a in extra_aliases:
                    if a != new_name:
                        _add_alt(a)
                if new_name and rom.name != new_name:
                    rom.name = new_name
                    changed = True

            if changed:
                manual["alternative_names"] = merged_alts
                rom.manual_metadata = manual
                rom.search_titles = rom_search_titles(rom)
                updated += 1
                if len(updated_roms) < 30 and new_name:
                    updated_roms.append(
                        {
                            "name": str(rom.name or rom.fs_name or ""),
                            "zh": new_name,
                        }
                    )
            else:
                skipped += 1

            # Also link cross-region variants (e.g. Rockman <-> Mega Man) in RomSiblingGroup
            latin_candidates = [
                c
                for c in [rom.fs_name_no_tags or rom.name or "", *extra_aliases]
                if c and not re.search(r"[\u4e00-\u9fff\u3040-\u30ff]", c)
            ]
            if len(latin_candidates) >= 2:
                canon_keys = sorted(
                    k for k in (_canonical_group_id(c) for c in latin_candidates) if k
                )
                if canon_keys:
                    platform_group_pairs.setdefault(rom.platform_id, []).append(
                        (rom.id, canon_keys[0])
                    )

        touched_pids = {rom.platform_id for rom in roms}
        for pid in touched_pids:
            _regroup_platform_roms_by_title(session, pid)

        if updated > 0:
            session.info[FILTER_VALUES_BUMP_KEY] = True

    for pid in touched_pids:
        try:
            _share_existing_covers_for_platform(pid)
        except Exception:
            pass

    return {"updated": updated, "skipped": skipped, "updated_roms": updated_roms}


def clear_missing_library_roms(platform_id: int, path: str = "") -> int:
    """Delete un-downloaded (missing_from_fs=True) ROM stubs for a platform."""
    from sqlalchemy import delete

    from handler.database.base_handler import sync_session
    from handler.database.roms_handler import FILTER_VALUES_BUMP_KEY
    from models.rom import Rom

    with _get_conn() as conn:
        if path:
            conn.execute(
                "DELETE FROM synced_platform_paths WHERE platform_id = ? AND path = ?",
                (int(platform_id), path),
            )
            remaining = conn.execute(
                "SELECT path FROM synced_platform_paths WHERE platform_id = ?",
                (int(platform_id),),
            ).fetchall()
        else:
            conn.execute(
                "DELETE FROM synced_platform_paths WHERE platform_id = ?",
                (int(platform_id),),
            )
            remaining = []
        conn.commit()

    if remaining:
        return 0

    from models.firmware import Firmware
    from models.rom import Rom

    with sync_session.begin() as session:
        res = session.execute(
            delete(Rom).where(
                Rom.platform_id == platform_id,
                Rom.missing_from_fs.is_(True),
            )
        )
        fw_res = session.execute(
            delete(Firmware).where(
                Firmware.platform_id == platform_id,
                Firmware.missing_from_fs.is_(True),
            )
        )
        session.info[FILTER_VALUES_BUMP_KEY] = True
        return int(res.rowcount or 0) + int(fw_res.rowcount or 0)


def check_rom_availability(rom_id: int) -> bool:
    """Return True if Minerva's local index has a matching file for this ROM."""
    from handler.database import db_rom_handler

    rom = db_rom_handler.get_rom(rom_id)
    if not rom:
        return False
    candidates = [c for c in (rom.fs_name, rom.fs_name_no_ext) if c]
    if not candidates:
        return False
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM torrent_files WHERE file_name = ? LIMIT 1",
            (rom.fs_name,),
        ).fetchone()
        if row:
            return True
        if rom.fs_name_no_ext:
            row2 = conn.execute(
                "SELECT 1 FROM torrent_files WHERE file_name LIKE ? LIMIT 1",
                (f"{rom.fs_name_no_ext}.%",),
            ).fetchone()
            return bool(row2)
    return False


def _find_torrent_file_for_name(
    platform_id: int, file_name: str
) -> tuple[str, int] | None:
    with _get_conn() as conn:
        synced_rows = conn.execute(
            "SELECT path FROM synced_platform_paths WHERE platform_id = ?",
            (platform_id,),
        ).fetchall()
        scoped_tids = [
            f"online:{hashlib.sha1(r['path'].strip().encode('utf-8')).hexdigest()[:16]}"
            for r in synced_rows
        ]
        row = None
        if scoped_tids:
            placeholders = ",".join("?" for _ in scoped_tids)
            row = conn.execute(
                f"""
                SELECT f.torrent_id, f.file_index
                FROM torrent_files f
                WHERE f.torrent_id IN ({placeholders})
                  AND f.file_name = ?
                ORDER BY f.id DESC
                LIMIT 1
                """,
                (*scoped_tids, file_name),
            ).fetchone()
        if not row:
            row = conn.execute(
                """
                SELECT f.torrent_id, f.file_index
                FROM torrent_files f
                WHERE f.file_name = ?
                ORDER BY f.id DESC
                LIMIT 1
                """,
                (file_name,),
            ).fetchone()
    if not row:
        return None
    return str(row["torrent_id"]), int(row["file_index"])


_KNOWN_BIOS_INDEX_CACHE: tuple[dict[str, set[str]], dict[str, set[str]]] | None = None


def _get_known_bios_index() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Return ({slug: {fname_lower}}, {slug: {stem_lower}}) from RomM's known_bios_files.json."""
    global _KNOWN_BIOS_INDEX_CACHE
    if _KNOWN_BIOS_INDEX_CACHE is not None:
        return _KNOWN_BIOS_INDEX_CACHE
    by_name: dict[str, set[str]] = {}
    by_stem: dict[str, set[str]] = {}
    try:
        from handler.fixture_store import KNOWN_BIOS_FILE

        data = json.loads(KNOWN_BIOS_FILE.read_text(encoding="utf-8"))
        for key in data:
            if ":" not in key:
                continue
            plat, fname = key.split(":", 1)
            p_low = plat.strip().lower()
            f_low = fname.strip().lower()
            by_name.setdefault(p_low, set()).add(f_low)
            by_stem.setdefault(p_low, set()).add(Path(f_low).stem)
    except Exception as exc:
        log.warning(f"Minerva: failed to load known_bios_files.json: {exc}")
    _KNOWN_BIOS_INDEX_CACHE = (by_name, by_stem)
    return _KNOWN_BIOS_INDEX_CACHE


_SPOTPASS_JUNK_RE = re.compile(
    r"^([0-9A-Za-z]{16})\s*\(World\)\s*\(\1\)\.[0-9A-Za-z]+$"
)


def _is_cloud_junk_item(
    item: dict[str, Any],
    catalog_path: str = "",
    rules: dict[str, Any] | None = None,
) -> bool:
    """Filter out non-game system telemetry/SpotPass dumps (e.g. 16-char hash IDs)."""
    fname = str(item.get("file_name") or "").strip()
    if not fname:
        return True
    if "spotpass" in (catalog_path or "").lower():
        return True
    if _SPOTPASS_JUNK_RE.match(fname):
        return True
    active_rules = rules or _load_cloud_exclude_rules()
    fname_lower = fname.lower()
    if fname_lower in active_rules.get("exact_names_set", ()):
        return True
    if any(tag in fname_lower for tag in active_rules["substrings"]):
        return True
    if fname_lower.startswith(active_rules["prefixes"]):
        return True
    if fname_lower.endswith(active_rules["suffixes"]):
        return True
    fpath = str(item.get("file_path") or "").replace("\\", "/").lower()
    cat_lower = (catalog_path or "").lower()
    if any(kw in fpath or kw in cat_lower for kw in active_rules["torrent_keywords"]):
        return True
    if fpath:
        parts = [p.strip() for p in fpath.split("/") if p.strip()]
        folder_set = set(active_rules["folders"])
        if any(p in folder_set for p in parts[:-1]):
            return True
    return False


def _is_cloud_bios_item(
    item: dict[str, Any],
    platform_slug: str = "",
    platform_fs_slug: str = "",
) -> bool:
    """Detect BIOS/firmware files across No-Intro/Redump/TOSEC/subfolder/RomM-known-BIOS conventions."""
    fname = str(item.get("file_name") or "").strip()
    if not fname:
        return False
    fname_lower = fname.lower()

    # 1. Explicit BIOS / Firmware tags anywhere in filename
    if any(tag in fname_lower for tag in ("[bios]", "[firmware]", "(bios)", "(firmware)")):
        return True

    # 2. Subfolder path hints (e.g. "BIOS/scph1001.bin", "Firmware/...")
    fpath = str(item.get("file_path") or "").replace("\\", "/").lower()
    if fpath:
        parts = [p.strip() for p in fpath.split("/") if p.strip()]
        if any(
            p in {"bios", "[bios]", "!bios", "_bios", "firmware", "firmwares", "[firmware]"}
            for p in parts[:-1]
        ):
            return True

    # 3. Standalone "bios" word in filename stem (e.g. gba_bios.bin, 7800 BIOS (U).rom, awbios.zip)
    stem_lower = Path(fname_lower).stem
    if re.search(r"(^|[\s._-])bios([\s._-]|$)", stem_lower):
        return True

    # 4. RomM built-in known_bios_files.json (exact filename or archive stem for this platform)
    by_name, by_stem = _get_known_bios_index()
    candidate_slugs = {
        s.strip().lower()
        for s in (platform_slug, platform_fs_slug)
        if s and s.strip()
    }
    try:
        from models.firmware import ARCADE_BIOS_PLATFORMS

        if candidate_slugs & {p.lower() for p in ARCADE_BIOS_PLATFORMS}:
            candidate_slugs.add("arcade")
    except Exception:
        pass
    for slug in candidate_slugs:
        if fname_lower in by_name.get(slug, ()) or stem_lower in by_stem.get(slug, ()):
            return True

    return False


async def start_download_for_rom(rom_id: int) -> dict[str, Any]:
    """Find matching Minerva entry for a missing_from_fs Rom and start Aria2 BT download."""
    from handler.database import db_platform_handler, db_rom_handler

    rom = db_rom_handler.get_rom(rom_id)
    if not rom:
        raise ValueError("ROM not found")
    platform = db_platform_handler.get_platform(rom.platform_id)
    if not platform:
        raise ValueError("Platform not found")

    matched = _find_torrent_file_for_name(rom.platform_id, rom.fs_name)
    if not matched:
        raise ValueError(
            f"找不到「{rom.fs_name}」的 Minerva 索引，請先到「管理遊戲庫 → Minerva 雲端清單」同步此平台清單"
        )

    torrent_id, file_index = matched
    return await start_download(
        torrent_id=torrent_id,
        file_index=file_index,
        platform_folder=platform.fs_slug,
        rom_id=rom.id,
    )


async def start_download_for_firmware(firmware_id: int) -> dict[str, Any]:
    """Find matching Minerva entry for a missing_from_fs Firmware and start Aria2 BT download."""
    from sqlalchemy import select

    from handler.database import db_platform_handler
    from handler.database.base_handler import sync_session
    from models.firmware import Firmware

    with sync_session.begin() as session:
        firmware = session.scalar(select(Firmware).where(Firmware.id == firmware_id))
        if not firmware:
            raise ValueError("Firmware not found")
        platform_id = firmware.platform_id
        fw_file_name = firmware.file_name

    platform = db_platform_handler.get_platform(platform_id)
    if not platform:
        raise ValueError("Platform not found")

    matched = _find_torrent_file_for_name(platform_id, fw_file_name)
    if not matched:
        raise ValueError(
            f"找不到「{fw_file_name}」的雲端索引，請先同步此平台的雲端清單"
        )

    torrent_id, file_index = matched
    return await start_download(
        torrent_id=torrent_id,
        file_index=file_index,
        platform_folder=platform.fs_slug,
        firmware_id=firmware_id,
    )


def _find_downloaded_file(tmp_dir: Path, expected_name: str) -> Path | None:
    if not tmp_dir.exists():
        return None
    for path in tmp_dir.rglob("*"):
        if path.is_file() and path.name == expected_name:
            return path
    files = [
        p
        for p in tmp_dir.rglob("*")
        if p.is_file() and not p.name.endswith((".aria2", ".torrent"))
    ]
    return files[0] if files else None


def _match_torrent_file_index(
    files: list[tuple[int, str, int]],
    file_name: str,
    full_path: str = "",
) -> tuple[int, int] | None:
    target_path = full_path.lstrip("./").strip().lower()
    if target_path:
        for idx, rel_path, size in files:
            norm = rel_path.lstrip("./").strip().lower()
            if norm == target_path or norm.endswith("/" + target_path):
                return idx, size
    for idx, rel_path, size in files:
        if Path(rel_path).name == file_name:
            return idx, size
    lower_name = file_name.lower()
    for idx, rel_path, size in files:
        if Path(rel_path).name.lower() == lower_name:
            return idx, size
    return None


async def _promote_metadata_task(row: sqlite3.Row) -> tuple[str, str, int, str]:
    """Convert completed Stage-1 magnet metadata into a single-file Aria2 torrent task."""
    gid = row["gid"]
    tmp_dir = Path(row["tmp_dir"])
    file_name = row["file_name"]
    full_path = row["full_path"] if "full_path" in row.keys() else ""
    total_len = int(row["total_length"] or 0)

    torrent_files = sorted(tmp_dir.glob("*.torrent")) if tmp_dir.exists() else []
    if not torrent_files:
        return gid, "error", total_len, "Metadata .torrent file not found"

    try:
        torrent_bytes = torrent_files[0].read_bytes()
        parsed = parse_torrent_bytes(torrent_bytes, filename_hint=file_name)
        _save_cached_torrent(parsed["info_hash"], torrent_bytes)
        matched = _match_torrent_file_index(parsed["files"], file_name, full_path)
        if not matched:
            magnet_val = row["magnet"] if "magnet" in row.keys() else ""
            so_idx = _extract_magnet_so_index(magnet_val or "")
            if so_idx is not None and 0 <= so_idx < len(parsed["files"]):
                f_idx, _, f_size = parsed["files"][so_idx]
                matched = (f_idx, f_size)
        if not matched:
            return gid, "error", total_len, f"File {file_name} not found in torrent metadata"
        select_idx, matched_size = matched

        try:
            await aria2_client.force_remove(gid)
        except Aria2Error:
            pass
        try:
            await aria2_client.remove_download_result(gid)
        except Aria2Error:
            pass
        await _cleanup_aria2_infohash(parsed["info_hash"], force_gid=gid)

        torrent_b64 = base64.b64encode(torrent_bytes).decode("ascii")
        new_gid = await aria2_client.add_torrent(
            torrent_b64,
            options={
                "dir": str(tmp_dir),
                "select-file": str(select_idx),
                "seed-time": "0",
                "allow-overwrite": "true",
                "follow-torrent": "false",
            },
        )
        new_total = matched_size if matched_size > 0 else total_len
        with _get_conn() as conn:
            conn.execute(
                """
                UPDATE download_tasks
                SET gid = ?, stage = 'downloading', status = 'downloading', total_length = ?, info_hash = ?, error = ''
                WHERE gid = ?
                """,
                (new_gid, new_total, parsed["info_hash"].lower(), gid),
            )
            conn.commit()
        log.info(
            f"Minerva: promoted metadata {gid} -> {new_gid} (select-file={select_idx}, file={file_name})"
        )
        return new_gid, "downloading", new_total, ""
    except Exception as exc:
        log.error(f"Minerva metadata promote error for {gid}: {exc}")
        return gid, "error", total_len, str(exc)


def _ensure_rom_file_record(
    target_rom_id: int,
    platform_folder: str,
    dest_path: Path,
    file_size: int,
) -> None:
    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from models.rom import RomFile

    rel_fs_path = _relative_fs_path(platform_folder)
    mtime = dest_path.stat().st_mtime
    with sync_session.begin() as session:
        existing = session.scalars(
            select(RomFile).where(
                RomFile.rom_id == target_rom_id,
                RomFile.file_name == dest_path.name,
            )
        ).first()
        if existing:
            existing.file_path = rel_fs_path
            existing.file_size_bytes = file_size
            existing.last_modified = mtime
            existing.missing_from_fs = False
        else:
            session.add(
                RomFile(
                    rom_id=target_rom_id,
                    file_name=dest_path.name,
                    file_path=rel_fs_path,
                    file_size_bytes=file_size,
                    last_modified=mtime,
                    missing_from_fs=False,
                )
            )


def _mark_or_scan_imported_rom(
    rom_id: int | None,
    platform_folder: str,
    dest_path: Path,
) -> None:
    """Mark matching Rom present in DB, or trigger quick platform scan for new ROMs."""
    file_size = dest_path.stat().st_size
    try:
        from handler.database import db_rom_handler

        target_rom_id: int | None = int(rom_id) if rom_id else None
        platform_id: int | None = None

        if target_rom_id is None:
            from sqlalchemy import select
            from handler.database.base_handler import sync_session
            from models.platform import Platform
            from models.rom import Rom

            with sync_session.begin() as session:
                platform = session.scalars(
                    select(Platform).where(Platform.fs_slug == platform_folder)
                ).first()
                if platform:
                    platform_id = platform.id
                    rom = session.scalars(
                        select(Rom).where(
                            Rom.platform_id == platform.id,
                            Rom.fs_name == dest_path.name,
                        )
                    ).first()
                    if rom:
                        target_rom_id = rom.id

        if target_rom_id is not None:
            db_rom_handler.update_rom(
                target_rom_id,
                {"missing_from_fs": False, "fs_size_bytes": file_size},
            )
            _ensure_rom_file_record(target_rom_id, platform_folder, dest_path, file_size)
            try:
                from sqlalchemy import select
                from handler.database.base_handler import sync_session
                from models.rom import Rom

                with sync_session.begin() as session:
                    rrow = session.execute(
                        select(Rom.platform_id, Rom.path_cover_s).where(
                            Rom.id == target_rom_id
                        )
                    ).first()
                if rrow and rrow[0] and not rrow[1]:
                    from endpoints.sockets.scan import scan_platforms
                    from handler.scan.sources import (
                        ScanType,
                        get_enabled_metadata_sources,
                    )

                    sources = get_enabled_metadata_sources()
                    if sources:
                        asyncio.create_task(
                            scan_platforms(
                                platform_ids=[int(rrow[0])],
                                metadata_sources=sources,
                                scan_type=ScanType.QUICK,
                            )
                        )
            except Exception:
                pass
            return

        if platform_id:
            from endpoints.sockets.scan import scan_platforms
            from handler.scan.sources import ScanType, get_enabled_metadata_sources

            sources = get_enabled_metadata_sources()
            if sources:
                asyncio.create_task(
                    scan_platforms(
                        platform_ids=[platform_id],
                        metadata_sources=sources,
                        scan_type=ScanType.QUICK,
                    )
                )
    except Exception as exc:
        log.warning(f"Minerva: could not sync imported rom {dest_path.name}: {exc}")


async def _mark_or_scan_imported_firmware(
    firmware_id: int,
    platform_folder: str,
    dest_path: Path,
) -> None:
    try:
        from sqlalchemy import select

        from handler.database.base_handler import sync_session
        from handler.filesystem import fs_firmware_handler
        from models.firmware import Firmware

        file_size = dest_path.stat().st_size
        fw_rel_path = fs_firmware_handler.get_firmware_fs_structure(platform_folder)
        hashes = await fs_firmware_handler.calculate_file_hashes(
            firmware_path=fw_rel_path,
            file_name=dest_path.name,
        )
        with sync_session.begin() as session:
            fw = session.scalar(select(Firmware).where(Firmware.id == firmware_id))
            if fw is None:
                return
            fw.file_name = dest_path.name
            fw.file_path = fw_rel_path
            fw.file_size_bytes = file_size
            fw.crc_hash = hashes.get("crc_hash", "")
            fw.md5_hash = hashes.get("md5_hash", "")
            fw.sha1_hash = hashes.get("sha1_hash", "")
            fw.missing_from_fs = False
            fw.is_verified = Firmware.verify_file_hashes(
                platform_slug=fw.platform.slug if fw.platform else platform_folder,
                file_name=dest_path.name,
                file_size_bytes=file_size,
                md5_hash=fw.md5_hash,
                sha1_hash=fw.sha1_hash,
                crc_hash=fw.crc_hash,
            )
    except Exception as exc:
        log.warning(f"Minerva: could not sync imported firmware {dest_path.name}: {exc}")


async def _finalize_completed_task(row: sqlite3.Row) -> tuple[str, str]:
    tmp_dir = Path(row["tmp_dir"])
    file_name = row["file_name"]
    platform_folder = row["platform_folder"]
    gid = row["gid"]
    firmware_id = row["firmware_id"] if "firmware_id" in row.keys() else None

    try:
        src = _find_downloaded_file(tmp_dir, file_name)
        if not src or src.stat().st_size <= 0:
            return "error", "Downloaded file missing or empty (0 bytes)"
        dest_dir = (
            _safe_firmware_dir(platform_folder)
            if firmware_id
            else _safe_platform_dir(platform_folder)
        )
        dest_path = dest_dir / src.name
        shutil.move(str(src), str(dest_path))
        shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            await aria2_client.remove_download_result(gid)
        except Aria2Error:
            pass

        if firmware_id:
            await _mark_or_scan_imported_firmware(
                int(firmware_id),
                platform_folder,
                dest_path,
            )
        else:
            rom_id = row["rom_id"] if "rom_id" in row.keys() else None
            _mark_or_scan_imported_rom(
                int(rom_id) if rom_id else None,
                platform_folder,
                dest_path,
            )

        log.info(f"Minerva: imported {dest_path}")
        return "completed", ""
    except Exception as exc:
        log.error(f"Minerva finalize error for {gid}: {exc}")
        return "error", str(exc)


async def _promote_queued_tasks() -> bool:
    """Start the oldest queued task for each infoHash that is now free. Returns True if any promoted."""
    with _get_conn() as conn:
        queued_rows = conn.execute(
            "SELECT * FROM download_tasks WHERE status = 'queued' ORDER BY created_at ASC"
        ).fetchall()
    if not queued_rows:
        return False

    promoted_any = False
    started_hashes: set[str] = set()
    for row in queued_rows:
        ih = (row["info_hash"] or "").strip().lower()
        if ih and (ih in started_hashes or await _has_active_infohash_task(ih)):
            continue
        with _get_conn() as conn:
            trow = conn.execute(
                "SELECT torrent_path, source_type FROM torrents WHERE id = ?",
                (row["torrent_id"],),
            ).fetchone()
        if not trow:
            with _get_conn() as conn:
                conn.execute(
                    "UPDATE download_tasks SET status = 'error', error = ? WHERE gid = ?",
                    ("Torrent entry no longer exists", row["gid"]),
                )
                conn.commit()
            promoted_any = True
            continue

        tmp_dir = _tmp_base_dir() / uuid4().hex[:12]
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            await aria2_client.ensure_running()
            new_gid, stage, matched_size = await _start_aria2_for_entry(
                source_type=trow["source_type"] or "torrent",
                torrent_path=trow["torrent_path"],
                file_index=int(row["file_index"]),
                file_name=row["file_name"],
                full_path=row["full_path"] or "",
                tmp_dir=tmp_dir,
                magnet=row["magnet"] or "",
                info_hash=ih,
            )
            new_total = matched_size if matched_size > 0 else int(row["total_length"] or 0)
            with _get_conn() as conn:
                conn.execute(
                    """
                    UPDATE download_tasks
                    SET gid = ?, tmp_dir = ?, stage = ?, status = 'downloading', total_length = ?, error = ''
                    WHERE gid = ?
                    """,
                    (new_gid, str(tmp_dir), stage, new_total, row["gid"]),
                )
                conn.commit()
            if ih:
                started_hashes.add(ih)
            promoted_any = True
            log.info(
                f"Minerva: promoted queued task {row['gid']} -> {new_gid} ({row['file_name']})"
            )
        except Exception as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            with _get_conn() as conn:
                conn.execute(
                    "UPDATE download_tasks SET status = 'error', error = ? WHERE gid = ?",
                    (str(exc), row["gid"]),
                )
                conn.commit()
            promoted_any = True
            log.error(f"Minerva: failed to promote queued task {row['gid']}: {exc}")

    return promoted_any


async def sync_and_list_tasks(platform_folder: str = "") -> dict[str, Any]:
    aria2_ok = True
    aria2_map: dict[str, dict[str, Any]] = {}
    try:
        active = await aria2_client.tell_active(ARIA2_STATUS_KEYS)
        waiting = await aria2_client.tell_waiting(0, 100, ARIA2_STATUS_KEYS)
        stopped = await aria2_client.tell_stopped(0, 100, ARIA2_STATUS_KEYS)
        for item in [*active, *waiting, *stopped]:
            aria2_map[item["gid"]] = item
    except Aria2Error as exc:
        aria2_ok = False
        log.warning(f"Minerva Aria2 poll warning: {exc}")

    target_platform = platform_folder.strip().lower()
    with _get_conn() as conn:
        if target_platform:
            rows = conn.execute(
                "SELECT * FROM download_tasks WHERE lower(platform_folder) = ? ORDER BY created_at DESC LIMIT 50",
                (target_platform,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM download_tasks ORDER BY created_at DESC LIMIT 50"
            ).fetchall()

    tasks_out: list[dict[str, Any]] = []
    for row in rows:
        gid = row["gid"]
        db_status = row["status"]
        err_msg = row["error"]
        total_len = int(row["total_length"])
        completed_len = total_len if db_status == "completed" else 0
        speed = 0
        connections = 0
        seeders = 0

        a = aria2_map.get(gid)
        stage = row["stage"] if "stage" in row.keys() else "downloading"
        if a and db_status in {"downloading", "paused"}:
            a_status = a.get("status", "active")
            if stage != "metadata":
                total_len = int(a.get("totalLength") or total_len or 0)
                completed_len = int(a.get("completedLength") or 0)
            else:
                completed_len = 0
            speed = int(a.get("downloadSpeed") or 0)
            connections = int(a.get("connections") or 0)
            seeders = int(a.get("numSeeders") or 0)

            if a_status == "complete":
                if stage == "metadata":
                    gid, db_status, total_len, err_msg = await _promote_metadata_task(row)
                    completed_len = 0
                    speed = 0
                    if db_status == "error":
                        with _get_conn() as conn:
                            conn.execute(
                                "UPDATE download_tasks SET status = 'error', error = ? WHERE gid = ?",
                                (err_msg, gid),
                            )
                            conn.commit()
                else:
                    db_status, err_msg = await _finalize_completed_task(row)
                    with _get_conn() as conn:
                        conn.execute(
                            "UPDATE download_tasks SET status = ?, error = ?, total_length = ? WHERE gid = ?",
                            (db_status, err_msg, total_len, gid),
                        )
                        conn.commit()
                    if db_status == "completed":
                        completed_len = total_len
                        speed = 0
            elif a_status == "paused":
                db_status = "paused"
                speed = 0
                with _get_conn() as conn:
                    conn.execute(
                        "UPDATE download_tasks SET status = 'paused' WHERE gid = ?",
                        (gid,),
                    )
                    conn.commit()
            elif a_status == "active" and db_status == "paused":
                db_status = "downloading"
                with _get_conn() as conn:
                    conn.execute(
                        "UPDATE download_tasks SET status = 'downloading' WHERE gid = ?",
                        (gid,),
                    )
                    conn.commit()
            elif a_status == "error":
                db_status = "error"
                err_msg = a.get("errorMessage") or f"Aria2 error {a.get('errorCode', '')}"
                with _get_conn() as conn:
                    conn.execute(
                        "UPDATE download_tasks SET status = 'error', error = ? WHERE gid = ?",
                        (err_msg, gid),
                    )
                    conn.commit()
            elif a_status == "removed":
                db_status = "removed"

        pct = (
            100.0
            if db_status == "completed"
            else (round((completed_len / total_len) * 100, 1) if total_len > 0 else 0.0)
        )
        eta = (
            int((total_len - completed_len) / speed)
            if (db_status == "downloading" and speed > 0 and total_len > completed_len)
            else None
        )

        tasks_out.append(
            {
                "gid": gid,
                "torrent_id": row["torrent_id"],
                "file_index": row["file_index"],
                "file_name": row["file_name"],
                "platform_folder": row["platform_folder"],
                "rom_id": row["rom_id"] if "rom_id" in row.keys() else None,
                "status": db_status,
                "total_length": total_len,
                "completed_length": completed_len,
                "progress_pct": pct,
                "download_speed": speed,
                "connections": connections,
                "num_seeders": seeders,
                "eta_seconds": eta,
                "error": err_msg,
                "created_at": row["created_at"],
            }
        )

    if aria2_ok and await _promote_queued_tasks():
        return await sync_and_list_tasks(platform_folder)

    return {"aria2_connected": aria2_ok, "tasks": tasks_out}


async def pause_task(gid: str) -> dict[str, Any]:
    await aria2_client.ensure_running()
    await aria2_client.force_pause(gid)
    with _get_conn() as conn:
        conn.execute("UPDATE download_tasks SET status = 'paused' WHERE gid = ?", (gid,))
        conn.commit()
    return {"gid": gid, "status": "paused"}


async def resume_task(gid: str) -> dict[str, Any]:
    await aria2_client.ensure_running()
    await aria2_client.unpause(gid)
    with _get_conn() as conn:
        conn.execute(
            "UPDATE download_tasks SET status = 'downloading' WHERE gid = ?", (gid,)
        )
        conn.commit()
    return {"gid": gid, "status": "downloading"}


_ZH_TW_CACHE_PATH = Path(RESOURCES_BASE_PATH) / "minerva" / "zh_tw_mapping.json"
_ZH_TW_CACHE_TTL = 7 * 24 * 3600


def _clean_title_for_tw(raw: str) -> str:
    return re.sub(r"\s*\([^)]*\)", "", raw).strip() or raw


_TW_GAME_GLOSSARY: tuple[tuple[str, str], ...] = (
    ("口袋妖怪", "寶可夢"),
    ("精靈寶可夢", "寶可夢"),
    ("神奇寶貝", "寶可夢"),
    ("塞爾達", "薩爾達"),
    ("馬力歐", "瑪利歐"),
    ("馬里奧", "瑪利歐"),
    ("路易吉", "路易吉"),
    ("森喜剛", "咚奇剛"),
    ("大金剛", "咚奇剛"),
    ("瓦力歐", "瓦利歐"),
    ("瓦里奧", "瓦利歐"),
    ("瓦路易吉", "瓦路易吉"),
    ("密特羅德", "銀河戰士"),
    ("火焰之紋章", "聖火降魔錄"),
    ("火焰紋章", "聖火降魔錄"),
    ("動物之森", "動物森友會"),
    ("斯普拉遁", "斯普拉遁"),
    ("噴射戰士", "斯普拉遁"),
    ("異度之刃", "異度神劍"),
    ("獵天使魔女", "魔兵驚天錄"),
    ("怪物獵人", "魔物獵人"),
    ("生化危機", "惡靈古堡"),
    ("寂靜嶺", "沉默之丘"),
    ("合金裝備", "潛龍諜影"),
    ("鬼泣", "惡魔獵人"),
    ("街頭霸王", "快打旋風"),
    ("拳皇", "格鬥天王"),
    ("侍魂", "侍魂"),
    ("忍者龍劍傳", "忍者外傳"),
    ("索尼克", "音速小子"),
    ("刺蝟索尼克", "音速小子"),
    ("古惑狼", "袋狼"),
    ("瑞奇與叮噹", "拉捷特與克拉克"),
    ("神秘海域", "秘境探險"),
    ("對馬島之魂", "對馬戰鬼"),
    ("使命召喚", "決勝時刻"),
    ("戰地風雲", "戰地風雲"),
    ("極品飛車", "極速快感"),
    ("實況足球", "世界足球競賽"),
    ("黑暗之魂", "黑暗靈魂"),
    ("死細胞", "死亡細胞"),
    ("八方旅人", "歧路旅人"),
    ("勇者斗惡龍", "勇者鬥惡龍"),
    ("最終幻想", "太空戰士"),
)

_TW_CONVERTER_CACHE: Any = False


def _get_tw_converter() -> Any | None:
    global _TW_CONVERTER_CACHE
    if _TW_CONVERTER_CACHE is not False:
        return _TW_CONVERTER_CACHE
    conv = None
    try:
        import opencc  # type: ignore[import-not-found]
        try:
            conv = opencc.OpenCC("s2twp")
        except Exception:
            conv = opencc.OpenCC("s2t")
    except Exception:
        conv = None
    _TW_CONVERTER_CACHE = conv
    return conv


def _to_tw_text(text: str, converter: Any | None) -> str:
    if not text:
        return text
    out = text
    if converter is not None:
        try:
            out = converter.convert(out)
        except Exception:
            pass
    for src_term, tw_term in _TW_GAME_GLOSSARY:
        if src_term in out:
            out = out.replace(src_term, tw_term)
    return out


_ALL_GAMETDB_URLS = [
    "https://www.gametdb.com/wiitdb.zip",
    "https://www.gametdb.com/dstdb.zip",
    "https://www.gametdb.com/3dstdb.zip",
    "https://www.gametdb.com/switchtdb.zip",
    "https://www.gametdb.com/wiiutdb.zip",
]

_PLATFORM_ZH_SOURCES: dict[str, tuple[list[str], list[str]]] = {
    "arcade": (
        ["Arcade - CPS1.csv", "Arcade - CPS2.csv", "Arcade - CPS3.csv", "Arcade - NEOGEO.csv"],
        [],
    ),
    "fbneo": (
        ["Arcade - CPS1.csv", "Arcade - CPS2.csv", "Arcade - CPS3.csv", "Arcade - NEOGEO.csv"],
        [],
    ),
    "fba": (
        ["Arcade - CPS1.csv", "Arcade - CPS2.csv", "Arcade - CPS3.csv", "Arcade - NEOGEO.csv"],
        [],
    ),
    "mame": (
        ["Arcade - CPS1.csv", "Arcade - CPS2.csv", "Arcade - CPS3.csv", "Arcade - NEOGEO.csv"],
        [],
    ),
    "igs": (
        ["Arcade - CPS1.csv", "Arcade - CPS2.csv", "Arcade - CPS3.csv", "Arcade - NEOGEO.csv"],
        [],
    ),
    "pgm": (
        ["Arcade - CPS1.csv", "Arcade - CPS2.csv", "Arcade - CPS3.csv", "Arcade - NEOGEO.csv"],
        [],
    ),
    "cps1": (["Arcade - CPS1.csv"], []),
    "cps2": (["Arcade - CPS2.csv"], []),
    "cps3": (["Arcade - CPS3.csv"], []),
    "neogeo": (["Arcade - NEOGEO.csv"], []),
    "neo-geo": (["Arcade - NEOGEO.csv"], []),
    "3ds": (
        ["Nintendo - Nintendo 3DS.csv", "Nintendo - New Nintendo 3DS.csv"],
        ["https://www.gametdb.com/3dstdb.zip"],
    ),
    "n3ds": (
        ["Nintendo - Nintendo 3DS.csv", "Nintendo - New Nintendo 3DS.csv"],
        ["https://www.gametdb.com/3dstdb.zip"],
    ),
    "new-nintendo-3ds": (
        ["Nintendo - New Nintendo 3DS.csv", "Nintendo - Nintendo 3DS.csv"],
        ["https://www.gametdb.com/3dstdb.zip"],
    ),
    "nds": (["Nintendo - Nintendo DS.csv"], ["https://www.gametdb.com/dstdb.zip"]),
    "nintendo-ds": (["Nintendo - Nintendo DS.csv"], ["https://www.gametdb.com/dstdb.zip"]),
    "dsi": (["Nintendo - Nintendo DS.csv"], ["https://www.gametdb.com/dstdb.zip"]),
    "wii": (["Nintendo - Wii.csv"], ["https://www.gametdb.com/wiitdb.zip"]),
    "wiiu": (["Nintendo - Wii U.csv"], ["https://www.gametdb.com/wiiutdb.zip"]),
    "wii-u": (["Nintendo - Wii U.csv"], ["https://www.gametdb.com/wiiutdb.zip"]),
    "switch": ([], ["https://www.gametdb.com/switchtdb.zip"]),
    "ns": ([], ["https://www.gametdb.com/switchtdb.zip"]),
    "tg16": (
        [
            "NEC - PC Engine - TurboGrafx-16.csv",
            "NEC - PC Engine CD & TurboGrafx CD.csv",
            "NEC - PC Engine SuperGrafx.csv",
        ],
        [],
    ),
    "pc-engine": (
        [
            "NEC - PC Engine - TurboGrafx-16.csv",
            "NEC - PC Engine CD & TurboGrafx CD.csv",
            "NEC - PC Engine SuperGrafx.csv",
        ],
        [],
    ),
    "pce": (
        [
            "NEC - PC Engine - TurboGrafx-16.csv",
            "NEC - PC Engine CD & TurboGrafx CD.csv",
            "NEC - PC Engine SuperGrafx.csv",
        ],
        [],
    ),
    "turbografx-16": (["NEC - PC Engine - TurboGrafx-16.csv"], []),
    "turbografx-cd": (["NEC - PC Engine CD & TurboGrafx CD.csv"], []),
    "pc-engine-cd": (["NEC - PC Engine CD & TurboGrafx CD.csv"], []),
    "supergrafx": (["NEC - PC Engine SuperGrafx.csv"], []),
    "segacd": (["Sega - Mega CD & Sega CD.csv"], []),
    "sega-cd": (["Sega - Mega CD & Sega CD.csv"], []),
    "mega-cd": (["Sega - Mega CD & Sega CD.csv"], []),
    "sms": (["Sega - Master System - Mark III.csv"], []),
    "master-system": (["Sega - Master System - Mark III.csv"], []),
    "fds": (["Nintendo - Family Computer Disk System.csv"], []),
    "family-computer-disk-system": (["Nintendo - Family Computer Disk System.csv"], []),
    "msx": (["Microsoft - MSX.csv", "Microsoft - MSX2.csv"], []),
    "msx2": (["Microsoft - MSX2.csv"], []),
    "ws": (["Bandai - WonderSwan.csv"], []),
    "wonderswan": (["Bandai - WonderSwan.csv"], []),
    "wsc": (["Bandai - WonderSwan Color.csv"], []),
    "wonderswan-color": (["Bandai - WonderSwan Color.csv"], []),
    "ngp": (["SNK - NeoGeo Pocket.csv"], []),
    "neogeo-pocket": (["SNK - NeoGeo Pocket.csv"], []),
    "ngpc": (["SNK - NeoGeo Pocket Color.csv"], []),
    "neogeo-pocket-color": (["SNK - NeoGeo Pocket Color.csv"], []),
}


def _resolve_zh_sources_for_platform(
    platform_id: int | None,
) -> tuple[str, list[str] | None, list[str]]:
    """Resolve (platform_label, target_csv_names_or_None_for_all, target_gametdb_urls)."""
    if platform_id is None:
        return "全部平台", None, list(_ALL_GAMETDB_URLS)

    from sqlalchemy import select
    from handler.database.base_handler import sync_session
    from models.platform import Platform

    with sync_session.begin() as session:
        prow = session.execute(
            select(
                Platform.slug,
                Platform.fs_slug,
                Platform.libretro_slug,
                Platform.name,
                Platform.custom_name,
            ).where(Platform.id == platform_id)
        ).first()

    if not prow:
        return f"#{platform_id}", None, list(_ALL_GAMETDB_URLS)

    pslug, pfsslug, plibretro, pname, pcustom = prow
    label = str(pcustom or pname or pfsslug or pslug or f"#{platform_id}")
    candidates = [
        str(x).strip().lower()
        for x in (pslug, pfsslug, pname)
        if x and str(x).strip()
    ]
    for c in candidates:
        if c in _PLATFORM_ZH_SOURCES:
            csvs, tdbs = _PLATFORM_ZH_SOURCES[c]
            return label, list(csvs), list(tdbs)

    libretro_sys = resolve_libretro_system(
        platform_slug=pslug or "",
        fs_slug=pfsslug or "",
        catalog_name=pname or "",
        platform_libretro_slug=plibretro,
    )
    if libretro_sys:
        return label, [f"{libretro_sys}.csv"], []

    return label, None, list(_ALL_GAMETDB_URLS)


def _parse_rom_name_cn_csv(
    raw: str,
    converter: Any | None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    import csv

    mapping: dict[str, str] = {}
    tw_to_en_titles: dict[str, list[str]] = {}
    cross_aliases: dict[str, list[str]] = {}

    reader = csv.reader(raw.splitlines())
    header = next(reader, None)
    is_arcade_3col = bool(
        header and len(header) >= 3 and header[0].strip().lower() == "mame name"
    )
    for row in reader:
        if is_arcade_3col:
            if len(row) < 3:
                continue
            mame_key, en_name, cn_name = row[0].strip(), row[1].strip(), row[2].strip()
            if not cn_name:
                continue
            tw_name = _to_tw_text(cn_name, converter)
            if mame_key:
                mapping[mame_key] = tw_name
            if en_name:
                mapping[en_name] = tw_name
                no_tags = _clean_title_for_tw(en_name)
                if no_tags and no_tags not in mapping:
                    mapping[no_tags] = tw_name
                if no_tags:
                    lst = tw_to_en_titles.setdefault(tw_name, [])
                    if no_tags not in lst:
                        lst.append(no_tags)
            continue
        if len(row) < 2:
            continue
        en_name, cn_name = row[0].strip(), row[1].strip()
        if not en_name or not cn_name or en_name.lower() in {"name en", "en"}:
            continue
        tw_name = _to_tw_text(cn_name, converter)
        mapping[en_name] = tw_name
        no_tags = _clean_title_for_tw(en_name)
        if no_tags and no_tags not in mapping:
            mapping[no_tags] = tw_name
        if no_tags:
            lst = tw_to_en_titles.setdefault(tw_name, [])
            if no_tags not in lst:
                lst.append(no_tags)

    for k, tw_name in list(mapping.items()):
        peers = tw_to_en_titles.get(tw_name, [])
        if len(peers) > 1:
            k_clean = _clean_title_for_tw(k)
            others = [p for p in peers if p != k and p != k_clean][:8]
            if others:
                cross_aliases[k] = others

    return mapping, cross_aliases


def _parse_gametdb_zip(
    content: bytes,
    converter: Any | None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    import io
    import xml.etree.ElementTree as ET
    import zipfile

    mapping: dict[str, str] = {}
    cross_aliases: dict[str, list[str]] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        xml_names = [n for n in zf.namelist() if n.endswith(".xml")]
        if not xml_names:
            return mapping, cross_aliases
        with zf.open(xml_names[0]) as xf:
            root = ET.parse(xf).getroot()
            for game in root.findall("game"):
                loc_titles: dict[str, str] = {}
                for loc in game.findall("locale"):
                    lang = (loc.attrib.get("lang") or "").upper()
                    t_el = loc.find("title")
                    if t_el is not None and t_el.text and t_el.text.strip():
                        loc_titles[lang] = t_el.text.strip()
                tw_title = loc_titles.get("ZHTW") or loc_titles.get("ZHCN")
                if tw_title and "ZHTW" not in loc_titles:
                    tw_title = _to_tw_text(tw_title, converter)
                all_titles = list(dict.fromkeys(loc_titles.values()))
                for code in ("EN", "US", "JA", "KO", "FR", "DE", "ES"):
                    t = loc_titles.get(code)
                    if not t:
                        continue
                    if tw_title:
                        mapping.setdefault(t, tw_title)
                    others = [x for x in all_titles if x != t][:8]
                    if others:
                        cur = cross_aliases.setdefault(t, [])
                        for a in others:
                            if a not in cur:
                                cur.append(a)
    return mapping, cross_aliases


def _diff_source_mapping(
    source_name: str,
    old_map: dict[str, str],
    new_map: dict[str, str],
) -> tuple[int, int, list[dict[str, str]]]:
    """Return (added_count, updated_count, sample_entries) between old and new mapping."""
    if not old_map:
        return len(new_map), 0, []
    added_count = 0
    updated_count = 0
    updated_samples: list[dict[str, str]] = []
    added_samples: list[dict[str, str]] = []
    for k, new_v in new_map.items():
        if k not in old_map:
            added_count += 1
            if len(added_samples) < 20:
                added_samples.append(
                    {"source": source_name, "key": k, "old": "", "new": new_v, "type": "added"}
                )
        elif old_map[k] != new_v:
            updated_count += 1
            if len(updated_samples) < 40:
                updated_samples.append(
                    {
                        "source": source_name,
                        "key": k,
                        "old": old_map[k],
                        "new": new_v,
                        "type": "updated",
                    }
                )
    return added_count, updated_count, (updated_samples + added_samples)[:50]


async def _ensure_tw_mapping_cache(
    force_refresh: bool = False,
    platform_id: int | None = None,
) -> tuple[dict[str, str], dict[str, list[str]]]:
    mapping, cross_aliases, _meta = await _ensure_tw_mapping_cache_with_meta(
        force_refresh=force_refresh,
        check_source_update=False,
        platform_id=platform_id,
    )
    return mapping, cross_aliases


async def _ensure_tw_mapping_cache_with_meta(
    force_refresh: bool = False,
    check_source_update: bool = False,
    platform_id: int | None = None,
    source_progress_cb: Any = None,
) -> tuple[dict[str, str], dict[str, list[str]], dict[str, Any]]:
    """Load per-platform or full zh-TW mapping, checking per-file SHA/ETag when requested."""
    platform_label, target_csvs, target_tdb_urls = await asyncio.to_thread(
        _resolve_zh_sources_for_platform, platform_id
    )

    cached_data: dict[str, Any] = {}
    if _ZH_TW_CACHE_PATH.is_file():
        try:
            cached_data = json.loads(_ZH_TW_CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            cached_data = {}

    sources: dict[str, dict[str, Any]] = {}
    if isinstance(cached_data.get("sources"), dict):
        sources = dict(cached_data["sources"])

    converter = _get_tw_converter()
    need_reconvert_cache = (
        converter is not None
        and bool(sources)
        and str(cached_data.get("converter") or "") != "s2twp_tw1"
    )
    if need_reconvert_cache:
        for src_entry in sources.values():
            if not isinstance(src_entry, dict):
                continue
            m_old = src_entry.get("mapping")
            if isinstance(m_old, dict):
                src_entry["mapping"] = {
                    k: _to_tw_text(str(v), converter) for k, v in m_old.items()
                }
            a_old = src_entry.get("aliases")
            if isinstance(a_old, dict):
                src_entry["aliases"] = {
                    k: [_to_tw_text(str(x), converter) for x in v]
                    for k, v in a_old.items()
                    if isinstance(v, list)
                }

    # Fast path: no remote check requested and we already have cache
    if not force_refresh and not check_source_update and cached_data:
        if sources:
            if need_reconvert_cache:
                _ZH_TW_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                _ZH_TW_CACHE_PATH.write_text(
                    json.dumps(
                        {
                            "version": 2,
                            "converter": "s2twp_tw1",
                            "source_pushed_at": str(cached_data.get("source_pushed_at") or ""),
                            "fetched_at": int(cached_data.get("fetched_at") or 0),
                            "sources": sources,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            merged_map: dict[str, str] = {}
            merged_aliases: dict[str, list[str]] = {}
            selected_keys = (
                list(sources.keys())
                if target_csvs is None
                else [k for k in [*target_csvs, *target_tdb_urls] if k in sources]
            )
            if selected_keys or target_csvs is not None:
                for key in selected_keys:
                    src_entry = sources.get(key) or {}
                    merged_map.update(src_entry.get("mapping") or {})
                    for ak, av in (src_entry.get("aliases") or {}).items():
                        cur = merged_aliases.setdefault(ak, [])
                        for a in av:
                            if a not in cur:
                                cur.append(a)
                return (
                    merged_map,
                    merged_aliases,
                    {
                        "source_pushed_at": str(cached_data.get("source_pushed_at") or ""),
                        "fetched_at": int(cached_data.get("fetched_at") or 0),
                        "source_updated": False,
                        "platform_label": platform_label,
                        "checked_sources": selected_keys,
                        "updated_sources": [],
                    },
                )
        elif cached_data.get("mapping"):
            return (
                cached_data.get("mapping", {}),
                cached_data.get("aliases", {}),
                {
                    "source_pushed_at": str(cached_data.get("source_pushed_at") or ""),
                    "fetched_at": int(cached_data.get("fetched_at") or 0),
                    "source_updated": False,
                    "platform_label": platform_label,
                    "checked_sources": [],
                    "updated_sources": [],
                },
            )

    now_ts = int(time.time())
    checked_sources: list[str] = []
    updated_sources: list[str] = []
    diff_added = 0
    diff_updated = 0
    diff_entries: list[dict[str, str]] = []
    remote_date = ""

    async with httpx2.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        # 1. Check yingw/rom-name-cn per-file SHAs
        want_csvs = target_csvs is None or len(target_csvs) > 0
        matched_csv_names: list[str] = []
        if want_csvs:
            try:
                resp = await client.get(
                    "https://api.github.com/repos/yingw/rom-name-cn/contents",
                    headers={
                        "User-Agent": "RomM-ZH-Tool/1.0",
                        "Accept": "application/vnd.github+json",
                    },
                )
                resp.raise_for_status()
                items = resp.json()
                by_lower: dict[str, dict[str, str]] = {}
                for it in items:
                    if (
                        isinstance(it, dict)
                        and str(it.get("name", "")).endswith(".csv")
                        and it.get("download_url")
                    ):
                        name_str = str(it["name"])
                        by_lower[name_str.lower()] = {
                            "name": name_str,
                            "sha": str(it.get("sha") or ""),
                            "download_url": str(it["download_url"]),
                        }

                if target_csvs is None:
                    selected_csv_infos = list(by_lower.values())
                else:
                    selected_csv_infos = [
                        by_lower[c.lower()]
                        for c in target_csvs
                        if c.lower() in by_lower
                    ]

                total_sources_count = len(selected_csv_infos) + len(target_tdb_urls)
                source_step = 0
                for info in selected_csv_infos:
                    cname = info["name"]
                    source_step += 1
                    if source_progress_cb is not None:
                        source_progress_cb(
                            source_step,
                            total_sources_count,
                            cname.removesuffix(".csv"),
                        )
                    csha = info["sha"]
                    dl_url = info["download_url"]
                    matched_csv_names.append(cname)
                    checked_sources.append(cname)
                    prev = sources.get(cname) or {}
                    if (
                        not force_refresh
                        and prev
                        and csha
                        and prev.get("sha") == csha
                        and prev.get("mapping") is not None
                    ):
                        continue
                    try:
                        r = await client.get(dl_url, headers={"User-Agent": "RomM-ZH-Tool/1.0"})
                        r.raise_for_status()
                        raw = r.content.decode("utf-8-sig", "replace")
                        m_part, a_part = _parse_rom_name_cn_csv(raw, converter)
                        old_part = prev.get("mapping") or {}
                        if old_part:
                            d_add, d_upd, d_samples = _diff_source_mapping(cname, old_part, m_part)
                            diff_added += d_add
                            diff_updated += d_upd
                            if len(diff_entries) < 50:
                                diff_entries.extend(d_samples[: 50 - len(diff_entries)])
                        sources[cname] = {
                            "sha": csha,
                            "fetched_at": now_ts,
                            "mapping": m_part,
                            "aliases": a_part,
                        }
                        updated_sources.append(cname)
                    except Exception as exc:
                        log.debug(f"Minerva: skip rom-name-cn CSV {dl_url}: {exc}")

                # Fetch last commit date for the specific platform CSV (or repo if all)
                try:
                    if target_csvs is not None and len(matched_csv_names) >= 1:
                        r_commit = await client.get(
                            "https://api.github.com/repos/yingw/rom-name-cn/commits",
                            params={"path": matched_csv_names[0], "per_page": 1},
                            headers={
                                "User-Agent": "RomM-ZH-Tool/1.0",
                                "Accept": "application/vnd.github+json",
                            },
                        )
                        if r_commit.status_code == 200 and isinstance(r_commit.json(), list) and r_commit.json():
                            remote_date = str(
                                ((r_commit.json()[0].get("commit") or {}).get("committer") or {}).get("date")
                                or ""
                            )
                    elif target_csvs is None:
                        r_repo = await client.get(
                            "https://api.github.com/repos/yingw/rom-name-cn",
                            headers={
                                "User-Agent": "RomM-ZH-Tool/1.0",
                                "Accept": "application/vnd.github+json",
                            },
                        )
                        if r_repo.status_code == 200:
                            remote_date = str(r_repo.json().get("pushed_at") or "")
                except Exception:
                    pass
            except Exception as exc:
                log.warning(f"Minerva: failed fetching yingw/rom-name-cn: {exc}")

        # 2. Check GameTDB per-platform ZIPs via ETag / Last-Modified
        tdb_total = max(
            len(target_tdb_urls),
            locals().get("total_sources_count", len(target_tdb_urls)),
        )
        tdb_step = locals().get("source_step", 0)
        for zurl in target_tdb_urls:
            zname = zurl.rsplit("/", 1)[-1]
            tdb_step += 1
            if source_progress_cb is not None:
                source_progress_cb(tdb_step, tdb_total, f"GameTDB ({zname})")
            checked_sources.append(zname)
            prev = sources.get(zurl) or {}
            need_download = force_refresh or not prev or prev.get("mapping") is None
            remote_etag = ""
            remote_lm = ""
            if not need_download and check_source_update:
                try:
                    rh = await client.head(zurl, headers={"User-Agent": "RomM-ZH-Tool/1.0"})
                    if rh.status_code == 200:
                        remote_etag = str(rh.headers.get("etag") or "")
                        remote_lm = str(rh.headers.get("last-modified") or "")
                        if (remote_etag and remote_etag != prev.get("etag")) or (
                            remote_lm and remote_lm != prev.get("last_modified")
                        ):
                            need_download = True
                except Exception:
                    pass
            if not need_download:
                continue
            try:
                r = await client.get(zurl, headers={"User-Agent": "RomM-ZH-Tool/1.0"})
                r.raise_for_status()
                m_part, a_part = _parse_gametdb_zip(r.content, converter)
                zname = zurl.rsplit("/", 1)[-1]
                old_part = prev.get("mapping") or {}
                if old_part:
                    d_add, d_upd, d_samples = _diff_source_mapping(zname, old_part, m_part)
                    diff_added += d_add
                    diff_updated += d_upd
                    if len(diff_entries) < 50:
                        diff_entries.extend(d_samples[: 50 - len(diff_entries)])
                sources[zurl] = {
                    "etag": str(r.headers.get("etag") or remote_etag),
                    "last_modified": str(r.headers.get("last-modified") or remote_lm),
                    "fetched_at": now_ts,
                    "mapping": m_part,
                    "aliases": a_part,
                }
                updated_sources.append(zname)
            except Exception as exc:
                log.debug(f"Minerva: skip GameTDB {zurl}: {exc}")

    # Merge only the sources belonging to the requested platform (or all if platform_id is None)
    merged_mapping: dict[str, str] = {}
    merged_aliases: dict[str, list[str]] = {}
    if target_csvs is None:
        selected_keys = list(sources.keys())
    else:
        selected_keys = [k for k in [*matched_csv_names, *target_csvs, *target_tdb_urls] if k in sources]
        # deduplicate preserving order
        selected_keys = list(dict.fromkeys(selected_keys))

    for key in selected_keys:
        src_entry = sources.get(key) or {}
        merged_mapping.update(src_entry.get("mapping") or {})
        for ak, av in (src_entry.get("aliases") or {}).items():
            cur = merged_aliases.setdefault(ak, [])
            for a in av:
                if a not in cur:
                    cur.append(a)

    final_pushed_at = remote_date or str(cached_data.get("source_pushed_at") or "")
    if sources:
        _ZH_TW_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _ZH_TW_CACHE_PATH.write_text(
            json.dumps(
                {
                    "version": 2,
                    "converter": "s2twp_tw1" if converter is not None else "none",
                    "source_pushed_at": final_pushed_at,
                    "fetched_at": now_ts,
                    "sources": sources,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return (
        merged_mapping,
        merged_aliases,
        {
            "source_pushed_at": final_pushed_at,
            "fetched_at": now_ts,
            "source_updated": bool(updated_sources),
            "platform_label": platform_label,
            "checked_sources": checked_sources,
            "updated_sources": updated_sources,
            "diff_added": diff_added,
            "diff_updated": diff_updated,
            "diff_entries": diff_entries,
        },
    )


_zh_sync_state: dict[str, Any] = {
    "running": False,
    "phase": "idle",
    "current": 0,
    "total": 0,
    "current_source": "",
    "updated": 0,
    "skipped": 0,
    "dictionary_entries": 0,
    "source_pushed_at": "",
    "fetched_at": 0,
    "source_updated": False,
    "platform_label": "",
    "checked_sources": [],
    "updated_sources": [],
    "diff_added": 0,
    "diff_updated": 0,
    "diff_entries": [],
    "updated_roms": [],
    "error": "",
}
_zh_sync_task: asyncio.Task[None] | None = None


def get_sync_tw_names_status() -> dict[str, Any]:
    out = dict(_zh_sync_state)
    if not out.get("source_pushed_at") and _ZH_TW_CACHE_PATH.is_file():
        try:
            cached = json.loads(_ZH_TW_CACHE_PATH.read_text(encoding="utf-8"))
            out["source_pushed_at"] = str(cached.get("source_pushed_at") or "")
            out["fetched_at"] = int(cached.get("fetched_at") or 0)
            if not out.get("dictionary_entries"):
                if isinstance(cached.get("sources"), dict):
                    out["dictionary_entries"] = sum(
                        len((v or {}).get("mapping") or {})
                        for v in cached["sources"].values()
                    )
                else:
                    out["dictionary_entries"] = len(cached.get("mapping") or {})
        except Exception:
            pass
    return out


async def _run_sync_tw_names_job(
    platform_id: int | None = None,
    overwrite_name: bool = False,
    force_refresh: bool = False,
    check_update: bool = True,
) -> None:
    try:
        _zh_sync_state.update(
            {
                "running": True,
                "phase": "fetching_dict",
                "current": 0,
                "total": 0,
                "current_source": "",
                "updated": 0,
                "skipped": 0,
                "dictionary_entries": 0,
                "source_updated": False,
                "platform_label": "",
                "checked_sources": [],
                "updated_sources": [],
                "diff_added": 0,
                "diff_updated": 0,
                "diff_entries": [],
                "updated_roms": [],
                "error": "",
            }
        )

        def _on_source_progress(cur: int, tot: int, src_name: str) -> None:
            _zh_sync_state["current"] = cur
            _zh_sync_state["total"] = tot
            _zh_sync_state["current_source"] = src_name

        tw_map, cross_aliases, meta = await _ensure_tw_mapping_cache_with_meta(
            force_refresh=force_refresh,
            check_source_update=check_update,
            platform_id=platform_id,
            source_progress_cb=_on_source_progress,
        )
        _zh_sync_state["dictionary_entries"] = len(tw_map)
        _zh_sync_state["source_pushed_at"] = meta.get("source_pushed_at", "")
        _zh_sync_state["fetched_at"] = meta.get("fetched_at", 0)
        _zh_sync_state["source_updated"] = bool(meta.get("source_updated", False))
        _zh_sync_state["platform_label"] = str(meta.get("platform_label") or "")
        _zh_sync_state["checked_sources"] = list(meta.get("checked_sources") or [])
        _zh_sync_state["updated_sources"] = list(meta.get("updated_sources") or [])
        _zh_sync_state["diff_added"] = int(meta.get("diff_added") or 0)
        _zh_sync_state["diff_updated"] = int(meta.get("diff_updated") or 0)
        _zh_sync_state["diff_entries"] = list(meta.get("diff_entries") or [])
        _zh_sync_state["phase"] = "matching"

        def _on_progress(cur: int, tot: int, upd: int) -> None:
            _zh_sync_state["current"] = cur
            _zh_sync_state["total"] = tot
            _zh_sync_state["updated"] = upd

        res = await asyncio.to_thread(
            batch_rename_roms_zh,
            tw_map,
            platform_id,
            cross_aliases,
            not overwrite_name,
            _on_progress,
        )
        _zh_sync_state.update(
            {
                "running": False,
                "phase": "done",
                "current": _zh_sync_state.get("total", 0),
                "updated": res.get("updated", 0),
                "skipped": res.get("skipped", 0),
                "updated_roms": list(res.get("updated_roms") or []),
                "dictionary_entries": len(tw_map),
                "error": "",
            }
        )
    except Exception as exc:
        log.error(f"Minerva: zh-TW background sync failed: {exc}")
        _zh_sync_state.update(
            {
                "running": False,
                "phase": "error",
                "error": str(exc),
            }
        )


async def start_sync_tw_names(
    platform_id: int | None = None,
    overwrite_name: bool = False,
    force_refresh: bool = False,
    check_update: bool = True,
) -> dict[str, Any]:
    """Start background zh-TW + cross-region alias sync if not already running."""
    global _zh_sync_task
    if _zh_sync_task is not None and not _zh_sync_task.done():
        return get_sync_tw_names_status()
    _zh_sync_state.update(
        {
            "running": True,
            "phase": "fetching_dict",
            "current": 0,
            "total": 0,
            "updated": 0,
            "skipped": 0,
            "source_updated": False,
            "error": "",
        }
    )
    _zh_sync_task = asyncio.create_task(
        _run_sync_tw_names_job(
            platform_id=platform_id,
            overwrite_name=overwrite_name,
            force_refresh=force_refresh,
            check_update=check_update,
        )
    )
    return get_sync_tw_names_status()


async def sync_tw_names_from_open_source(
    platform_id: int | None = None,
    overwrite_name: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch/use cached zh-TW + cross-region dictionary and apply to RomM library."""
    tw_map, cross_aliases = await _ensure_tw_mapping_cache(
        force_refresh=force_refresh,
        platform_id=platform_id,
    )
    res = batch_rename_roms_zh(
        tw_map,
        platform_id=platform_id,
        aliases=cross_aliases,
        preserve_original=not overwrite_name,
    )
    res["dictionary_entries"] = len(tw_map)
    return res


async def cancel_task(gid: str) -> bool:
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM download_tasks WHERE gid = ?", (gid,)
        ).fetchone()
        if not row:
            return False

    is_queued = gid.startswith("queued-") or row["status"] == "queued"
    if not is_queued:
        try:
            await aria2_client.force_remove(gid)
        except Aria2Error:
            pass
        try:
            await aria2_client.remove_download_result(gid)
        except Aria2Error:
            pass
        if row["tmp_dir"]:
            shutil.rmtree(Path(row["tmp_dir"]), ignore_errors=True)

    with _get_conn() as conn:
        conn.execute("DELETE FROM download_tasks WHERE gid = ?", (gid,))
        conn.commit()

    if not is_queued:
        try:
            await _promote_queued_tasks()
        except Exception as exc:
            log.warning(f"Minerva: promote after cancel failed: {exc}")
    return True


async def clear_finished_tasks(scope: str = "completed") -> int:
    """Remove finished download task records (completed, error, or both) from history."""
    if scope == "error":
        target_statuses = ("error",)
    elif scope == "finished":
        target_statuses = ("completed", "error")
    else:
        target_statuses = ("completed",)

    placeholders = ",".join("?" for _ in target_statuses)
    with _get_conn() as conn:
        rows = conn.execute(
            f"SELECT gid FROM download_tasks WHERE status IN ({placeholders})",
            target_statuses,
        ).fetchall()

    gids = [str(r["gid"]) for r in rows if r["gid"]]
    for gid in gids:
        if not gid.startswith("queued-"):
            try:
                await aria2_client.remove_download_result(gid)
            except Aria2Error:
                pass

    if not gids:
        return 0

    with _get_conn() as conn:
        cur = conn.execute(
            f"DELETE FROM download_tasks WHERE status IN ({placeholders})",
            target_statuses,
        )
        conn.commit()
        return int(cur.rowcount or len(gids))
