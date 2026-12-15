#!/usr/bin/env python3
"""Migrate `minerva_covers/` into RomM native `resources/` and remove old cover cache files.

Run inside the RomM container on your NAS:
  docker exec -i <romm_container_name> python3 - < migrate_minerva_covers_to_resources.py
"""

from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
import os
from pathlib import Path
import sys

for candidate in (
    Path("/backend"),
    Path("/romm/backend"),
    Path("/app/backend"),
    Path(__file__).resolve().parents[1],
):
    if candidate.is_dir() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
        break


async def main() -> None:
    from sqlalchemy import or_, select
    from sqlalchemy.orm import joinedload

    from handler import minerva_handler
    from handler.database.base_handler import sync_session
    from handler.filesystem import fs_resource_handler
    from models.platform import Platform
    from models.rom import Rom

    covers_dir = minerva_handler._covers_dir()
    print(f"[1/5] Covers cache dir: {covers_dir}", flush=True)

    with sync_session.begin() as session:
        platforms = session.execute(
            select(Platform.id, Platform.name).order_by(Platform.id)
        ).all()
    print(f"[2/5] Found {len(platforms)} platforms. Migrating covers to native resources/...", flush=True)

    migrated = 0
    shared = 0
    failed = 0

    for p_idx, (pid, pname) in enumerate(platforms, start=1):
        with sync_session.begin() as session:
            rows = session.execute(
                select(Rom.id, Rom.url_cover).where(
                    Rom.platform_id == pid,
                    Rom.url_cover.like("/api/minerva/cover%"),
                    or_(Rom.path_cover_s.is_(None), Rom.path_cover_s == ""),
                )
            ).all()

        print(f"  -> [{p_idx}/{len(platforms)}] {pname} (id={pid}): checking {len(rows)} cloud ROMs...", flush=True)
        p_migrated = 0

        for r_idx, (rid, ucov) in enumerate(rows, start=1):
            parsed = minerva_handler._parse_minerva_cover_url(ucov or "")
            if not parsed:
                continue
            sys_name, fname = parsed
            stem = minerva_handler._libretro_sanitize_stem(fname)
            key = hashlib.sha1(f"v3:{sys_name}/{stem}".encode("utf-8")).hexdigest()
            cached = minerva_handler._find_cached_cover(covers_dir, key)
            if cached is None or not cached.is_file():
                continue
            try:
                content = cached.read_bytes()
                ext = (
                    cached.suffix.lstrip(".")
                    or minerva_handler._detect_image_ext(content).lstrip(".")
                    or "png"
                )
                with sync_session.begin() as session:
                    rom = session.scalar(
                        select(Rom).options(joinedload(Rom.platform)).where(Rom.id == rid)
                    )
                    if rom is None:
                        continue
                    path_cover_l, path_cover_s = await fs_resource_handler.store_artwork(
                        rom, BytesIO(content), ext
                    )
                    if path_cover_s or path_cover_l:
                        if path_cover_s:
                            rom.path_cover_s = path_cover_s
                        if path_cover_l:
                            rom.path_cover_l = path_cover_l
                        rom.has_cover = True
                        if rom.url_cover and rom.url_cover.startswith("/api/minerva/cover"):
                            rom.url_cover = ""
                        migrated += 1
                        p_migrated += 1
                        if p_migrated % 100 == 0:
                            print(f"     ... {pname}: migrated {p_migrated}/{len(rows)}", flush=True)
            except Exception as exc:
                failed += 1
                print(f"  ! Failed rom {rid}: {exc}", flush=True)

        # Regroup siblings and share existing covers across local & cloud ROMs
        p_shared = 0
        try:
            with sync_session.begin() as session:
                if hasattr(minerva_handler, "_regroup_platform_roms_by_title"):
                    minerva_handler._regroup_platform_roms_by_title(session, pid)
            if hasattr(minerva_handler, "_share_existing_covers_for_platform"):
                p_shared = minerva_handler._share_existing_covers_for_platform(pid)
                shared += p_shared
        except Exception as exc:
            print(f"  ! Regroup/share warning on platform {pid}: {exc}", flush=True)
        print(f"     ✓ {pname}: migrated={p_migrated}, shared={p_shared}", flush=True)

    print(f"[3/5] Migrated {migrated} covers, shared {shared} sibling covers (failed: {failed}).", flush=True)

    # Clean up old image files in minerva_covers/
    removed_files = 0
    freed_bytes = 0
    if covers_dir.is_dir():
        for p in covers_dir.iterdir():
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                try:
                    freed_bytes += p.stat().st_size
                    p.unlink()
                    removed_files += 1
                except OSError:
                    pass

    freed_mb = freed_bytes / (1024 * 1024)
    print(f"[4/5] Removed {removed_files} old minerva_covers files ({freed_mb:.2f} MB freed).")

    # Clean up unreferenced duplicate cover files under resources/roms/<pid>/<rid>/cover/
    with sync_session.begin() as session:
        ref_rows = session.execute(
            select(Rom.path_cover_s, Rom.path_cover_l)
        ).all()
    referenced = {
        p.strip("/")
        for row in ref_rows
        for p in row
        if p and str(p).strip()
    }
    res_root = Path(fs_resource_handler.base_path) / "roms"
    dup_removed = 0
    dup_bytes = 0
    if res_root.is_dir():
        for cover_dir in res_root.glob("*/*/cover"):
            if not cover_dir.is_dir():
                continue
            for f in cover_dir.iterdir():
                if not f.is_file():
                    continue
                rel = str(f.relative_to(fs_resource_handler.base_path)).strip("/")
                if rel not in referenced:
                    try:
                        dup_bytes += f.stat().st_size
                        f.unlink()
                        dup_removed += 1
                    except OSError:
                        pass
            try:
                if not any(cover_dir.iterdir()):
                    cover_dir.rmdir()
            except OSError:
                pass
    dup_mb = dup_bytes / (1024 * 1024)
    print(f"[5/5] Removed {dup_removed} unreferenced duplicate resource cover files ({dup_mb:.2f} MB freed).")
    print("Done!")


if __name__ == "__main__":
    asyncio.run(main())
