"""Minerva Archive BT single-file search & Aria2 download endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import Field

from adapters.services.aria2 import Aria2Error
from decorators.auth import protected_route
from endpoints.responses.base import BaseModel
from handler import cloud_handler
from handler.auth.constants import Scope
from utils.router import APIRouter

router = APIRouter(prefix="/minerva", tags=["minerva"])


class FetchTorrentPayload(BaseModel):
    url: str = Field(..., min_length=1)


class SyncCatalogPayload(BaseModel):
    path: str = Field(..., min_length=1)
    name: str = Field(default="")


class DownloadPayload(BaseModel):
    torrent_id: str = Field(..., min_length=1)
    file_index: int = Field(..., ge=1)
    platform_folder: str = Field(..., min_length=1)


class SyncLibraryPayload(BaseModel):
    platform_id: int = Field(..., ge=1)
    path: str = Field(..., min_length=1)
    name: str = Field(default="")
    region: str = Field(default="")


class BatchRenameZhPayload(BaseModel):
    names: dict[str, str] = Field(default_factory=dict)
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    preserve_original: bool = Field(default=True)
    platform_id: int | None = Field(default=None, ge=1)


class CloudConfigPayload(BaseModel):
    archive_url: str = Field(default="")
    adapter_type: str = Field(default="html_directory")
    browse_prefix: str = Field(default="/browse/")
    rom_info_path: str = Field(default="/rom?id={id}&format=json")
    groups: list[str] | str | None = Field(default=None)
    subdir_regex: str = Field(default="")
    rom_link_regex: str = Field(default="")


@protected_route(router.get, "/config", [Scope.ROMS_WRITE])
async def get_cloud_config(request: Request):
    return cloud_handler.get_cloud_config()


@protected_route(router.post, "/config", [Scope.ROMS_WRITE])
async def update_cloud_config(request: Request, payload: CloudConfigPayload):
    try:
        return cloud_handler.update_cloud_config(payload.model_dump())
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@protected_route(router.get, "/catalog", [Scope.ROMS_WRITE])
async def get_minerva_catalog(
    request: Request,
    refresh: bool = Query(default=False),
):
    try:
        platforms = await cloud_handler.fetch_online_catalog(force_refresh=refresh)
        return {"platforms": platforms}
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to fetch Minerva catalog: {exc}",
        ) from exc


@protected_route(router.post, "/catalog/sync", [Scope.ROMS_WRITE])
async def sync_minerva_catalog_platform(
    request: Request,
    payload: SyncCatalogPayload,
):
    try:
        return await cloud_handler.sync_online_platform(
            path=payload.path, name=payload.name
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to sync Minerva platform: {exc}",
        ) from exc


@protected_route(router.get, "/torrents", [Scope.ROMS_WRITE])
async def get_torrents(request: Request):
    return {"torrents": cloud_handler.list_torrents()}


@protected_route(router.post, "/torrents/upload", [Scope.ROMS_WRITE])
async def upload_torrent(
    request: Request,
    file: Annotated[UploadFile, File(...)],
):
    raw = await file.read()
    if not raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty .torrent file",
        )
    try:
        info = cloud_handler.import_torrent_bytes(raw, filename_hint=file.filename or "")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid .torrent file: {exc}",
        ) from exc
    return info


@protected_route(router.post, "/torrents/fetch", [Scope.ROMS_WRITE])
async def fetch_torrent(
    request: Request,
    payload: FetchTorrentPayload,
):
    try:
        return await cloud_handler.fetch_torrent_url(payload.url.strip())
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to fetch .torrent: {exc}",
        ) from exc


@protected_route(router.delete, "/torrents/{torrent_id}", [Scope.ROMS_WRITE])
async def delete_torrent(request: Request, torrent_id: str):
    if not cloud_handler.delete_torrent(torrent_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Torrent not found")
    return {"deleted": True}


@protected_route(router.get, "/search", [Scope.ROMS_WRITE])
async def search_minerva(
    request: Request,
    q: str = Query(default="", max_length=200),
    torrent_id: str | None = Query(default=None),
    region: str | None = Query(default=None),
    limit: int = Query(default=48, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return cloud_handler.search_files(
        query=q, torrent_id=torrent_id, region=region, limit=limit, offset=offset
    )


@protected_route(router.get, "/cover", [Scope.ROMS_READ])
async def get_minerva_cover(
    request: Request,
    name: str = Query(..., min_length=1, max_length=500),
    torrent_name: str = Query(default="", max_length=300),
    platform_folder: str = Query(default="", max_length=100),
    system: str = Query(default="", max_length=120),
):
    resolved_system = (
        system.strip()
        or cloud_handler.guess_libretro_system(torrent_name)
        or cloud_handler.guess_libretro_system(platform_folder)
    )
    if not resolved_system:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown Libretro system",
        )
    img_path = await cloud_handler.get_or_fetch_cover(resolved_system, name)
    if not img_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Cover not found",
        )
    ext = img_path.suffix.lower()
    media_type = (
        "image/jpeg"
        if ext in {".jpg", ".jpeg"}
        else "image/webp"
        if ext == ".webp"
        else "image/png"
    )
    return FileResponse(
        img_path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@protected_route(router.get, "/platforms", [Scope.ROMS_WRITE])
async def get_library_platforms(request: Request):
    return {"platforms": cloud_handler.list_library_platforms()}


@protected_route(router.get, "/downloaded", [Scope.ROMS_WRITE])
async def get_downloaded_files(
    request: Request,
    platform_folder: str = Query(..., min_length=1, max_length=120),
):
    return {"files": cloud_handler.list_downloaded_files(platform_folder)}


@protected_route(router.post, "/download", [Scope.ROMS_WRITE])
async def start_download(request: Request, payload: DownloadPayload):
    try:
        return await cloud_handler.start_download(
            torrent_id=payload.torrent_id,
            file_index=payload.file_index,
            platform_folder=payload.platform_folder,
        )
    except Aria2Error as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@protected_route(router.get, "/tasks", [Scope.ROMS_WRITE])
async def get_tasks(request: Request, platform_folder: str = Query(default="")):
    return await cloud_handler.sync_and_list_tasks(platform_folder=platform_folder)


@protected_route(router.post, "/tasks/{gid}/pause", [Scope.ROMS_WRITE])
async def pause_task(request: Request, gid: str):
    try:
        return await cloud_handler.pause_task(gid)
    except Aria2Error as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@protected_route(router.post, "/tasks/{gid}/resume", [Scope.ROMS_WRITE])
async def resume_task(request: Request, gid: str):
    try:
        return await cloud_handler.resume_task(gid)
    except Aria2Error as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@protected_route(router.delete, "/tasks/clear-finished", [Scope.ROMS_WRITE])
async def clear_finished_tasks(
    request: Request,
    scope: str = Query(default="completed", pattern="^(completed|error|finished)$"),
):
    removed = await cloud_handler.clear_finished_tasks(scope=scope)
    return {"removed": removed}


@protected_route(router.delete, "/tasks/{gid}", [Scope.ROMS_WRITE])
async def cancel_task(request: Request, gid: str):
    if not await cloud_handler.cancel_task(gid):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return {"removed": True}


@protected_route(router.post, "/library/sync", [Scope.PLATFORMS_WRITE])
async def sync_library_from_minerva(
    request: Request,
    payload: SyncLibraryPayload,
):
    try:
        return await cloud_handler.sync_catalog_to_library(
            platform_id=payload.platform_id,
            path=payload.path,
            name=payload.name,
            region=payload.region,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to sync Minerva games to library: {exc}",
        ) from exc


@protected_route(router.post, "/library/sync-platform/{platform_id}", [Scope.PLATFORMS_WRITE])
async def sync_single_platform_from_minerva(request: Request, platform_id: int):
    try:
        if not cloud_handler.is_cloud_enabled():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="尚未設定雲端清單網址",
            )
        return cloud_handler.start_sync_single_platform_job(platform_id)
    except HTTPException:
        raise
    except Exception as exc:
        return {
            "platform_id": platform_id,
            "display_name": str(platform_id),
            "added": 0,
            "bios_added": 0,
            "total_catalog": 0,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
        }


@protected_route(router.get, "/library/sync-platform/{platform_id}/status", [Scope.PLATFORMS_READ])
async def get_sync_single_platform_status_from_minerva(request: Request, platform_id: int):
    try:
        return cloud_handler.get_sync_single_platform_status(platform_id)
    except Exception as exc:
        return {
            "platform_id": platform_id,
            "display_name": str(platform_id),
            "added": 0,
            "bios_added": 0,
            "total_catalog": 0,
            "status": "error",
            "error": f"{type(exc).__name__}: {exc}",
        }


@protected_route(router.get, "/library/sync-jobs", [Scope.PLATFORMS_READ])
async def list_sync_jobs_from_minerva(request: Request):
    try:
        return {
            "jobs": cloud_handler.list_sync_jobs(),
            "cloud_counts": cloud_handler.get_cloud_rom_counts_by_platform(),
        }
    except Exception:
        return {"jobs": [], "cloud_counts": {}}


@protected_route(router.delete, "/library/sync-jobs", [Scope.PLATFORMS_WRITE])
async def clear_sync_jobs_from_minerva(request: Request):
    cleared = cloud_handler.clear_sync_jobs()
    return {"cleared": cleared}


@protected_route(router.post, "/library/sync-cancel", [Scope.PLATFORMS_WRITE])
async def cancel_sync_jobs_from_minerva(request: Request):
    cancelled = cloud_handler.cancel_all_sync_jobs()
    return {"cancelled": cancelled}


@protected_route(router.post, "/library/sync-all", [Scope.PLATFORMS_WRITE])
async def sync_all_library_from_minerva(request: Request):
    from handler.database import db_platform_handler

    if not cloud_handler.is_cloud_enabled():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="尚未設定雲端清單網址",
        )
    platforms = db_platform_handler.get_platforms()
    results = await cloud_handler.sync_cloud_for_platforms([p.id for p in platforms])
    return {
        "platforms": results,
        "total_added": sum(int(r.get("added") or 0) for r in results),
        "total_catalog": sum(int(r.get("total_catalog") or 0) for r in results),
    }


@protected_route(router.get, "/library/{platform_id}/synced", [Scope.PLATFORMS_READ])
async def get_synced_library_paths(request: Request, platform_id: int):
    return {"paths": cloud_handler.get_synced_paths(platform_id)}


@protected_route(router.get, "/library/bindings", [Scope.PLATFORMS_READ])
async def get_cloud_bindings(request: Request):
    return {"bindings": cloud_handler.list_platform_bindings()}


@protected_route(router.post, "/library/bind", [Scope.PLATFORMS_WRITE])
async def bind_cloud_library(request: Request, payload: SyncLibraryPayload):
    try:
        paths = cloud_handler.bind_platform_cloud_path(
            payload.platform_id, payload.path
        )
        return {"platform_id": payload.platform_id, "paths": paths}
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@protected_route(router.delete, "/library/bind/{platform_id}", [Scope.PLATFORMS_WRITE])
async def unbind_cloud_library(request: Request, platform_id: int):
    cloud_handler.unbind_platform_cloud_path(platform_id)
    return {"platform_id": platform_id, "paths": []}


@protected_route(router.delete, "/library/{platform_id}/missing", [Scope.PLATFORMS_WRITE])
async def clear_missing_library(
    request: Request,
    platform_id: int,
    path: str = Query(default=""),
):
    deleted = cloud_handler.clear_missing_library_roms(platform_id, path=path)
    return {"deleted": deleted}


@protected_route(router.get, "/rom-availability/{rom_id}", [Scope.ROMS_READ])
async def get_rom_availability(request: Request, rom_id: int):
    return {"available": cloud_handler.check_rom_availability(rom_id)}


@protected_route(router.post, "/platforms/init-empty", [Scope.PLATFORMS_WRITE])
async def init_empty_library_platforms(request: Request):
    return await cloud_handler.init_empty_platforms()


@protected_route(router.get, "/covers/status/{platform_id}", [Scope.PLATFORMS_READ])
async def get_cover_prefetch_status(request: Request, platform_id: int):
    return cloud_handler.get_cover_prefetch_status(platform_id)


@protected_route(router.post, "/covers/prefetch/{platform_id}", [Scope.PLATFORMS_WRITE])
async def start_cover_prefetch(request: Request, platform_id: int):
    return cloud_handler.start_cover_prefetch(platform_id)


@protected_route(router.post, "/library/rename-zh", [Scope.ROMS_WRITE])
async def batch_rename_roms_zh(request: Request, payload: BatchRenameZhPayload):
    return cloud_handler.batch_rename_roms_zh(
        names=payload.names,
        platform_id=payload.platform_id,
        aliases=payload.aliases,
        preserve_original=payload.preserve_original,
    )


@protected_route(router.get, "/library/sync-tw-names/status", [Scope.ROMS_READ])
async def get_sync_tw_names_status(request: Request):
    return cloud_handler.get_sync_tw_names_status()


@protected_route(router.post, "/library/sync-tw-names", [Scope.ROMS_WRITE])
async def sync_tw_names(
    request: Request,
    platform_id: int | None = None,
    overwrite_name: bool = False,
    force_refresh: bool = False,
    check_update: bool = True,
):
    return await cloud_handler.start_sync_tw_names(
        platform_id=platform_id,
        overwrite_name=overwrite_name,
        force_refresh=force_refresh,
        check_update=check_update,
    )


@protected_route(router.post, "/download-rom/{rom_id}", [Scope.ROMS_WRITE])
async def download_rom_by_id(request: Request, rom_id: int):
    try:
        return await cloud_handler.start_download_for_rom(rom_id)
    except Aria2Error as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@protected_route(router.post, "/download-firmware/{firmware_id}", [Scope.ROMS_WRITE])
async def download_firmware_by_id(request: Request, firmware_id: int):
    try:
        return await cloud_handler.start_download_for_firmware(firmware_id)
    except Aria2Error as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
