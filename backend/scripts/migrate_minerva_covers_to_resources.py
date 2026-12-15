#!/usr/bin/env python3
"""Fast batched migration of `minerva_covers/` into RomM native `resources/` + cleanup.

Run inside the RomM container on your NAS:
  sudo docker exec -i romm python3 -u - < /volume1/docker/RomManager/migrate_minerva_covers_to_resources.py
"""

from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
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


def _is_valid_image(content: bytes) -> bool:
    if not content:
        return False
    try:
        from PIL import Image

        with Image.open(BytesIO(content)) as img:
            img.verify()
        return True
    except Exception:
        return False


async def main() -> None:
    from sqlalchemy import or_, select, update
    from sqlalchemy.orm import joinedload

    from handler import minerva_handler
    from handler.database.base_handler import sync_session
    from handler.filesystem import fs_resource_handler
    from models.platform import Platform
    from models.rom import Rom, RomSiblingGroup

    covers_dir = minerva_handler._covers_dir()
    print(f"[1/5] Indexing cache dir: {covers_dir}", flush=True)

    # Pre-index all valid image files in minerva/covers once in memory
    cover_index: dict[str, Path] = {}
    if covers_dir.is_dir():
        for p in covers_dir.iterdir():
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                cover_index[p.stem] = p
    print(f"      Found {len(cover_index)} cached image files.", flush=True)

    with sync_session.begin() as session:
        platforms = session.execute(
            select(Platform.id, Platform.name).order_by(Platform.id)
        ).all()
    print(f"[2/5] Processing {len(platforms)} platforms (batched)...", flush=True)

    migrated = 0
    shared = 0
    skipped_bad = 0
    plat_sem = asyncio.Semaphore(4)

    async def _process_platform(p_idx: int, pid: int, pname: str) -> None:
        nonlocal migrated, shared, skipped_bad
        async with plat_sem:
            with sync_session.begin() as session:
                rows = session.execute(
                    select(
                        Rom.id,
                        Rom.url_cover,
                        Rom.name,
                        Rom.fs_name_no_tags,
                        Rom.fs_name,
                        RomSiblingGroup.group_id,
                    )
                    .outerjoin(RomSiblingGroup, RomSiblingGroup.rom_id == Rom.id)
                    .where(
                        Rom.platform_id == pid,
                        Rom.url_cover.like("/api/minerva/cover%"),
                        or_(Rom.path_cover_s.is_(None), Rom.path_cover_s == ""),
                    )
                ).all()

            if not rows:
                return

            seen_keys: set[str] = set()
            todo: list[tuple[int, Path]] = []
            for rid, ucov, rname, rnotags, rfsname, gid in rows:
                parsed = minerva_handler._parse_minerva_cover_url(ucov or "")
                if not parsed:
                    continue
                sys_name, fname = parsed
                stem = minerva_handler._libretro_sanitize_stem(fname)
                cache_key = hashlib.sha1(f"v3:{sys_name}/{stem}".encode("utf-8")).hexdigest()
                cached = cover_index.get(cache_key)
                if cached is None:
                    continue
                dedup = (
                    f"g:{gid}"
                    if gid is not None
                    else (
                        minerva_handler._canonical_group_id(rname or rnotags or rfsname or "")
                        or cache_key
                    )
                )
                if dedup in seen_keys:
                    continue
                seen_keys.add(dedup)
                todo.append((int(rid), cached))

            print(
                f"  -> [{p_idx}/{len(platforms)}] {pname} (id={pid}): {len(rows)} pending, {len(todo)} unique covers to write",
                flush=True,
            )

            p_migrated = 0
            chunk_size = 200
            sem = asyncio.Semaphore(4)

            for i in range(0, len(todo), chunk_size):
                batch = todo[i : i + chunk_size]
                batch_ids = [rid for rid, _ in batch]
                with sync_session.begin() as session:
                    roms_by_id = {
                        r.id: r
                        for r in session.scalars(
                            select(Rom)
                            .options(joinedload(Rom.platform))
                            .where(Rom.id.in_(batch_ids))
                        ).all()
                    }
                    rom_objs = {rid: roms_by_id[rid] for rid in batch_ids if rid in roms_by_id}

                updates: list[dict[str, object]] = []

                async def _process_one(rid: int, cached_path: Path) -> None:
                    nonlocal skipped_bad
                    rom = rom_objs.get(rid)
                    if rom is None:
                        return
                    async with sem:
                        try:
                            content = cached_path.read_bytes()
                            if not _is_valid_image(content):
                                skipped_bad += 1
                                return
                            ext = (
                                cached_path.suffix.lstrip(".")
                                or minerva_handler._detect_image_ext(content).lstrip(".")
                                or "png"
                            )
                            path_cover_l, path_cover_s = await fs_resource_handler.store_artwork(
                                rom, BytesIO(content), ext
                            )
                            if path_cover_s or path_cover_l:
                                patch: dict[str, object] = {"id": rid, "has_cover": True}
                                if path_cover_s:
                                    patch["path_cover_s"] = path_cover_s
                                if path_cover_l:
                                    patch["path_cover_l"] = path_cover_l
                                if rom.url_cover and rom.url_cover.startswith("/api/minerva/cover"):
                                    patch["url_cover"] = ""
                                updates.append(patch)
                        except Exception:
                            skipped_bad += 1

                await asyncio.gather(*(_process_one(rid, cp) for rid, cp in batch))

                if updates:
                    with sync_session.begin() as session:
                        session.execute(update(Rom), updates)
                    p_migrated += len(updates)
                    migrated += len(updates)
                    print(f"     ... {pname}: {p_migrated}/{len(todo)}", flush=True)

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

    await asyncio.gather(
        *(_process_platform(p_idx, pid, pname) for p_idx, (pid, pname) in enumerate(platforms, start=1))
    )

    print(
        f"[3/5] Migrated {migrated} covers, shared {shared} sibling covers (skipped corrupt: {skipped_bad}).",
        flush=True,
    )

    removed_files = 0
    freed_bytes = 0
    for p in cover_index.values():
        try:
            freed_bytes += p.stat().st_size
            p.unlink()
            removed_files += 1
        except OSError:
            pass
    print(
        f"[4/5] Removed {removed_files} old minerva_covers files ({freed_bytes / (1024 * 1024):.2f} MB freed).",
        flush=True,
    )

    with sync_session.begin() as session:
        ref_rows = session.execute(select(Rom.path_cover_s, Rom.path_cover_l)).all()
    referenced = {p.strip("/") for row in ref_rows for p in row if p and str(p).strip()}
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
    print(
        f"[5/5] Removed {dup_removed} unreferenced duplicate resource cover files ({dup_bytes / (1024 * 1024):.2f} MB freed).",
        flush=True,
    )
    print("Done!", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
