"""Pluggable per-URL rule profiles for cloud ROM catalog sources.

Each external catalog URL can match a dedicated rule profile (or load
external overrides from `CLOUD_RULES_PATH` / `CLOUD_RULES_JSON`) without
changing core RomM scanning or frontend code.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CLOUD_GROUPS = [
    "No-Intro",
    "Redump",
    "FinalBurn Neo",
    "MAME",
    "HBMAME",
    "Total DOS Collection",
    "Hardware Target Game Database",
    "T-En Collection",
    "TeknoParrot",
]


@dataclass(frozen=True)
class CloudRuleProfile:
    """Parsing & group-selection rules bound to matching catalog URLs."""

    name: str
    url_patterns: tuple[str, ...] = ()
    adapter_type: str = "html_directory"
    browse_prefix: str = "/browse/"
    rom_info_path: str = "/rom?id={id}&format=json"
    groups: tuple[str, ...] = tuple(DEFAULT_CLOUD_GROUPS)
    subdir_regex: str = (
        r'<a\s+href="(/browse/[^"]+)"[^>]*>\s*<strong>([^<]+)/</strong>\s*</a>\s*<span>([^<]+)</span>'
    )
    rom_link_regex: str = (
        r'<a\s+href="/rom\?id=(\d+)"[^>]*>([^<]+)</a>\s*<span>([^<]+)</span>'
    )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["groups"] = list(self.groups)
        d["url_patterns"] = list(self.url_patterns)
        return d


RULE_PROFILES: dict[str, CloudRuleProfile] = {
    "minerva_archive": CloudRuleProfile(
        name="minerva_archive",
        url_patterns=(r"minerva",),
        adapter_type="html_directory",
        browse_prefix="/browse/",
        rom_info_path="/rom?id={id}&format=json",
    ),
    "html_autoindex": CloudRuleProfile(
        name="html_autoindex",
        url_patterns=(r"myrient", r"archive\.org/download"),
        adapter_type="html_directory",
        browse_prefix="/files/",
        rom_info_path="",
        groups=("No-Intro", "Redump", "TOSEC", "MAME", "FinalBurn Neo"),
        subdir_regex=r'<a\s+href="([^"]+/)">([^<]+)/</a>',
        rom_link_regex=r'<a\s+href="([^"]+\.(?:zip|7z|rar|chd|iso|rvz|wbfs|nsp|xci|pkg|bin|cue|gba|gbc|gb|nes|sfc|smc|nds|3ds|n64|z64))">([^<]+)</a>',
    ),
    "torrent_seed": CloudRuleProfile(
        name="torrent_seed",
        url_patterns=(r"^magnet:\?", r"\.torrent(?:\?|$)"),
        adapter_type="torrent_seed",
        browse_prefix="",
        rom_info_path="",
        groups=("No-Intro", "Redump", "TOSEC", "MAME", "FinalBurn Neo"),
        subdir_regex="",
        rom_link_regex="",
    ),
}

DEFAULT_RULE_PROFILE = "minerva_archive"


def register_rule_profile(profile: CloudRuleProfile) -> None:
    """Register or replace a rule profile at runtime."""
    RULE_PROFILES[profile.name] = profile


def _load_external_profiles() -> dict[str, CloudRuleProfile]:
    """Load optional external JSON rule profiles without hardcoding third-party URLs."""
    raw = os.getenv("CLOUD_RULES_JSON", "").strip()
    if not raw:
        path_str = os.getenv("CLOUD_RULES_PATH", "").strip()
        if path_str and Path(path_str).is_file():
            raw = Path(path_str).read_text(encoding="utf-8")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    loaded: dict[str, CloudRuleProfile] = {}
    for name, item in data.items():
        if not isinstance(item, dict):
            continue
        loaded[name] = CloudRuleProfile(
            name=name,
            url_patterns=tuple(item.get("url_patterns") or ()),
            adapter_type=str(item.get("adapter_type") or "html_directory"),
            browse_prefix=str(item.get("browse_prefix") or "/browse/"),
            rom_info_path=str(item.get("rom_info_path") or "/rom?id={id}&format=json"),
            groups=tuple(item.get("groups") or DEFAULT_CLOUD_GROUPS),
            subdir_regex=str(item.get("subdir_regex") or CloudRuleProfile.subdir_regex),
            rom_link_regex=str(item.get("rom_link_regex") or CloudRuleProfile.rom_link_regex),
        )
    return loaded


def resolve_rules_for_url(url: str, preferred_profile: str = "") -> CloudRuleProfile:
    """Select the matching rule profile for a given archive URL or torrent/magnet source."""
    profiles = {**RULE_PROFILES, **_load_external_profiles()}
    if preferred_profile and preferred_profile in profiles:
        return profiles[preferred_profile]
    low = (url or "").strip().lower()
    if low:
        for profile in profiles.values():
            for pat in profile.url_patterns:
                if re.search(pat, low, re.IGNORECASE):
                    return profile
    return profiles.get(DEFAULT_RULE_PROFILE, next(iter(profiles.values())))


def resolve_rules_for_torrent(source: str = "") -> CloudRuleProfile:
    """Return the dedicated rule profile for BT torrent / magnet sources."""
    return resolve_rules_for_url(source or "magnet:?", preferred_profile="torrent_seed")
