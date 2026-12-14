<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RChip, RIcon } from "@/lib";
import api from "@/services/api";
import type { Platform } from "@/stores/platforms";
import { formatBytes } from "@/utils";

interface MinervaCatalogItem {
  path: string;
  group_name: string;
  name: string;
  size_text: string;
}

interface MinervaTask {
  gid: string;
  file_name: string;
  platform_folder: string;
  status: string;
  total_length: number;
  completed_length: number;
  progress_pct: number;
  download_speed: number;
  connections: number;
  num_seeders: number;
  eta_seconds: number | null;
  error: string;
}

const props = defineProps<{
  platform: Platform;
}>();

const emit = defineEmits<{
  synced: [];
}>();

const snackbar = useSnackbar();

const catalog = ref<MinervaCatalogItem[]>([]);
const syncedPaths = ref<string[]>([]);
const cloudEnabled = ref(false);
const cloudUrlInput = ref("");
const savingCloudUrl = ref(false);
const loadingCatalog = ref(false);
const togglingPaths = ref<string[]>([]);
const showNonGamePacks = ref(false);
const tasks = ref<MinervaTask[]>([]);
const coverStatus = ref<{
  total: number;
  ready: number;
  miss: number;
  done: number;
  running: boolean;
}>({ total: 0, ready: 0, miss: 0, done: 0, running: false });
const coverRatePerSec = ref(0);
let coverSessionStartDone: number | null = null;
let coverSessionStartAt: number | null = null;
const startingPrefetch = ref(false);
let pollTimer: ReturnType<typeof setInterval> | null = null;

