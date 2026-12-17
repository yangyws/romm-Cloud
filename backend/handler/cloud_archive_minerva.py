"""Pluggable Cloud Catalog source adapter and runtime configuration.

Decouples third-party archive URLs and HTML/JSON scraping rules from RomM's
core library & Aria2 downloader so sources can be enabled, switched, or
extended at runtime without hardcoding any archive URL.
"""

from __future__ import annotations

import html as html_lib
import json
import os
import re
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote

import httpx2

from handler.cloud_rules import (
    DEFAULT_CLOUD_GROUPS,
    CloudRuleProfile,
    resolve_rules_for_url,
)


@dataclass
class CloudSourceConfig:
    """Per-source reading & parsing settings for a cloud ROM catalog."""

    archive_url: str = ""
    rule_profile: str = "minerva_archive"
    adapter_type: str = "html_directory"
    browse_prefix: str = "/browse/"
    rom_info_path: str = "/rom?id={id}&format=json"
    groups: list[str] | None = None
    subdir_regex: str = CloudRuleProfile.subdir_regex
    rom_link_regex: str = CloudRuleProfile.rom_link_regex

    def effective_groups(self) -> list[str]:
        return [g.strip() for g in (self.groups or DEFAULT_CLOUD_GROUPS) if g.strip()]

    @property
    def enabled(self) -> bool:
        return bool(self.archive_url.strip())

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["groups"] = self.effective_groups()
        d["enabled"] = self.enabled
        return d


def load_cloud_config(conn: Any) -> CloudSourceConfig:
    """Load CloudSourceConfig from SQLite `minerva_settings`, with env fallback."""
    rows = {
        r["key"]: r["value"]
        for r in conn.execute("SELECT key, value FROM minerva_settings").fetchall()
    }
    raw_json = rows.get("cloud_source_config", "").strip()
    if raw_json:
        try:
            data = json.loads(raw_json)
            if isinstance(data, dict):
                return CloudSourceConfig(
                    archive_url=str(data.get("archive_url") or "").strip().rstrip("/"),
                    rule_profile=str(data.get("rule_profile") or "minerva_archive"),
                    adapter_type=str(data.get("adapter_type") or "html_directory"),
                    browse_prefix=str(data.get("browse_prefix") or "/browse/"),
                    rom_info_path=str(data.get("rom_info_path") or "/rom?id={id}&format=json"),
                    groups=list(data["groups"]) if isinstance(data.get("groups"), list) else None,
                    subdir_regex=str(
                        data.get("subdir_regex") or CloudSourceConfig.subdir_regex
                    ),
                    rom_link_regex=str(
                        data.get("rom_link_regex") or CloudSourceConfig.rom_link_regex
                    ),
                )
        except Exception:
            pass

    legacy_url = rows.get("archive_url", "").strip().rstrip("/")
    env_url = os.getenv("MINERVA_ARCHIVE_URL", "").strip().rstrip("/")
    resolved_url = legacy_url or env_url
    prof = resolve_rules_for_url(resolved_url)
    return CloudSourceConfig(
        archive_url=resolved_url,
        rule_profile=prof.name,
        adapter_type=prof.adapter_type,
        browse_prefix=prof.browse_prefix,
        rom_info_path=prof.rom_info_path,
        groups=list(prof.groups),
        subdir_regex=prof.subdir_regex,
        rom_link_regex=prof.rom_link_regex,
    )


