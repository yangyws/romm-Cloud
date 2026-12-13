#!/usr/bin/env python3
"""RomM 遊戲庫批次中文化工具（零外部套件依賴，支援匯出、匯入對照表、與自動翻譯續傳）。

使用範例：
1. 自動翻譯（含中斷續傳快取 zh_cache.json）：
   python3 scripts/translate_romm_zh.py --url http://192.168.0.20:9080 --token YOUR_TOKEN --auto-translate

2. 匯出尚未有中文名稱的遊戲清單：
   python3 scripts/translate_romm_zh.py --url http://192.168.0.20:9080 --token YOUR_TOKEN --export missing.json

3. 匯入自訂 JSON / CSV 中文對照表：
   python3 scripts/translate_romm_zh.py --url http://192.168.0.20:9080 --token YOUR_TOKEN --from-file mapping.json
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def api_request(
    base_url: str,
    path: str,
    token: str = "",
    method: str = "GET",
    payload: dict | None = None,
) -> dict | list:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_all_roms(base_url: str, token: str, platform_id: int | None = None) -> list[dict]:
    items: list[dict] = []
    offset = 0
    limit = 500
    while True:
        qs = f"/api/roms?limit={limit}&offset={offset}"
        if platform_id is not None:
            qs += f"&platform_id={platform_id}"
        res = api_request(base_url, qs, token=token)
        batch = res.get("items", []) if isinstance(res, dict) else res
        if not batch:
            break
        items.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return items


def clean_title_for_translate(raw: str) -> str:
    # Remove trailing region/tag groups like (USA) (En,Fr) for cleaner translation
    cleaned = re.sub(r"\s*\([^)]*\)", "", raw).strip()
    return cleaned or raw


def translate_zh_tw(text: str) -> str:
    q = urllib.parse.quote(text)
    url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-TW&dt=t&q={q}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = [seg[0] for seg in (data[0] or []) if seg and seg[0]]
    return "".join(parts).strip()


def upload_mapping(
    base_url: str,
    token: str,
    mapping: dict[str, str],
    platform_id: int | None = None,
    aliases: dict[str, list[str]] | None = None,
    preserve_original: bool = True,
) -> tuple[int, int]:
    keys = list(mapping.keys())
    total_updated = 0
    total_skipped = 0
    for i in range(0, len(keys), 1000):
        chunk_keys = keys[i : i + 1000]
        chunk = {k: mapping[k] for k in chunk_keys}
        chunk_aliases = (
            {k: aliases[k] for k in chunk_keys if k in aliases}
            if aliases
            else {}
        )
        res = api_request(
            base_url,
            "/api/minerva/library/rename-zh",
            token=token,
            method="POST",
            payload={
                "names": chunk,
                "aliases": chunk_aliases,
                "preserve_original": preserve_original,
                "platform_id": platform_id,
            },
        )
        if isinstance(res, dict):
            total_updated += int(res.get("updated", 0))
            total_skipped += int(res.get("skipped", 0))
    return total_updated, total_skipped


def load_mapping_file(path: Path) -> dict[str, str]:
    if path.suffix.lower() == ".csv":
        out: dict[str, str] = {}
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            for row in reader:
                if len(row) >= 2 and row[0].strip() and row[1].strip():
                    if row[0].strip().lower() in {"fs_name", "name", "key"}:
                        continue
                    out[row[0].strip()] = row[1].strip()
        return out
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    raise ValueError("JSON 對照表必須是 { \"原檔名\": \"中文名稱\" } 物件格式")


def _to_tw(text: str, converter: object | None) -> str:
    if converter is not None:
        return converter.convert(text)  # type: ignore[attr-defined]
    return text


def fetch_yingw_tw_mapping() -> tuple[dict[str, str], dict[str, list[str]]]:
    """Fetch No-Intro/Redump/Arcade CSVs from yingw/rom-name-cn, convert to zh-TW, and build cross-region aliases."""
    converter = None
    try:
        import opencc  # type: ignore[import-not-found]
        converter = opencc.OpenCC("s2twp")
    except Exception:
        try:
            import opencc  # type: ignore[import-not-found]
            converter = opencc.OpenCC("s2t")
        except Exception:
            print("⚠️ 未安裝 opencc，將保留原始中文對照名稱（建議 pip install opencc-python-reimplemented 以轉為台灣繁體）。")

    req = urllib.request.Request(
        "https://api.github.com/repos/yingw/rom-name-cn/contents",
        headers={"User-Agent": "RomM-ZH-Tool/1.0", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        items = json.loads(resp.read().decode("utf-8"))

    csv_files = [it for it in items if isinstance(it, dict) and str(it.get("name", "")).endswith(".csv")]
    mapping: dict[str, str] = {}
    tw_to_en_titles: dict[str, list[str]] = {}
    for it in csv_files:
        dl_url = it.get("download_url")
        if not dl_url:
            continue
        try:
            r = urllib.request.Request(dl_url, headers={"User-Agent": "RomM-ZH-Tool/1.0"})
            with urllib.request.urlopen(r, timeout=20) as f:
                raw = f.read().decode("utf-8-sig", "replace")
            reader = csv.reader(raw.splitlines())
            header = next(reader, None)
            is_arcade_3col = bool(
                header and len(header) >= 3 and header[0].strip().lower() == "mame name"
            )
            for row in reader:
                if is_arcade_3col:
                    if len(row) < 3:
                        continue
                    mame_key = row[0].strip()
                    en_name = row[1].strip()
                    cn_name = row[2].strip()
                    if not cn_name:
                        continue
                    tw_name = _to_tw(cn_name, converter)
                    if mame_key:
                        mapping[mame_key] = tw_name
                    if en_name:
                        mapping[en_name] = tw_name
                        no_tags = clean_title_for_translate(en_name)
                        if no_tags and no_tags not in mapping:
                            mapping[no_tags] = tw_name
                        if no_tags:
                            tw_to_en_titles.setdefault(tw_name, [])
                            if no_tags not in tw_to_en_titles[tw_name]:
                                tw_to_en_titles[tw_name].append(no_tags)
                    continue

                if len(row) < 2:
                    continue
                en_name = row[0].strip()
                cn_name = row[1].strip()
                if not en_name or not cn_name or en_name.lower() in {"name en", "en"}:
                    continue
                tw_name = _to_tw(cn_name, converter)
                mapping[en_name] = tw_name
                no_tags = clean_title_for_translate(en_name)
                if no_tags and no_tags not in mapping:
                    mapping[no_tags] = tw_name
                if no_tags:
                    tw_to_en_titles.setdefault(tw_name, [])
                    if no_tags not in tw_to_en_titles[tw_name]:
                        tw_to_en_titles[tw_name].append(no_tags)
        except Exception as exc:
            print(f"略過 {it.get('name')}: {exc}")

    # Build cross-region aliases for each key (e.g. Rockman <-> Mega Man)
    cross_aliases: dict[str, list[str]] = {}
    for k, tw_name in mapping.items():
        peers = tw_to_en_titles.get(tw_name, [])
        if len(peers) > 1:
            k_clean = clean_title_for_translate(k)
            others = [p for p in peers if p != k and p != k_clean][:8]
            if others:
                cross_aliases[k] = others
    return mapping, cross_aliases


def fetch_gametdb_multilang() -> tuple[dict[str, str], dict[str, list[str]]]:
    """Fetch multi-language titles (ZHTW/JA/EN/KO/FR/DE/ES) from GameTDB XML packs."""
    tdb_urls = [
        "https://www.gametdb.com/wiitdb.zip",
        "https://www.gametdb.com/dstdb.zip",
        "https://www.gametdb.com/3dstdb.zip",
        "https://www.gametdb.com/ps3tdb.zip",
        "https://www.gametdb.com/switchtdb.zip",
    ]
    tw_names: dict[str, str] = {}
    multi_aliases: dict[str, list[str]] = {}
    for url in tdb_urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "RomM-ZH-Tool/1.0"})
            with urllib.request.urlopen(req, timeout=25) as r:
                raw_zip = r.read()
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                xml_files = [n for n in zf.namelist() if n.endswith(".xml")]
                if not xml_files:
                    continue
                root = ET.fromstring(zf.read(xml_files[0]))
            for g in root.findall("game"):
                loc_titles: dict[str, str] = {}
                for loc in g.findall("locale"):
                    lang = (loc.attrib.get("lang") or "").upper()
                    t_el = loc.find("title")
                    if lang and t_el is not None and t_el.text and t_el.text.strip():
                        loc_titles[lang] = t_el.text.strip()
                if not loc_titles:
                    continue
                all_vals = list(dict.fromkeys(loc_titles.values()))
                zhtw = loc_titles.get("ZHTW") or loc_titles.get("ZHCN") or ""
                en_title = loc_titles.get("EN") or ""
                ja_title = loc_titles.get("JA") or ""
                for anchor in (en_title, ja_title, g.attrib.get("name", "").strip()):
                    if not anchor:
                        continue
                    if zhtw and anchor not in tw_names:
                        tw_names[anchor] = zhtw
                    others = [v for v in all_vals if v != anchor][:8]
                    if others:
                        existing = multi_aliases.setdefault(anchor, [])
                        for o in others:
                            if o not in existing:
                                existing.append(o)
        except Exception as exc:
            print(f"略過 GameTDB {url}: {exc}")
    return tw_names, multi_aliases


def main() -> None:
    parser = argparse.ArgumentParser(description="RomM 遊戲庫批次中文化工具")
    parser.add_argument("--url", default="http://192.168.0.20:9080", help="RomM 伺服器網址")
    parser.add_argument("--token", default="", help="RomM API Token（Bearer）")
    parser.add_argument("--platform-id", type=int, default=None, help="只處理指定平台 ID")
    parser.add_argument("--export", type=Path, default=None, help="匯出尚未中文化的遊戲到 JSON 檔")
    parser.add_argument("--from-file", type=Path, default=None, help="從 JSON/CSV 對照表批次套用中文名稱")
    parser.add_argument("--sync-tw-db", action="store_true", help="下載 No-Intro/Redump/街機官方中文對照表並轉為台灣繁體（zh-TW）批次套用")
    parser.add_argument("--export-tw-db", type=Path, default=None, help="下載並匯出台灣繁體（zh-TW）對照表為 JSON 檔")
    parser.add_argument("--auto-translate", action="store_true", help="自動翻譯並套用繁體中文名稱（支援續傳）")
    parser.add_argument("--overwrite-name", action="store_true", help="覆寫 Rom.name（預設保留原始名稱並寫入別名欄位）")
    parser.add_argument("--cache", type=Path, default=Path("zh_cache.json"), help="翻譯快取檔案路徑")
    parser.add_argument("--delay", type=float, default=0.15, help="自動翻譯每次請求間隔秒數")
    args = parser.parse_args()

    if args.export_tw_db or args.sync_tw_db:
        print("正在下載 yingw/rom-name-cn 與 GameTDB 多國語系對照表並轉換為台灣繁體（zh-TW）...")
        tw_map, cross_aliases = fetch_yingw_tw_mapping()
        tdb_tw, tdb_aliases = fetch_gametdb_multilang()
        for k, v in tdb_tw.items():
            tw_map.setdefault(k, v)
        for k, alts in tdb_aliases.items():
            cur = cross_aliases.setdefault(k, [])
            for a in alts:
                if a not in cur:
                    cur.append(a)
        print(f"共整理 {len(tw_map)} 筆台灣繁體中文對照（含 {len(cross_aliases)} 筆跨國多語別名群組）。")
        if args.export_tw_db:
            args.export_tw_db.write_text(json.dumps(tw_map, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已匯出至 {args.export_tw_db}")
        if args.sync_tw_db:
            if not args.token:
                raise SystemExit("請提供 --token 才能套用到 RomM")
            updated, skipped = upload_mapping(
                args.url,
                args.token,
                tw_map,
                args.platform_id,
                aliases=cross_aliases,
                preserve_original=not args.overwrite_name,
            )
            print(f"套用完成！已更新 {updated} 款遊戲，略過 {skipped} 款。")
        return

    if not args.token:
        raise SystemExit("請提供 --token")

    if args.from_file:
        mapping = load_mapping_file(args.from_file)
        print(f"讀取對照表 {len(mapping)} 筆，開始套用到 RomM...")
        updated, skipped = upload_mapping(args.url, args.token, mapping, args.platform_id)
        print(f"完成！已更新 {updated} 款遊戲，略過 {skipped} 款。")
        return

    print("正在從 RomM 讀取遊戲清單...")
    roms = fetch_all_roms(args.url, args.token, args.platform_id)
    missing = [r for r in roms if not CJK_RE.search(r.get("name") or "")]
    print(f"共讀取 {len(roms)} 款遊戲，其中 {len(missing)} 款尚未有中文名稱。")

    if args.export:
        out_map = {
            (r.get("fs_name") or r.get("name")): ""
            for r in missing
            if (r.get("fs_name") or r.get("name"))
        }
        args.export.write_text(json.dumps(out_map, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已匯出 {len(out_map)} 筆待翻譯項目至 {args.export}")
        return

    if args.auto_translate:
        cache: dict[str, str] = {}
        if args.cache.exists():
            cache = json.loads(args.cache.read_text(encoding="utf-8"))

        pending_upload: dict[str, str] = {}
        for idx, rom in enumerate(missing, start=1):
            key = rom.get("fs_name") or rom.get("name") or ""
            if not key:
                continue
            if key in cache and cache[key]:
                pending_upload[key] = cache[key]
                continue
            clean = clean_title_for_translate(rom.get("name") or key)
            try:
                zh = translate_zh_tw(clean)
                if zh:
                    cache[key] = zh
                    pending_upload[key] = zh
            except Exception as exc:
                print(f"[{idx}/{len(missing)}] 翻譯失敗 {clean}: {exc}")
            if idx % 25 == 0:
                args.cache.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"進度：{idx}/{len(missing)}（已快取 {len(cache)} 筆）")
            time.sleep(args.delay)

        args.cache.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        if pending_upload:
            print(f"正在批次寫入 {len(pending_upload)} 筆中文名稱到 RomM...")
            updated, skipped = upload_mapping(args.url, args.token, pending_upload, args.platform_id)
            print(f"完成！已更新 {updated} 款遊戲，略過 {skipped} 款。")
        return

    parser.print_help()


if __name__ == "__main__":
    main()