const PLATFORM_ALIASES: Record<string, string[]> = {
  gba: ["game boy advance", "gba"],
  gbc: ["game boy color", "gbc"],
  gb: ["game boy"],
  nes: ["nintendo entertainment system"],
  famicom: ["nintendo entertainment system", "family computer"],
  fds: ["family computer disk system"],
  snes: ["super nintendo", "super famicom"],
  sfc: ["super nintendo", "super famicom"],
  sfam: ["super nintendo", "super famicom"],
  n64: ["nintendo 64"],
  "64dd": ["nintendo 64dd"],
  n64dd: ["nintendo 64dd"],
  ngc: ["gamecube"],
  gc: ["gamecube"],
  gamecube: ["gamecube"],
  nds: ["nintendo ds"],
  "nintendo-ds": ["nintendo ds"],
  "nintendo-dsi": ["nintendo dsi"],
  dsi: ["nintendo dsi"],
  "3ds": ["nintendo 3ds"],
  "nintendo-3ds": ["nintendo 3ds"],
  "new-nintendo-3ds": ["new nintendo 3ds"],
  switch: ["nintendo switch"],
  wii: ["nintendo - wii"],
  "wii u": ["wii u"],
  "wii-u": ["wii u"],
  wiiu: ["wii u"],
  vb: ["virtual boy"],
  virtualboy: ["virtual boy"],
  "g-and-w": ["game & watch"],
  gameandwatch: ["game & watch"],
  psx: ["sony - playstation"],
  ps1: ["sony - playstation"],
  ps2: ["playstation 2"],
  ps3: ["playstation 3"],
  psp: ["playstation portable"],
  psvita: ["playstation vita"],
  genesis: ["mega drive", "genesis"],
  md: ["mega drive", "genesis"],
  megadrive: ["mega drive", "genesis"],
  sms: ["master system"],
  sg1000: ["sg-1000"],
  "sg-1000": ["sg-1000"],
  segacd: ["mega cd", "sega cd"],
  segacd32: ["mega cd", "sega cd"],
  "sega-cd": ["mega cd", "sega cd"],
  sega32: ["sega - 32x"],
  sega32x: ["sega - 32x"],
  "32x": ["sega - 32x"],
  gg: ["game gear"],
  gamegear: ["game gear"],
  saturn: ["saturn"],
  dc: ["dreamcast"],
  dreamcast: ["dreamcast"],
  pce: ["pc engine - turbografx-16"],
  tg16: ["pc engine - turbografx-16"],
  turbografx16: ["pc engine - turbografx-16"],
  "turbografx-cd": ["pc engine cd", "turbografx cd"],
  pcecd: ["pc engine cd", "turbografx cd"],
  supergrafx: ["supergrafx"],
  "pc-fx": ["pc-fx"],
  pcfx: ["pc-fx"],
  "pc-8800-series": ["nec - pc-88"],
  "pc-9800-series": ["nec - pc-98"],
  neogeo: ["neo geo", "neogeo"],
  neogeoaes: ["neo geo", "neogeo", "darksoft neo geo", "finalburn neo"],
  neogeomvs: ["neo geo", "neogeo", "darksoft neo geo", "finalburn neo"],
  neogeocd: ["neo geo cd"],
  "neo-geo-cd": ["neo geo cd"],
  ngp: ["neogeo pocket", "neo geo pocket", "finalburn neo ngp"],
  "neo-geo-pocket": ["neogeo pocket", "neo geo pocket"],
  ngpc: ["neogeo pocket color", "neo geo pocket color"],
  "neo-geo-pocket-color": ["neogeo pocket color", "neo geo pocket color"],
  cps1: ["finalburn neo arcade", "mame roms"],
  cps2: ["darksoft cps2", "finalburn neo arcade"],
  cps3: ["darksoft cps3", "play system iii"],
  channelf: ["fairchild - channel f", "finalburn neo channelf"],
  fairchild: ["fairchild - channel f"],
  naomi: ["sega - naomi", "naomi"],
  dos: ["total dos collection games", "ibm - pc and compatibles"],
  msdos: ["total dos collection games"],
  "pc-dos": ["total dos collection games"],
  teknoparrot: ["teknoparrot"],
  ws: ["wonderswan"],
  wonderswan: ["wonderswan"],
  wsc: ["wonderswan color"],
  "wonderswan-color": ["wonderswan color"],
  atari2600: ["atari 2600"],
  atari5200: ["atari 5200"],
  atari7800: ["atari 7800"],
  atari8bit: ["atari - 8-bit family"],
  atari800: ["atari - 8-bit family"],
  "atari-st": ["atari st"],
  atarist: ["atari st"],
  lynx: ["atari lynx"],
  jaguar: ["atari jaguar"],
  "atari-jaguar-cd": ["jaguar cd"],
  jaguarcd: ["jaguar cd"],
  c64: ["commodore 64"],
  "c-plus-4": ["commodore - plus-4"],
  "vic-20": ["vic-20"],
  amiga: ["commodore - amiga"],
  "amiga-cd": ["amiga cd"],
  "amiga-cd32": ["amiga cd32"],
  "commodore-cdtv": ["amiga cdtv"],
  msx: ["microsoft - msx", "finalburn neo msx"],
  msx2: ["microsoft - msx2"],
  zxs: ["zx spectrum"],
  xbox: ["microsoft - xbox"],
  xbox360: ["xbox 360"],
  ngage: ["n-gage"],
  "n-gage": ["n-gage"],
  "mega-duck-slash-cougar-boy": ["mega duck"],
  "philips-cd-i": ["philips - cd-i"],
  cdi: ["philips - cd-i"],
  mac: ["apple - macintosh"],
  arcade: ["finalburn neo arcade", "mame roms (non-merged)", "mame roms (merged)", "redump arcade"],
  fbneo: ["finalburn neo"],
  mame: ["mame roms", "mame chds"],
  "mame-advmame": ["mame roms"],
  hbmame: ["hbmame"],
  igs: ["polygame master", "igs pgm", "finalburn neo arcade"],
};

const STOP_WORDS = new Set(["and", "the", "for", "with", "system", "series"]);

function tokenizeWords(val: string): string[] {
  return val
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim()
    .split(/\s+/)
    .filter((w) => w.length >= 2 && !STOP_WORDS.has(w));
}

