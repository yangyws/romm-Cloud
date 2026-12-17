"""Unit tests for Minerva Archive bencode indexing and Aria2 single-file workflow."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from handler import cloud_handler


def _bencode(val: object) -> bytes:
    if isinstance(val, int):
        return f"i{val}e".encode()
    if isinstance(val, bytes):
        return f"{len(val)}:".encode() + val
    if isinstance(val, str):
        raw = val.encode()
        return f"{len(raw)}:".encode() + raw
    if isinstance(val, list):
        return b"l" + b"".join(_bencode(v) for v in val) + b"e"
    if isinstance(val, dict):
        items = sorted(val.items(), key=lambda kv: kv[0] if isinstance(kv[0], bytes) else kv[0].encode())
        return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in items) + b"e"
    raise TypeError(type(val))


def _make_multifile_torrent() -> bytes:
    return _bencode(
        {
            b"announce": b"http://tracker.example/announce",
            b"info": {
                b"name": b"GBA_Set",
                b"piece length": 16384,
                b"pieces": b"\x00" * 20,
                b"files": [
                    {b"length": 1024, b"path": [b"Legend of Zelda - Minish Cap (USA).zip"]},
                    {b"length": 2048, b"path": [b"Metroid Fusion (USA).zip"]},
                ],
            },
        }
    )


def test_import_search_and_delete_torrent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cloud_handler, "RESOURCES_BASE_PATH", str(tmp_path / "resources"))
    monkeypatch.setattr(cloud_handler, "LIBRARY_BASE_PATH", str(tmp_path / "library"))

    raw = _make_multifile_torrent()
    info = cloud_handler.import_torrent_bytes(raw, filename_hint="GBA_Set.torrent")

    assert info["name"] == "GBA_Set"
    assert info["file_count"] == 2
    assert info["total_size"] == 3072

    torrents = cloud_handler.list_torrents()
    assert len(torrents) == 1
    assert torrents[0]["id"] == info["id"]

    res = cloud_handler.search_files("zelda minish", torrent_id=info["id"])
    assert res["total"] == 1
    assert res["items"][0]["file_index"] == 1
    assert res["items"][0]["file_name"] == "Legend of Zelda - Minish Cap (USA).zip"

    assert cloud_handler.delete_torrent(info["id"]) is True
    assert cloud_handler.list_torrents() == []


@pytest.mark.asyncio
async def test_download_and_auto_import_to_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lib_dir = tmp_path / "library"
    (lib_dir / "roms" / "GBA").mkdir(parents=True)
    monkeypatch.setattr(cloud_handler, "RESOURCES_BASE_PATH", str(tmp_path / "resources"))
    monkeypatch.setattr(cloud_handler, "LIBRARY_BASE_PATH", str(lib_dir))

    info = cloud_handler.import_torrent_bytes(_make_multifile_torrent())

    ensure_mock = AsyncMock()
    add_mock = AsyncMock(return_value="gid-1234")
    monkeypatch.setattr(cloud_handler.aria2_client, "ensure_running", ensure_mock)
    monkeypatch.setattr(cloud_handler.aria2_client, "add_torrent", add_mock)

    started = await cloud_handler.start_download(
        torrent_id=info["id"], file_index=2, platform_folder="GBA"
    )
    assert started["gid"] == "gid-1234"
    ensure_mock.assert_awaited_once()
    call_opts = add_mock.call_args.kwargs["options"]
    assert call_opts["select-file"] == "2"
    assert call_opts["seed-time"] == "0"

    # Simulate Aria2 writing the selected file into tmp_dir and completing
    tmp_dir = Path(call_opts["dir"])
    dl_file = tmp_dir / "GBA_Set" / "Metroid Fusion (USA).zip"
    dl_file.parent.mkdir(parents=True, exist_ok=True)
    dl_file.write_bytes(b"ROMDATA")

    monkeypatch.setattr(
        cloud_handler.aria2_client,
        "tell_active",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        cloud_handler.aria2_client,
        "tell_waiting",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        cloud_handler.aria2_client,
        "tell_stopped",
        AsyncMock(
            return_value=[
                {
                    "gid": "gid-1234",
                    "status": "complete",
                    "totalLength": "2048",
                    "completedLength": "2048",
                    "downloadSpeed": "0",
                    "connections": "0",
                    "numSeeders": "0",
                }
            ]
        ),
    )
    rm_mock = AsyncMock(return_value="OK")
    monkeypatch.setattr(cloud_handler.aria2_client, "remove_download_result", rm_mock)
    sync_mock = lambda *args, **kwargs: None
    monkeypatch.setattr(cloud_handler, "_mark_or_scan_imported_rom", sync_mock)

    tasks_resp = await cloud_handler.sync_and_list_tasks()
    assert tasks_resp["aria2_connected"] is True
    assert tasks_resp["tasks"][0]["status"] == "completed"
    assert tasks_resp["tasks"][0]["progress_pct"] == 100.0

    final_rom = lib_dir / "roms" / "GBA" / "Metroid Fusion (USA).zip"
    assert final_rom.exists()
    assert final_rom.read_bytes() == b"ROMDATA"
    assert not tmp_dir.exists()
    rm_mock.assert_awaited_once_with("gid-1234")


@pytest.mark.asyncio
async def test_online_magnet_two_stage_single_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    lib_dir = tmp_path / "library"
    (lib_dir / "roms" / "GBA").mkdir(parents=True)
    monkeypatch.setattr(cloud_handler, "RESOURCES_BASE_PATH", str(tmp_path / "resources"))
    monkeypatch.setattr(cloud_handler, "LIBRARY_BASE_PATH", str(lib_dir))

    with cloud_handler._get_conn() as conn:
        conn.execute(
            "INSERT INTO torrents (id, name, info_hash, file_count, total_size, torrent_path, source_type, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("online:test", "GBA", "online:test", 1, 2048, "", "online", 1),
        )
        conn.execute(
            "INSERT INTO torrent_files (torrent_id, file_index, file_path, file_name, size) VALUES (?, ?, ?, ?, ?)",
            ("online:test", 999, "./Metroid Fusion (USA).zip", "Metroid Fusion (USA).zip", 2048),
        )
        conn.commit()

    class _FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "id": 999,
                "name": "Metroid Fusion (USA).zip",
                "fullPath": "./Metroid Fusion (USA).zip",
                "magnet": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=GBA_Set&so=1",
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(cloud_handler.httpx2, "AsyncClient", _FakeClient)
    monkeypatch.setattr(cloud_handler.aria2_client, "ensure_running", AsyncMock())
    add_uri_mock = AsyncMock(return_value="gid-meta-1")
    add_torrent_mock = AsyncMock(return_value="gid-file-2")
    rm_mock = AsyncMock(return_value="OK")
    monkeypatch.setattr(cloud_handler.aria2_client, "add_uri", add_uri_mock)
    monkeypatch.setattr(cloud_handler.aria2_client, "add_torrent", add_torrent_mock)
    monkeypatch.setattr(cloud_handler.aria2_client, "remove_download_result", rm_mock)
    monkeypatch.setattr(cloud_handler, "_mark_or_scan_imported_rom", lambda *args, **kwargs: None)

    started = await cloud_handler.start_download(
        torrent_id="online:test", file_index=999, platform_folder="GBA"
    )
    assert started["gid"] == "gid-meta-1"
    uri_opts = add_uri_mock.call_args.kwargs["options"]
    assert uri_opts["bt-metadata-only"] == "true"
    assert uri_opts["bt-save-metadata"] == "true"

    # Stage 1 completes with .torrent saved in tmp_dir
    tmp_dir = Path(uri_opts["dir"])
    (tmp_dir / "meta.torrent").write_bytes(_make_multifile_torrent())

    monkeypatch.setattr(cloud_handler.aria2_client, "tell_active", AsyncMock(return_value=[]))
    monkeypatch.setattr(cloud_handler.aria2_client, "tell_waiting", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        cloud_handler.aria2_client,
        "tell_stopped",
        AsyncMock(return_value=[{"gid": "gid-meta-1", "status": "complete"}]),
    )

    resp1 = await cloud_handler.sync_and_list_tasks()
    assert resp1["tasks"][0]["gid"] == "gid-file-2"
    assert resp1["tasks"][0]["status"] == "downloading"
    assert resp1["tasks"][0]["progress_pct"] == 0.0
    tor_opts = add_torrent_mock.call_args.kwargs["options"]
    assert tor_opts["select-file"] == "2"
    assert tor_opts["follow-torrent"] == "false"
    assert not (lib_dir / "roms" / "GBA" / "Metroid Fusion (USA).zip").exists()

    # Stage 2 completes with actual file bytes
    dl_file = tmp_dir / "GBA_Set" / "Metroid Fusion (USA).zip"
    dl_file.parent.mkdir(parents=True, exist_ok=True)
    dl_file.write_bytes(b"ACTUAL_ROM")
    monkeypatch.setattr(
        cloud_handler.aria2_client,
        "tell_stopped",
        AsyncMock(
            return_value=[
                {
                    "gid": "gid-file-2",
                    "status": "complete",
                    "totalLength": "2048",
                    "completedLength": "2048",
                    "downloadSpeed": "0",
                    "connections": "0",
                    "numSeeders": "0",
                }
            ]
        ),
    )
    resp2 = await cloud_handler.sync_and_list_tasks()
    assert resp2["tasks"][0]["status"] == "completed"
    final_rom = lib_dir / "roms" / "GBA" / "Metroid Fusion (USA).zip"
    assert final_rom.exists()
    assert final_rom.read_bytes() == b"ACTUAL_ROM"
