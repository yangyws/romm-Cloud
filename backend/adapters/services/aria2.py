"""Lightweight async JSON-RPC client for Aria2."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from typing import Any

import httpx2


class Aria2Error(RuntimeError):
    """Raised when Aria2 RPC returns an error or is unreachable."""


class Aria2Client:
    """Async JSON-RPC client for Aria2."""

    def __init__(
        self,
        rpc_url: str | None = None,
        secret: str | None = None,
    ) -> None:
        self.rpc_url = (
            rpc_url or os.getenv("ARIA2_RPC_URL", "http://127.0.0.1:6800/jsonrpc")
        ).strip()
        self.secret = (
            secret if secret is not None else os.getenv("ARIA2_RPC_SECRET", "")
        ).strip()

    async def call(self, method: str, params: list[Any] | None = None) -> Any:
        rpc_params: list[Any] = []
        if self.secret:
            rpc_params.append(f"token:{self.secret}")
        if params:
            rpc_params.extend(params)

        payload = {
            "jsonrpc": "2.0",
            "id": "romm-minerva",
            "method": method,
            "params": rpc_params,
        }
        try:
            async with httpx2.AsyncClient(timeout=30.0) as client:
                resp = await client.post(self.rpc_url, json=payload)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            raise Aria2Error(f"Aria2 RPC unreachable ({self.rpc_url}): {detail}") from exc

        if "error" in data:
            err = data["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise Aria2Error(f"Aria2 RPC error: {msg}")
        return data.get("result")

    async def get_version(self) -> dict[str, Any]:
        return await self.call("aria2.getVersion")

    async def ensure_running(self) -> None:
        """Start local aria2c RPC daemon on-demand when using default localhost RPC."""
        try:
            await self.get_version()
            return
        except Aria2Error:
            pass

        if "127.0.0.1" not in self.rpc_url and "localhost" not in self.rpc_url:
            raise Aria2Error(f"External Aria2 RPC unreachable ({self.rpc_url})")

        aria2_bin = shutil.which("aria2c")
        if not aria2_bin:
            raise Aria2Error("aria2c binary not found in PATH")

        port = os.getenv("ARIA2_RPC_PORT", "6800")
        bt_port = os.getenv("ARIA2_BT_PORT", "6881-6899")
        max_req_size = os.getenv("ARIA2_RPC_MAX_REQUEST_SIZE", "100M")
        cmd = [
            aria2_bin,
            "--enable-rpc",
            f"--rpc-listen-port={port}",
            "--rpc-listen-all=false",
            f"--rpc-max-request-size={max_req_size}",
            "--seed-time=0",
            "--enable-dht=true",
            "--enable-peer-exchange=true",
            "--bt-enable-lpd=true",
            f"--listen-port={bt_port}",
            "--bt-tracker-timeout=10",
            "--bt-request-peer-speed-limit=0",
            "--disk-cache=16M",
            "--file-allocation=none",
            "--quiet=true",
            "--daemon=true",
        ]
        if self.secret:
            cmd.append(f"--rpc-secret={self.secret}")

        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(15):
            await asyncio.sleep(0.2)
            try:
                await self.get_version()
                return
            except Aria2Error:
                continue
        raise Aria2Error("Timed out starting local aria2c daemon")

    async def add_torrent(
        self, torrent_b64: str, options: dict[str, str] | None = None
    ) -> str:
        params: list[Any] = [torrent_b64, []]
        if options:
            params.append(options)
        return await self.call("aria2.addTorrent", params)

    async def add_uri(
        self, uris: list[str], options: dict[str, str] | None = None
    ) -> str:
        params: list[Any] = [uris]
        if options:
            params.append(options)
        return await self.call("aria2.addUri", params)

    async def tell_status(
        self, gid: str, keys: list[str] | None = None
    ) -> dict[str, Any]:
        params: list[Any] = [gid]
        if keys:
            params.append(keys)
        return await self.call("aria2.tellStatus", params)

    async def tell_active(self, keys: list[str] | None = None) -> list[dict[str, Any]]:
        params: list[Any] = [keys] if keys else []
        return await self.call("aria2.tellActive", params)

    async def tell_waiting(
        self, offset: int = 0, num: int = 100, keys: list[str] | None = None
    ) -> list[dict[str, Any]]:
        params: list[Any] = [offset, num]
        if keys:
            params.append(keys)
        return await self.call("aria2.tellWaiting", params)

    async def tell_stopped(
        self, offset: int = 0, num: int = 100, keys: list[str] | None = None
    ) -> list[dict[str, Any]]:
        params: list[Any] = [offset, num]
        if keys:
            params.append(keys)
        return await self.call("aria2.tellStopped", params)

    async def force_pause(self, gid: str) -> str:
        return await self.call("aria2.forcePause", [gid])

    async def unpause(self, gid: str) -> str:
        return await self.call("aria2.unpause", [gid])

    async def force_remove(self, gid: str) -> str:
        return await self.call("aria2.forceRemove", [gid])

    async def remove_download_result(self, gid: str) -> str:
        return await self.call("aria2.removeDownloadResult", [gid])


aria2_client = Aria2Client()