function hasWordMatch(hay: string, token: string): boolean {
  if (token.length <= 3) {
    const escaped = token.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`(^|[^a-z0-9])${escaped}([^a-z0-9]|$)`).test(hay);
  }
  return hay.includes(token);
}

function isExcludedPack(item: MinervaCatalogItem): boolean {
  const hay = `${item.group_name} ${item.name}`.toLowerCase();
  if (
    hay.includes("(encrypted)") ||
    hay.includes("(cdn)") ||
    hay.includes("development kit") ||
    hay.includes("(dev)") ||
    hay.includes("(lotcheck)") ||
    hay.includes("(deprecated)") ||
    hay.includes("source code -") ||
    hay.includes("download play") ||
    hay.includes("multiboot") ||
    hay.includes("play-yan") ||
    hay.includes("dsvision") ||
    hay.includes("hard drives") ||
    hay.includes("bios") ||
    hay.includes("firmware") ||
    hay.includes("disc keys") ||
    hay.includes("sbi subchannels") ||
    hay.includes("- gdi files") ||
    hay.includes("gameshark") ||
    hay.includes("npdp carts") ||
    hay.includes("memory card") ||
    hay.includes("visual memory unit") ||
    hay.includes("starlight fun center") ||
    hay.includes("kiosk video") ||
    hay.includes("(video)") ||
    hay.includes("(e-reader)") ||
    hay.includes("amiibo") ||
    hay.includes("wallpapers") ||
    hay.includes("sdks") ||
    hay.includes("rollback ") ||
    hay.includes("bios-devices") ||
    hay.includes("mame extras") ||
    hay.includes("mame multimedia") ||
    hay.includes("reference sets")
  ) {
    return true;
  }
  return false;
}

function packBadgeText(item: MinervaCatalogItem): string {
  const low = item.name.toLowerCase();
  if (isExcludedPack(item)) return "加密/系統/非遊戲";
  if (low.includes("(aftermarket)")) return "同人/自製";
  if (low.includes("(private)")) return "非公開/稀有";
  return "可玩 ROM";
}

function aliasMatchesHay(term: string, hay: string): boolean {
  if (!hay.includes(term)) return false;
  if (
    term === "game boy" &&
    (hay.includes("advance") || hay.includes("color"))
  ) {
    return false;
  }
  if (
    term === "sony - playstation" &&
    (hay.includes("playstation 2") ||
      hay.includes("playstation 3") ||
      hay.includes("portable") ||
      hay.includes("vita"))
  ) {
    return false;
  }
  if (
    (term === "neo geo pocket" || term === "neogeo pocket") &&
    (hay.includes("neo geo pocket color") || hay.includes("neogeo pocket color"))
  ) {
    return false;
  }
  if (term === "nintendo - wii" && hay.includes("wii u")) {
    return false;
  }
  if (term === "nintendo ds" && hay.includes("nintendo dsi")) {
    return false;
  }
  if (term === "nintendo 64" && hay.includes("nintendo 64dd")) {
    return false;
  }
  if (term === "wonderswan" && hay.includes("wonderswan color")) {
    return false;
  }
  if (term === "atari jaguar" && hay.includes("jaguar cd")) {
    return false;
  }
  if (term === "commodore - amiga" && hay.includes("amiga cd")) {
    return false;
  }
  if (term === "amiga cd" && (hay.includes("amiga cd32") || hay.includes("amiga cdtv"))) {
    return false;
  }
  if (term === "microsoft - msx" && hay.includes("msx2")) {
    return false;
  }
  if (term === "microsoft - xbox" && hay.includes("xbox 360")) {
    return false;
  }
  return true;
}