def save_cloud_config(conn: Any, payload: dict[str, Any]) -> CloudSourceConfig:
    """Validate and persist CloudSourceConfig into SQLite, resolving per-URL rule profile."""
    url = str(payload.get("archive_url") or "").strip().rstrip("/")
    if url and not re.match(r"^(?:https?://[^\s/$.?#].[^\s]*|magnet:\?[^\s]+)$", url, re.IGNORECASE):
        raise ValueError("請輸入有效的 http://、https:// 或 magnet:? 雲端清單網址")

    prof = resolve_rules_for_url(url, preferred_profile=str(payload.get("rule_profile") or "").strip())

    groups_raw = payload.get("groups")
    groups: list[str] | None = None
    if isinstance(groups_raw, str):
        groups = [g.strip() for g in groups_raw.split(",") if g.strip()]
    elif isinstance(groups_raw, list):
        groups = [str(g).strip() for g in groups_raw if str(g).strip()]

    cfg = CloudSourceConfig(
        archive_url=url,
        rule_profile=prof.name,
        adapter_type=str(payload.get("adapter_type") or prof.adapter_type).strip()
        or prof.adapter_type,
        browse_prefix=str(payload.get("browse_prefix") or prof.browse_prefix).strip(),
        rom_info_path=str(payload.get("rom_info_path") or prof.rom_info_path).strip(),
        groups=groups if groups else list(prof.groups),
        subdir_regex=str(payload.get("subdir_regex") or prof.subdir_regex).strip(),
        rom_link_regex=str(payload.get("rom_link_regex") or prof.rom_link_regex).strip(),
    )
    # Validate custom regexes early when provided
    if cfg.subdir_regex:
        re.compile(cfg.subdir_regex, re.IGNORECASE)
    if cfg.rom_link_regex:
        re.compile(cfg.rom_link_regex, re.IGNORECASE)

    if not cfg.enabled:
        conn.execute("DELETE FROM minerva_settings WHERE key IN ('archive_url', 'cloud_source_config')")
        conn.execute("DELETE FROM online_platforms")
    else:
        conn.execute(
            "INSERT OR REPLACE INTO minerva_settings (key, value) VALUES ('cloud_source_config', ?)",
            (json.dumps(cfg.to_dict(), ensure_ascii=False),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO minerva_settings (key, value) VALUES ('archive_url', ?)",
            (cfg.archive_url,),
        )
    conn.commit()
    return cfg


def _get_adapter(adapter_type: str) -> "CloudCatalogAdapter":
    return ADAPTERS.get(adapter_type, ADAPTERS["html_directory"])


class CloudCatalogAdapter:
    """Base interface for pluggable cloud ROM catalog packages."""

    async def fetch_catalog_groups(
        self, cfg: CloudSourceConfig, now: int
    ) -> list[tuple[str, str, str, str, int]]:
        raise NotImplementedError

    async def fetch_platform_rom_entries(
        self, cfg: CloudSourceConfig, clean_path: str
    ) -> list[tuple[str, str, str]]:
        raise NotImplementedError

    async def resolve_rom_download_meta(
        self, cfg: CloudSourceConfig, file_index: int
    ) -> dict[str, Any]:
        raise NotImplementedError


class HtmlDirectoryAdapter(CloudCatalogAdapter):
    """Default adapter for HTML directory + JSON rom-info cloud catalog sites."""

    async def fetch_catalog_groups(
        self, cfg: CloudSourceConfig, now: int
    ) -> list[tuple[str, str, str, str, int]]:
        return await _html_fetch_catalog_groups(cfg, now)

    async def fetch_platform_rom_entries(
        self, cfg: CloudSourceConfig, clean_path: str
    ) -> list[tuple[str, str, str]]:
        return await _html_fetch_platform_rom_entries(cfg, clean_path)

    async def resolve_rom_download_meta(
        self, cfg: CloudSourceConfig, file_index: int
    ) -> dict[str, Any]:
        return await _html_resolve_rom_download_meta(cfg, file_index)


ADAPTERS: dict[str, CloudCatalogAdapter] = {
    "html_directory": HtmlDirectoryAdapter(),
}


async def fetch_catalog_groups(
    cfg: CloudSourceConfig,
    now: int,
) -> list[tuple[str, str, str, str, int]]:
    """Fetch platform pack listings using the selected adapter package."""
    return await _get_adapter(cfg.adapter_type).fetch_catalog_groups(cfg, now)


async def fetch_platform_rom_entries(
    cfg: CloudSourceConfig,
    clean_path: str,
) -> list[tuple[str, str, str]]:
    """Fetch (rom_id, raw_filename, size_text) tuples using the selected adapter package."""
    return await _get_adapter(cfg.adapter_type).fetch_platform_rom_entries(cfg, clean_path)


async def resolve_rom_download_meta(
    cfg: CloudSourceConfig,
    file_index: int,
) -> dict[str, Any]:
    """Resolve magnet/download metadata using the selected adapter package."""
    return await _get_adapter(cfg.adapter_type).resolve_rom_download_meta(cfg, file_index)


async def _html_fetch_catalog_groups(
    cfg: CloudSourceConfig,
    now: int,
) -> list[tuple[str, str, str, str, int]]:
    """Fetch platform pack listings using the active CloudSourceConfig."""
    if not cfg.enabled:
        raise ValueError("尚未設定雲端清單網址，請先在設定中輸入雲端清單來源網址以啟用此功能")

    subdir_pat = re.compile(cfg.subdir_regex, re.IGNORECASE)
    rom_pat = re.compile(cfg.rom_link_regex, re.IGNORECASE)
    prefix = cfg.browse_prefix if cfg.browse_prefix.startswith("/") else f"/{cfg.browse_prefix}"
    if not prefix.endswith("/"):
        prefix += "/"

    async def _fetch_group(
        client: httpx2.AsyncClient, grp: str
    ) -> list[tuple[str, str, str, str, int]]:
        encoded_grp = quote(grp, safe="")
        try:
            resp = await client.get(f"{cfg.archive_url}{prefix}{encoded_grp}/")
            resp.raise_for_status()
        except Exception:
            return []
        out: list[tuple[str, str, str, str, int]] = []
        for match in subdir_pat.findall(resp.text):
            href = html_lib.unescape(match[0])
            raw_name = match[1]
            size_text = match[2] if len(match) > 2 else "-"
            if not (
                href.startswith(f"{prefix}{encoded_grp}/")
                or href.startswith(f"{prefix}{grp}/")
            ):
                continue
            out.append(
                (
                    href,
                    grp,
                    html_lib.unescape(raw_name).strip(),
                    size_text.strip(),
                    now,
                )
            )
        if not out and rom_pat.search(resp.text):
            out.append((f"{prefix}{encoded_grp}/", grp, grp, "-", now))
        return out

    entries: list[tuple[str, str, str, str, int]] = []
    async with httpx2.AsyncClient(
        follow_redirects=True,
        timeout=45.0,
        headers={"User-Agent": "RomM-CloudCatalog/1.0"},
    ) as client:
        import asyncio

        results = await asyncio.gather(
            *(_fetch_group(client, grp) for grp in cfg.effective_groups())
        )
        for res in results:
            entries.extend(res)
    return entries


async def _html_fetch_platform_rom_entries(
    cfg: CloudSourceConfig,
    clean_path: str,
) -> list[tuple[str, str, str]]:
    """Fetch (rom_id, raw_filename, size_text) tuples for a catalog path."""
    if not cfg.enabled:
        raise ValueError("尚未設定雲端清單網址，請先在設定中輸入雲端清單來源網址以啟用此功能")

    rom_pat = re.compile(cfg.rom_link_regex, re.IGNORECASE)
    subdir_pat = re.compile(
        r'<a\s+href="(/browse/[^"]+)"[^>]*>\s*<strong>([^<]+)/</strong>\s*</a>',
        re.IGNORECASE,
    )

    async with httpx2.AsyncClient(
        follow_redirects=True,
        timeout=180.0,
        headers={"User-Agent": "RomM-CloudCatalog/1.0"},
    ) as client:
        resp = await client.get(f"{cfg.archive_url}{clean_path}")
        resp.raise_for_status()
        page_html = resp.text
        matches = [(m[0], m[1], m[2] if len(m) > 2 else "0 B") for m in rom_pat.findall(page_html)]

        if not matches:
            visited = {clean_path}
            sub_paths = [
                html_lib.unescape(h).strip()
                for h, _ in subdir_pat.findall(page_html)
                if html_lib.unescape(h).strip().startswith(clean_path)
            ]
            for sp in sub_paths[:40]:
                if sp in visited:
                    continue
                visited.add(sp)
                try:
                    sub_resp = await client.get(f"{cfg.archive_url}{sp}")
                    sub_resp.raise_for_status()
                    matches.extend(
                        (m[0], m[1], m[2] if len(m) > 2 else "0 B")
                        for m in rom_pat.findall(sub_resp.text)
                    )
                except Exception:
                    continue
    return matches


async def _html_resolve_rom_download_meta(
    cfg: CloudSourceConfig,
    file_index: int,
) -> dict[str, Any]:
    """Resolve magnet/download metadata for a cloud ROM entry ID."""
    if not cfg.enabled:
        raise ValueError("尚未設定雲端清單網址，請先在設定中輸入雲端清單來源網址以啟用此功能")

    rel_path = cfg.rom_info_path.replace("{id}", str(file_index))
    if not rel_path.startswith("/"):
        rel_path = f"/{rel_path}"

    async with httpx2.AsyncClient(
        follow_redirects=True,
        timeout=20.0,
        headers={"User-Agent": "RomM-CloudCatalog/1.0"},
    ) as client:
        resp = await client.get(f"{cfg.archive_url}{rel_path}")
        resp.raise_for_status()
        return dict(resp.json())
