const CJK_RE = /[\u4e00-\u9fff]/;
const KANA_RE = /[\u3040-\u30ff]/;

export interface RomTitleLike {
  name?: string | null;
  fs_name_no_ext?: string | null;
  alternative_names?: readonly string[] | null;
}

/**
 * Picks a Chinese display title from `rom.name` or `rom.alternative_names`
 * when `preferChinese` is enabled, keeping original metadata untouched.
 */
export function resolveRomDisplayTitle(
  rom: RomTitleLike,
  preferChinese: boolean,
): string {
  const base = rom.name || rom.fs_name_no_ext || "";
  if (!preferChinese) return base;
  if (CJK_RE.test(base) && !KANA_RE.test(base)) return base;
  const alts = rom.alternative_names ?? [];
  const zh = alts.find((a) => CJK_RE.test(a) && !KANA_RE.test(a));
  return zh || base;
}