const allMatchingPacks = computed(() => {
  const keys = [
    props.platform.fs_slug,
    props.platform.slug,
    props.platform.name,
    props.platform.display_name,
  ]
    .map((k) => k?.toLowerCase().trim())
    .filter((k): k is string => Boolean(k));

  const aliasTerms = new Set<string>();
  const keyTokenSets: string[][] = [];
  for (const k of keys) {
    const aliases = PLATFORM_ALIASES[k];
    if (aliases) {
      for (const a of aliases) aliasTerms.add(a);
    } else {
      const toks = tokenizeWords(k);
      if (toks.length > 0) keyTokenSets.push(toks);
    }
  }

  return catalog.value
    .filter((item) => {
      const hay = `${item.group_name} ${item.name}`.toLowerCase();
      if (hay.includes("source code -")) return false;
      for (const term of aliasTerms) {
        if (aliasMatchesHay(term, hay)) return true;
      }
      if (aliasTerms.size === 0 && keyTokenSets.length > 0) {
        return keyTokenSets.some((toks) =>
          toks.every((t) => hasWordMatch(hay, t)),
        );
      }
      return false;
    })
    .sort((a, b) => {
      const aEx = isExcludedPack(a) ? 2 : 0;
      const bEx = isExcludedPack(b) ? 2 : 0;
      if (aEx !== bEx) return aEx - bEx;
      const aSub = /aftermarket|private/i.test(a.name) ? 1 : 0;
      const bSub = /aftermarket|private/i.test(b.name) ? 1 : 0;
      if (aSub !== bSub) return aSub - bSub;
      return a.name.localeCompare(b.name);
    });
});

const hiddenNonGameCount = computed(
  () =>
    allMatchingPacks.value.filter(
      (item) => isExcludedPack(item) && !syncedPaths.value.includes(item.path),
    ).length,
);

const matchingPacks = computed(() => {
  if (showNonGamePacks.value) return allMatchingPacks.value;
  return allMatchingPacks.value.filter(
    (item) => !isExcludedPack(item) || syncedPaths.value.includes(item.path),
  );
});

const visibleTasks = computed(() => {
  const slug = props.platform.fs_slug.toLowerCase();
  return tasks.value.filter(
    (t) =>
      t.platform_folder.toLowerCase() === slug &&
      (t.status === "downloading" ||
        t.status === "paused" ||
        t.status === "queued" ||
        t.status === "error"),
  );
});

async function loadCatalogAndSynced() {
  loadingCatalog.value = true;
  try {
    const cfgRes = await api.get<{ enabled: boolean; archive_url: string }>(
      "/minerva/config",
    );
    cloudEnabled.value = Boolean(cfgRes.data.enabled);
    cloudUrlInput.value = cfgRes.data.archive_url ?? "";
    if (!cloudEnabled.value) {
      catalog.value = [];
      syncedPaths.value = [];
      return;
    }
    const [catRes, syncRes] = await Promise.all([
      api.get<{ platforms: MinervaCatalogItem[] }>("/minerva/catalog"),
      api.get<{ paths: string[] }>(
        `/minerva/library/${props.platform.id}/synced`,
      ),
    ]);
    catalog.value = catRes.data.platforms ?? [];
    syncedPaths.value = syncRes.data.paths ?? [];
  } catch {
    // ignore if catalog unavailable
  } finally {
    loadingCatalog.value = false;
  }
}

async function enableCloudUrl() {
  if (!cloudUrlInput.value.trim()) return;
  savingCloudUrl.value = true;
  try {
    await api.post("/minerva/config", { archive_url: cloudUrlInput.value.trim() });
    snackbar.success("已設定雲端清單網址並啟用模組");
    await loadCatalogAndSynced();
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "設定雲端清單網址失敗");
  } finally {
    savingCloudUrl.value = false;
  }
}

async function refreshCatalog() {
  loadingCatalog.value = true;
  try {
    const { data } = await api.get<{ platforms: MinervaCatalogItem[] }>(
      "/minerva/catalog",
      { params: { refresh: true } },
    );
    catalog.value = data.platforms ?? [];
    snackbar.success(`已更新 Minerva 線上目錄（共 ${catalog.value.length} 個清單）`);
  } catch {
    snackbar.error("更新 Minerva 線上目錄失敗");
  } finally {
    loadingCatalog.value = false;
  }
}

async function togglePack(item: MinervaCatalogItem) {
  if (togglingPaths.value.includes(item.path)) return;
  const wasActive = syncedPaths.value.includes(item.path);
  togglingPaths.value = [...togglingPaths.value, item.path];

  // Optimistic update so the chip immediately highlights/unhighlights without waiting.
  if (wasActive) {
    syncedPaths.value = syncedPaths.value.filter((p) => p !== item.path);
  } else {
    syncedPaths.value = [...syncedPaths.value, item.path];
  }

  try {
    if (wasActive) {
      const { data } = await api.delete<{ deleted: number }>(
        `/minerva/library/${props.platform.id}/missing`,
        { params: { path: item.path } },
      );
      snackbar.success(
        `已從遊戲庫移除「${item.name}」${data.deleted > 0 ? `（清理 ${data.deleted} 筆未下載雲端項目）` : ""}`,
      );
    } else {
      const { data } = await api.post<{ added: number; skipped: number }>(
        "/minerva/library/sync",
        {
          platform_id: props.platform.id,
          path: item.path,
          name: item.name,
          region: "",
        },
      );
      snackbar.success(
        `已將「${item.name}」納入遊戲庫（新增 ${data.added} 款雲端遊戲）`,
      );
    }
    emit("synced");
  } catch (err: unknown) {
    // Rollback optimistic highlight on error.
    if (wasActive) {
      if (!syncedPaths.value.includes(item.path)) {
        syncedPaths.value = [...syncedPaths.value, item.path];
      }
    } else {
      syncedPaths.value = syncedPaths.value.filter((p) => p !== item.path);
    }
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "切換 Minerva 雲端清單失敗");
  } finally {
    togglingPaths.value = togglingPaths.value.filter((p) => p !== item.path);
  }
}

async function loadPlatformTasks() {
  try {
    const prevActive = new Set(
      tasks.value
        .filter((t) => t.status === "downloading" || t.status === "paused")
        .map((t) => t.gid),
    );
    const { data } = await api.get<{ tasks: MinervaTask[] }>("/minerva/tasks", {
      params: { platform_folder: props.platform.fs_slug },
    });
    tasks.value = data.tasks;

    let anyCompleted = false;
    for (const t of data.tasks) {
      if (prevActive.has(t.gid) && t.status === "completed") {
        anyCompleted = true;
        snackbar.success(`已完成 BT 下載並入庫：${t.file_name}`);
      }
    }
    if (anyCompleted) {
      emit("synced");
    }
  } catch {
    // ignore transient poll errors
  }
}

async function loadCoverStatus() {
  try {
    const { data } = await api.get<{
      total: number;
      ready: number;
      miss: number;
      done: number;
      running: boolean;
    }>(`/minerva/covers/status/${props.platform.id}`);
    const now = Date.now();
    if (data.running) {
      if (coverSessionStartDone === null || coverSessionStartAt === null || data.done < coverSessionStartDone) {
        coverSessionStartDone = data.done;
        coverSessionStartAt = now;
      } else if (data.done > coverSessionStartDone && now > coverSessionStartAt) {
        const dt = (now - coverSessionStartAt) / 1000;
        coverRatePerSec.value = Number(((data.done - coverSessionStartDone) / dt).toFixed(1));
      }
    } else {
      coverSessionStartDone = null;
      coverSessionStartAt = null;
      coverRatePerSec.value = 0;
    }
    coverStatus.value = data;
  } catch {
    // ignore transient error
  }
}

async function startCoverPrefetch(silent = false) {
  startingPrefetch.value = true;
  try {
    const { data } = await api.post<{
      total: number;
      ready: number;
      miss: number;
      done: number;
      running: boolean;
    }>(`/minerva/covers/prefetch/${props.platform.id}`);
    coverStatus.value = data;
    if (!silent) {
      snackbar.success("已啟動背景批次預抓封面");
    }
  } catch (err: unknown) {
    if (!silent) {
      const e = err as { response?: { data?: { detail?: string } } };
      snackbar.error(e?.response?.data?.detail || "啟動背景預抓封面失敗");
    }
  } finally {
    startingPrefetch.value = false;
  }
}

async function pauseTask(gid: string) {
  await api.post(`/minerva/tasks/${gid}/pause`);
  await loadPlatformTasks();
}

async function resumeTask(gid: string) {
  await api.post(`/minerva/tasks/${gid}/resume`);
  await loadPlatformTasks();
}

async function cancelTask(gid: string) {
  await api.delete(`/minerva/tasks/${gid}`);
  await loadPlatformTasks();
}

function formatEta(sec: number | null): string {
  if (sec === null || sec <= 0) return "--";
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}m${s}s`;
}

watch(
  () => props.platform.id,
  async () => {
    coverSessionStartDone = null;
    coverSessionStartAt = null;
    coverRatePerSec.value = 0;
    await Promise.all([
      loadCatalogAndSynced(),
      loadPlatformTasks(),
      loadCoverStatus(),
    ]);
    if (
      !coverStatus.value.running &&
      (coverStatus.value.done < coverStatus.value.total ||
        (props.platform.cloud_rom_count ?? 0) > 0)
    ) {
      void startCoverPrefetch(true);
    }
  },
  { immediate: true },
);

onMounted(() => {
  pollTimer = setInterval(() => {
    void loadPlatformTasks();
    if (coverStatus.value.running || coverStatus.value.done < coverStatus.value.total) {
      void loadCoverStatus();
    }
  }, 2500);
});

onUnmounted(() => {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
});
</script>

<template>
  <div
    v-if="matchingPacks.length > 0 || visibleTasks.length > 0 || !loadingCatalog"
    class="r-minerva-bar"
  >
    <div v-if="!cloudEnabled && !loadingCatalog" class="r-minerva-bar__row">
      <div class="r-minerva-bar__label">
        <RIcon name="mdi-cloud-off-outline" :size="16" />
        <span>雲端清單模組未啟用</span>
      </div>
      <div class="r-minerva-bar__chips" style="flex: 1">
        <input
          v-model="cloudUrlInput"
          type="url"
          placeholder="請輸入雲端清單來源網址（https://...）以啟用"
          style="flex: 1; min-width: 240px; padding: 4px 10px; border-radius: 8px; border: 1px solid rgba(255,255,255,0.2); background: transparent; color: inherit;"
        />
        <RButton
          variant="tonal"
          size="sm"
          :disabled="savingCloudUrl || !cloudUrlInput.trim()"
          @click="enableCloudUrl"
        >
          {{ savingCloudUrl ? "啟用中..." : "啟用雲端清單" }}
        </RButton>
      </div>
    </div>

    <div v-else class="r-minerva-bar__row">
      <div class="r-minerva-bar__label">
        <RIcon name="mdi-cloud-outline" :size="16" />
        <span>Minerva 雲端清單</span>
        <span class="r-minerva-bar__count">
          ({{ syncedPaths.length > 0 ? `已啟用 ${syncedPaths.length} / ` : "" }}共 {{ matchingPacks.length }} 項)
        </span>
      </div>

      <div class="r-minerva-bar__chips">
        <button
          v-for="item in matchingPacks"
          :key="item.path"
          type="button"
          class="r-minerva-bar__chip"
          :class="{ 'r-minerva-bar__chip--active': syncedPaths.includes(item.path) }"
          :disabled="togglingPaths.includes(item.path)"
          @click="togglePack(item)"
        >
          <RIcon
            :name="
              syncedPaths.includes(item.path)
                ? 'mdi-check-circle'
                : 'mdi-plus-circle-outline'
            "
            :size="14"
          />
          <span
            class="r-minerva-bar__tag"
            :class="{
              'r-minerva-bar__tag--playable': !isExcludedPack(item),
              'r-minerva-bar__tag--excluded': isExcludedPack(item),
            }"
          >
            {{ packBadgeText(item) }}
          </span>
          <span>[{{ item.group_name }}] {{ item.name }}</span>
          <span class="r-minerva-bar__size">
            {{ togglingPaths.includes(item.path) ? "背景同步中..." : item.size_text }}
          </span>
        </button>

        <RButton
          v-if="hiddenNonGameCount > 0"
          variant="text"
          size="sm"
          @click="showNonGamePacks = !showNonGamePacks"
        >
          {{
            showNonGamePacks
              ? "隱藏加密/系統清單"
              : `顯示加密/系統清單 (${hiddenNonGameCount})`
          }}
        </RButton>

        <RButton
          v-if="matchingPacks.length === 0"
          variant="text"
          size="sm"
          :disabled="loadingCatalog"
          @click="refreshCatalog"
        >
          <RIcon name="mdi-refresh" />
          {{ loadingCatalog ? "載入目錄中..." : "更新 Minerva 線上目錄" }}
        </RButton>
      </div>
    </div>

    <div v-if="coverStatus.total > 0" class="r-minerva-bar__covers">
      <div class="r-minerva-bar__covers-top">
        <span class="r-minerva-bar__covers-text">
          封面快取進度：<strong>{{ coverStatus.done }} / {{ coverStatus.total }}</strong>
          （已抓到 {{ coverStatus.ready }} · 查無封面 {{ coverStatus.miss }}<template v-if="coverStatus.done < coverStatus.total"> · 剩餘 {{ coverStatus.total - coverStatus.done }}</template>）
          <template v-if="coverStatus.running"> · 背景抓取中…</template>
        </span>
        <RButton
          v-if="!coverStatus.running && coverStatus.done < coverStatus.total"
          variant="tonal"
          size="sm"
          :disabled="startingPrefetch"
          @click="startCoverPrefetch(false)"
        >
          <RIcon name="mdi-image-sync-outline" />
          {{ startingPrefetch ? "啟動中..." : "背景預抓封面" }}
        </RButton>
      </div>
      <div class="r-minerva-bar__track">
        <div
          class="r-minerva-bar__fill r-minerva-bar__fill--cover"
          :style="{
            width: `${coverStatus.total > 0 ? Math.min(100, Math.round((coverStatus.done / coverStatus.total) * 100)) : 0}%`,
          }"
        />
      </div>
    </div>

    <div v-if="visibleTasks.length > 0" class="r-minerva-bar__tasks">
      <div class="r-minerva-bar__tasks-head">
        <span>Aria2 即時下載進度（{{ platform.fs_slug }}）</span>
      </div>
      <div
        v-for="task in visibleTasks"
        :key="task.gid"
        class="r-minerva-bar__task"
      >
        <div class="r-minerva-bar__task-top">
          <div class="r-minerva-bar__task-info">
            <span class="r-minerva-bar__task-name">{{ task.file_name }}</span>
            <span class="r-minerva-bar__task-meta">
              {{ formatBytes(task.completed_length) }} /
              {{ formatBytes(task.total_length) }}
              <template v-if="task.status === 'downloading'">
                · {{ formatBytes(task.download_speed) }}/s · Peers:
                {{ task.connections }} (Seeds: {{ task.num_seeders }}) · 剩餘
                {{ formatEta(task.eta_seconds) }}
              </template>
              <template v-else-if="task.status === 'queued'">
                · 同種子包已有下載中任務，排隊等待自動接續
              </template>
              <template v-else-if="task.error"> · {{ task.error }}</template>
            </span>
          </div>
          <div class="r-minerva-bar__task-actions">
            <RChip
              :color="
                task.status === 'error'
                  ? 'error'
                  : task.status === 'queued'
                    ? 'warning'
                    : 'primary'
              "
              size="sm"
            >
              {{
                task.status === "error"
                  ? "失敗"
                  : task.status === "queued"
                    ? "排隊中"
                    : `${task.progress_pct}%`
              }}
            </RChip>
            <RButton
              v-if="task.status === 'downloading'"
              variant="text"
              size="sm"
              @click="pauseTask(task.gid)"
            >
              <RIcon name="mdi-pause" />
            </RButton>
            <RButton
              v-else-if="task.status === 'paused'"
              variant="text"
              size="sm"
              @click="resumeTask(task.gid)"
            >
              <RIcon name="mdi-play" />
            </RButton>
            <RButton variant="text" size="sm" @click="cancelTask(task.gid)">
              <RIcon name="mdi-close" />
            </RButton>
          </div>
        </div>
        <div class="r-minerva-bar__track">
          <div
            class="r-minerva-bar__fill"
            :style="{
              width: `${Math.min(100, Math.max(0, task.progress_pct))}%`,
            }"
          />
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.r-minerva-bar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 8px 0 4px;
  padding: 10px 14px;
  border-radius: 12px;
  background: color-mix(in srgb, var(--r-color-surface) 78%, transparent);
  border: 1px solid color-mix(in srgb, var(--r-color-on-surface) 10%, transparent);
}

.r-minerva-bar__row {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}

.r-minerva-bar__label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--r-color-on-surface-variant);
  white-space: nowrap;
}

.r-minerva-bar__count {
  font-weight: 400;
  opacity: 0.78;
}

.r-minerva-bar__chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.r-minerva-bar__chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border-radius: 999px;
  border: 1px solid rgba(148, 163, 184, 0.28);
  background: rgba(15, 23, 42, 0.45);
  color: rgba(226, 232, 240, 0.85);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.r-minerva-bar__chip:hover:not(:disabled) {
  border-color: rgba(125, 211, 252, 0.65);
  background: rgba(30, 41, 59, 0.75);
  color: #ffffff;
}

.r-minerva-bar__chip--active {
  background: linear-gradient(135deg, #2563eb, #0ea5e9);
  color: #ffffff;
  border-color: #7dd3fc;
  font-weight: 700;
  box-shadow: 0 0 12px rgba(56, 189, 248, 0.45);
}

.r-minerva-bar__chip--active:hover:not(:disabled) {
  background: linear-gradient(135deg, #1d4ed8, #0284c7);
  border-color: #bae6fd;
}

.r-minerva-bar__chip:disabled {
  opacity: 0.6;
  cursor: wait;
}

.r-minerva-bar__size {
  opacity: 0.72;
  font-size: 11px;
}

.r-minerva-bar__tag {
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 999px;
}

.r-minerva-bar__tag--playable {
  background: rgba(16, 185, 129, 0.22);
  color: #6ee7b7;
}

.r-minerva-bar__chip--active .r-minerva-bar__tag--playable {
  background: rgba(255, 255, 255, 0.22);
  color: #ffffff;
}

.r-minerva-bar__tag--excluded {
  background: rgba(245, 158, 11, 0.2);
  color: #fcd34d;
}

.r-minerva-bar__tasks {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 8px;
  border-top: 1px solid color-mix(in srgb, var(--r-color-on-surface) 8%, transparent);
}

.r-minerva-bar__tasks-head {
  font-size: 12px;
  font-weight: 600;
  color: var(--r-color-on-surface-variant);
}

.r-minerva-bar__task {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.r-minerva-bar__task-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.r-minerva-bar__task-info {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.r-minerva-bar__task-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--r-color-on-surface);
}

.r-minerva-bar__task-meta {
  font-size: 11.5px;
  color: var(--r-color-on-surface-variant);
}

.r-minerva-bar__task-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.r-minerva-bar__track {
  width: 100%;
  height: 4px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--r-color-on-surface) 12%, transparent);
  overflow: hidden;
}

.r-minerva-bar__fill {
  height: 100%;
  background: var(--r-color-primary);
  transition: width 0.25s ease;
}

.r-minerva-bar__covers {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding-top: 8px;
  border-top: 1px solid color-mix(in srgb, var(--r-color-on-surface) 8%, transparent);
}

.r-minerva-bar__covers-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.r-minerva-bar__covers-text {
  font-size: 12px;
  color: var(--r-color-on-surface-variant);
}

.r-minerva-bar__fill--cover {
  background: linear-gradient(90deg, #38bdf8, #34d399);
}
</style>
