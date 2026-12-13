<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RIcon } from "@/lib";
import api from "@/services/api";
import platformApi from "@/services/api/platform";
import storePlatforms, { type Platform } from "@/stores/platforms";

interface MinervaCatalogItem {
  path: string;
  group_name: string;
  name: string;
  size_text: string;
}

const REGIONS = [
  { key: "USA", label: "美版 (USA) — 推薦，不重複" },
  { key: "Japan", label: "日版 (Japan)" },
  { key: "Asia", label: "台/港/中 (Taiwan / China / HK)" },
  { key: "Europe", label: "歐版 (Europe)" },
  { key: "", label: "全部地區（檔案數量較多）" },
] as const;

const PLATFORM_MAP: Array<[string[], string]> = [
  [["gba", "game boy advance"], "Nintendo - Game Boy Advance"],
  [["gbc", "game boy color"], "Nintendo - Game Boy Color"],
  [["gb", "game boy"], "Nintendo - Game Boy"],
  [["sfc", "snes", "super nintendo"], "Nintendo - Super Nintendo Entertainment System"],
  [["fc", "nes", "famicom", "nintendo entertainment system"], "Nintendo - Nintendo Entertainment System"],
  [["n64", "nintendo 64"], "Nintendo - Nintendo 64"],
  [["3ds", "nintendo 3ds"], "Nintendo - Nintendo 3DS"],
  [["nds", "nintendo ds"], "Nintendo - Nintendo DS"],
  [["psp", "playstation portable"], "Sony - PlayStation Portable"],
  [["ps2", "playstation 2"], "Sony - PlayStation 2"],
  [["ps1", "psx", "playstation"], "Sony - PlayStation"],
  [["md", "genesis", "mega drive"], "Sega - Mega Drive - Genesis"],
  [["gg", "game gear"], "Sega - Game Gear"],
  [["wiiu", "wii u"], "Nintendo - Wii U"],
];

const snackbar = useSnackbar();
const platformsStore = storePlatforms();

const rommPlatforms = ref<Platform[]>([]);
const selectedPlatformId = ref<number | null>(null);
const catalog = ref<MinervaCatalogItem[]>([]);
const catalogFilter = ref("");
const selectedCatalogPath = ref("");
const selectedRegion = ref("USA");

const loading = ref(false);
const syncing = ref(false);
const clearing = ref(false);
const initializingPlatforms = ref(false);
const syncingTwNames = ref(false);
const twSyncPlatformId = ref<number | "all">("all");
interface TwDiffEntry {
  source: string;
  key: string;
  old: string;
  new: string;
  type: "added" | "updated";
}
const twSyncStatus = ref<{
  running: boolean;
  phase: string;
  current: number;
  total: number;
  updated: number;
  skipped: number;
  dictionary_entries: number;
  source_pushed_at?: string;
  fetched_at?: number;
  source_updated?: boolean;
  platform_label?: string;
  checked_sources?: string[];
  updated_sources?: string[];
  diff_added?: number;
  diff_updated?: number;
  diff_entries?: TwDiffEntry[];
  updated_roms?: Array<{ name: string; zh: string }>;
  error: string;
} | null>(null);
let twPollTimer: ReturnType<typeof setInterval> | null = null;
const savingCloudConfig = ref(false);

const twSourceDateText = computed(() => {
  const s = twSyncStatus.value?.source_pushed_at;
  if (!s) return "";
  return s.replace("T", " ").replace("Z", " UTC");
});

const twSyncPct = computed(() => {
  const s = twSyncStatus.value;
  if (!s) return 0;
  if (s.phase === "done") return 100;
  if (s.phase === "fetching_dict" || !s.total) return 10;
  return Math.min(99, Math.round((s.current / s.total) * 100));
});

const twSyncText = computed(() => {
  const s = twSyncStatus.value;
  if (!s) return "";
  if (s.phase === "fetching_dict") {
    return "正在逐一比對各平台 CSV 雜湊 (SHA) 與來源異動...";
  }
  if (s.phase === "matching") {
    return `正在寫入遊戲中文別名：${s.current.toLocaleString()} / ${s.total.toLocaleString()}（已更新 ${s.updated.toLocaleString()} 款，對照庫 ${s.dictionary_entries.toLocaleString()} 筆）`;
  }
  if (s.phase === "done") {
    const scope = s.platform_label ? `[${s.platform_label}] ` : "";
    const checkedN = s.checked_sources?.length || 0;
    const updN = s.updated_sources?.length || 0;
    const srcTag = s.source_updated
      ? `偵測到 ${updN}/${checkedN} 個來源 CSV 有更新`
      : `已檢查 ${checkedN} 個來源 CSV，皆未異動`;
    return `${scope}${srcTag}；遊戲更新 ${s.updated.toLocaleString()} 款（略過 ${s.skipped.toLocaleString()} 款，對照庫 ${s.dictionary_entries.toLocaleString()} 筆）`;
  }
  if (s.phase === "error") {
    return `同步失敗：${s.error}`;
  }
  return "";
});
const showAdvancedRules = ref(false);
const cloudEnabled = ref(false);
const cloudConfig = ref({
  archive_url: "",
  adapter_type: "html_directory",
  browse_prefix: "/browse/",
  rom_info_path: "/rom?id={id}&format=json",
  groups_text: "",
  subdir_regex: "",
  rom_link_regex: "",
});

async function handleInitEmptyPlatforms() {
  initializingPlatforms.value = true;
  try {
    const { data } = await api.post<{ created: string[]; total_folders: number }>(
      "/minerva/platforms/init-empty",
    );
    platformsStore.setShowEmptyPlatforms(true);
    const platforms = await platformsStore.fetchPlatforms({ force: true });
    rommPlatforms.value = platforms;
    snackbar.success(
      data.created.length > 0
        ? `已建立 ${data.created.length} 個新平台（${data.created.join(", ")}）並顯示於側邊欄`
        : `所有資料夾（共 ${data.total_folders} 個）都已在平台清單中，已開啟側邊欄顯示`,
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "初始化平台資料夾失敗");
  } finally {
    initializingPlatforms.value = false;
  }
}

function stopTwSyncPoll() {
  if (twPollTimer) {
    clearInterval(twPollTimer);
    twPollTimer = null;
  }
}

async function pollTwSyncStatus(notifyOnFinish = true) {
  try {
    const { data } = await api.get<{
      running: boolean;
      phase: string;
      current: number;
      total: number;
      updated: number;
      skipped: number;
      dictionary_entries: number;
      source_pushed_at?: string;
      fetched_at?: number;
      source_updated?: boolean;
      error: string;
    }>("/minerva/library/sync-tw-names/status");
    if (data.phase !== "idle" || data.running || data.source_pushed_at) {
      twSyncStatus.value = data;
    }
    syncingTwNames.value = Boolean(data.running);
    if (!data.running) {
      stopTwSyncPoll();
      if (notifyOnFinish && data.phase === "done") {
        snackbar.success(
          `繁體中文名稱同步完成：更新 ${data.updated} 款遊戲（對照庫 ${data.dictionary_entries} 筆）`,
        );
      } else if (notifyOnFinish && data.phase === "error") {
        snackbar.error(data.error || "繁體中文名稱同步失敗");
      }
    }
  } catch {
    // ignore transient poll errors
  }
}

async function handleSyncTwNames(forceRefresh = false) {
  syncingTwNames.value = true;
  try {
    const pidQuery =
      twSyncPlatformId.value !== "all" ? `&platform_id=${twSyncPlatformId.value}` : "";
    const { data } = await api.post<{
      running: boolean;
      phase: string;
      current: number;
      total: number;
      updated: number;
      skipped: number;
      dictionary_entries: number;
      source_pushed_at?: string;
      fetched_at?: number;
      source_updated?: boolean;
      platform_label?: string;
      checked_sources?: string[];
      updated_sources?: string[];
      diff_added?: number;
      diff_updated?: number;
      diff_entries?: TwDiffEntry[];
      updated_roms?: Array<{ name: string; zh: string }>;
      error: string;
    }>(
      `/minerva/library/sync-tw-names?check_update=true&force_refresh=${forceRefresh ? "true" : "false"}${pidQuery}`,
    );
    twSyncStatus.value = data;
    stopTwSyncPoll();
    twPollTimer = setInterval(() => {
      void pollTwSyncStatus(true);
    }, 1000);
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "繁體中文名稱同步失敗");
    syncingTwNames.value = false;
  }
}
const lastResult = ref<{
  platform_name: string;
  added: number;
  skipped: number;
  total_catalog: number;
} | null>(null);

const filteredCatalog = computed(() => {
  const q = catalogFilter.value.trim().toLowerCase();
  if (!q) return catalog.value;
  return catalog.value.filter(
    (c) =>
      c.name.toLowerCase().includes(q) ||
      c.group_name.toLowerCase().includes(q),
  );
});

function autoMatchCatalogForPlatform(platform: Platform | undefined) {
  if (!platform || catalog.value.length === 0) return;
  const hints = [platform.fs_slug, platform.slug, platform.name]
    .filter(Boolean)
    .map((s) => s.toLowerCase());
  for (const [keys, targetName] of PLATFORM_MAP) {
    if (hints.some((h) => keys.some((k) => h === k || h.includes(k)))) {
      const found = catalog.value.find(
        (c) => c.name.toLowerCase() === targetName.toLowerCase(),
      );
      if (found) {
        selectedCatalogPath.value = found.path;
        return;
      }
    }
  }
}

watch(selectedPlatformId, (pid) => {
  const p = rommPlatforms.value.find((item) => item.id === pid);
  autoMatchCatalogForPlatform(p);
});

async function loadCloudConfig() {
  const { data } = await api.get<{
    enabled: boolean;
    archive_url: string;
    adapter_type: string;
    browse_prefix: string;
    rom_info_path: string;
    groups: string[];
    subdir_regex: string;
    rom_link_regex: string;
  }>("/minerva/config");
  cloudEnabled.value = Boolean(data.enabled);
  cloudConfig.value = {
    archive_url: data.archive_url ?? "",
    adapter_type: data.adapter_type ?? "html_directory",
    browse_prefix: data.browse_prefix ?? "/browse/",
    rom_info_path: data.rom_info_path ?? "/rom?id={id}&format=json",
    groups_text: (data.groups ?? []).join(", "),
    subdir_regex: data.subdir_regex ?? "",
    rom_link_regex: data.rom_link_regex ?? "",
  };
}

async function saveCloudConfig(clearUrl = false) {
  savingCloudConfig.value = true;
  try {
    const { data } = await api.post<{ enabled: boolean; archive_url: string }>(
      "/minerva/config",
      {
        archive_url: clearUrl ? "" : cloudConfig.value.archive_url,
        adapter_type: cloudConfig.value.adapter_type,
        browse_prefix: cloudConfig.value.browse_prefix,
        rom_info_path: cloudConfig.value.rom_info_path,
        groups: cloudConfig.value.groups_text,
        subdir_regex: cloudConfig.value.subdir_regex,
        rom_link_regex: cloudConfig.value.rom_link_regex,
      },
    );
    cloudEnabled.value = Boolean(data.enabled);
    if (clearUrl) {
      cloudConfig.value.archive_url = "";
      catalog.value = [];
      selectedCatalogPath.value = "";
      snackbar.success("已停用並清除雲端清單網址");
    } else {
      snackbar.success("已儲存雲端清單設定，正在載入目錄...");
      await bootstrap();
    }
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "儲存雲端清單設定失敗");
  } finally {
    savingCloudConfig.value = false;
  }
}

async function bootstrap() {
  loading.value = true;
  try {
    await loadCloudConfig();
    const platResp = await platformApi.getPlatforms();
    rommPlatforms.value = platResp.data
      .slice()
      .sort((a, b) => (a.display_name || a.name).localeCompare(b.display_name || b.name));

    if (cloudEnabled.value) {
      const catResp = await api.get<{ platforms: MinervaCatalogItem[] }>("/minerva/catalog");
      catalog.value = catResp.data.platforms;
    } else {
      catalog.value = [];
    }

    if (rommPlatforms.value.length > 0) {
      selectedPlatformId.value = rommPlatforms.value[0]?.id ?? null;
      autoMatchCatalogForPlatform(rommPlatforms.value[0]);
    }
  } catch {
    snackbar.error("載入平台或雲端目錄失敗");
  } finally {
    loading.value = false;
  }
}

async function handleSyncToLibrary() {
  if (!selectedPlatformId.value || !selectedCatalogPath.value) return;
  const catItem = catalog.value.find((c) => c.path === selectedCatalogPath.value);
  syncing.value = true;
  lastResult.value = null;
  try {
    const { data } = await api.post<{
      platform_id: number;
      platform_name: string;
      added: number;
      skipped: number;
      total_catalog: number;
    }>("/minerva/library/sync", {
      platform_id: selectedPlatformId.value,
      path: selectedCatalogPath.value,
      name: catItem?.name ?? "",
      region: selectedRegion.value,
    });
    lastResult.value = data;
    snackbar.success(
      `已將 ${data.added} 款雲端遊戲匯入「${data.platform_name}」遊戲庫（略過 ${data.skipped} 款已有遊戲）`,
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "匯入遊戲清單失敗");
  } finally {
    syncing.value = false;
  }
}

async function handleClearMissing() {
  if (!selectedPlatformId.value) return;
  clearing.value = true;
  try {
    const { data } = await api.delete<{ deleted: number }>(
      `/minerva/library/${selectedPlatformId.value}/missing`,
    );
    snackbar.success(`已清除 ${data.deleted} 筆尚未下載的雲端清單（本地 ROM 均保留）`);
  } catch {
    snackbar.error("清除雲端清單失敗");
  } finally {
    clearing.value = false;
  }
}

onMounted(() => {
  void bootstrap();
  void pollTwSyncStatus(false).then(() => {
    if (twSyncStatus.value?.running && !twPollTimer) {
      twPollTimer = setInterval(() => {
        void pollTwSyncStatus(true);
      }, 1000);
    }
  });
});

onUnmounted(() => {
  stopTwSyncPoll();
});
</script>

<template>
  <section class="r-minerva-sync">
    <header class="r-minerva-sync__head">
      <h2>雲端遊戲清單獨立模組（romm-CloudBtDw）</h2>
      <p>
        本模組預設停用且不內建任何第三方網址；請自行提供雲端清單來源網址以啟用目錄抓取與 BT 單檔下載。
        匯入後會與本地 NAS ROM 混合顯示，點進遊戲詳情頁即可一鍵下載。
      </p>
    </header>

    <div class="r-minerva-sync__form">
      <div class="r-minerva-sync__field">
        <label>雲端清單來源網址（必須填寫才會啟用此功能）</label>
        <div class="r-minerva-sync__row">
          <input
            v-model="cloudConfig.archive_url"
            type="url"
            class="r-minerva-sync__input"
            placeholder="https://your-cloud-catalog.example"
          />
          <RButton
            variant="primary"
            size="sm"
            :disabled="savingCloudConfig"
            @click="saveCloudConfig(false)"
          >
            {{ savingCloudConfig ? "儲存中..." : "儲存並啟用" }}
          </RButton>
          <RButton
            v-if="cloudEnabled"
            variant="text"
            size="sm"
            :disabled="savingCloudConfig"
            @click="saveCloudConfig(true)"
          >
            停用
          </RButton>
        </div>
      </div>

      <div>
        <RButton
          variant="text"
          size="sm"
          @click="showAdvancedRules = !showAdvancedRules"
        >
          <RIcon :name="showAdvancedRules ? 'mdi-chevron-up' : 'mdi-chevron-down'" />
          {{ showAdvancedRules ? "收合清單讀取規則設定" : "展開清單讀取規則設定（群組 / 路徑 / 解析正則）" }}
        </RButton>
      </div>

      <template v-if="showAdvancedRules">
        <div class="r-minerva-sync__field">
          <label>瀏覽前綴路徑（browse_prefix）</label>
          <input v-model="cloudConfig.browse_prefix" type="text" class="r-minerva-sync__input" />
        </div>
        <div class="r-minerva-sync__field">
          <label>ROM 資訊 API 路徑模板（rom_info_path）</label>
          <input v-model="cloudConfig.rom_info_path" type="text" class="r-minerva-sync__input" />
        </div>
        <div class="r-minerva-sync__field">
          <label>要抓取的頂層群組（逗號分隔）</label>
          <input v-model="cloudConfig.groups_text" type="text" class="r-minerva-sync__input" />
        </div>
        <div class="r-minerva-sync__field">
          <label>子目錄解析正則（subdir_regex）</label>
          <input v-model="cloudConfig.subdir_regex" type="text" class="r-minerva-sync__input" />
        </div>
        <div class="r-minerva-sync__field">
          <label>ROM 連結解析正則（rom_link_regex）</label>
          <input v-model="cloudConfig.rom_link_regex" type="text" class="r-minerva-sync__input" />
        </div>
      </template>
    </div>

    <div class="r-minerva-sync__toggle-bar">
      <label class="r-minerva-sync__switch">
        <input
          type="checkbox"
          :checked="platformsStore.showEmptyPlatforms"
          @change="
            platformsStore.setShowEmptyPlatforms(
              ($event.target as HTMLInputElement).checked,
            )
          "
        />
        <span>在側邊欄顯示空白平台（含尚未匯入遊戲的新建資料夾，方便點選雲端清單）</span>
      </label>
      <RButton
        variant="tonal"
        size="sm"
        :disabled="initializingPlatforms"
        @click="handleInitEmptyPlatforms"
      >
        <RIcon name="mdi-folder-plus-outline" />
        {{ initializingPlatforms ? "建立中..." : "一鍵建立所有空白資料夾平台" }}
      </RButton>
      <select
        v-model="twSyncPlatformId"
        class="r-minerva-sync__select"
        style="width: auto; max-width: 220px"
        :disabled="syncingTwNames"
      >
        <option value="all">全部平台（逐一檢查 CSV）</option>
        <option v-for="p in rommPlatforms" :key="p.id" :value="p.id">
          單一平台：{{ p.display_name || p.name }}
        </option>
      </select>
      <RButton
        variant="tonal"
        size="sm"
        :disabled="syncingTwNames"
        @click="handleSyncTwNames(false)"
      >
        <RIcon name="mdi-translate" />
        {{ syncingTwNames ? "強制檢查各平台 CSV 中..." : "一鍵強制檢查並更新中文" }}
      </RButton>
    </div>

    <div
      v-if="twSyncStatus && (twSyncStatus.phase !== 'idle' || twSourceDateText)"
      class="r-minerva-sync__progress"
    >
      <div class="r-minerva-sync__progress-head">
        <span>{{ twSyncText || `已記錄對照庫（${twSyncStatus.dictionary_entries.toLocaleString()} 筆）` }}</span>
        <span v-if="twSyncStatus.phase !== 'idle'">{{ twSyncPct }}%</span>
      </div>
      <div v-if="twSourceDateText" class="r-minerva-sync__progress-meta">
        來源最後異動日期：{{ twSourceDateText }}
      </div>
      <div
        v-if="twSyncStatus.updated_sources?.length"
        class="r-minerva-sync__progress-meta"
      >
        本次異動來源檔案：{{ twSyncStatus.updated_sources.join("、") }}
      </div>
      <div
        v-if="twSyncStatus.diff_entries?.length"
        class="r-minerva-sync__diff-box"
      >
        <div class="r-minerva-sync__progress-meta">
          詞庫異動明細（修改 {{ twSyncStatus.diff_updated || 0 }} 筆、新增 {{ twSyncStatus.diff_added || 0 }} 筆，顯示前 {{ twSyncStatus.diff_entries.length }} 筆）：
        </div>
        <ul class="r-minerva-sync__diff-list">
          <li v-for="(d, i) in twSyncStatus.diff_entries" :key="i">
            <code>{{ d.source }}</code> · {{ d.key }}：
            <template v-if="d.type === 'updated'">
              <span class="r-minerva-sync__diff-old">{{ d.old }}</span> →
              <span class="r-minerva-sync__diff-new">{{ d.new }}</span>
            </template>
            <template v-else>
              <span class="r-minerva-sync__diff-new">新增「{{ d.new }}」</span>
            </template>
          </li>
        </ul>
      </div>
      <div
        v-if="twSyncStatus.updated_roms?.length"
        class="r-minerva-sync__diff-box"
      >
        <div class="r-minerva-sync__progress-meta">
          遊戲庫實際更新（前 {{ twSyncStatus.updated_roms.length }} 款）：
        </div>
        <ul class="r-minerva-sync__diff-list">
          <li v-for="(r, i) in twSyncStatus.updated_roms" :key="i">
            {{ r.name }} → <span class="r-minerva-sync__diff-new">{{ r.zh }}</span>
          </li>
        </ul>
      </div>
      <div v-if="twSyncStatus.phase !== 'idle'" class="r-minerva-sync__progress-track">
        <div
          class="r-minerva-sync__progress-bar"
          :class="{
            'r-minerva-sync__progress-bar--error': twSyncStatus.phase === 'error',
            'r-minerva-sync__progress-bar--done': twSyncStatus.phase === 'done',
          }"
          :style="{ width: `${twSyncPct}%` }"
        />
      </div>
    </div>

    <div class="r-minerva-sync__form">
      <div class="r-minerva-sync__field">
        <label>1. 選擇要更新的 RomM 平台</label>
        <select v-model="selectedPlatformId" class="r-minerva-sync__select" :disabled="loading">
          <option v-for="p in rommPlatforms" :key="p.id" :value="p.id">
            {{ p.display_name || p.name }} ({{ p.fs_slug }})
          </option>
        </select>
      </div>

      <div class="r-minerva-sync__field">
        <label>2. 對應 Minerva 線上遊戲庫</label>
        <div class="r-minerva-sync__row">
          <input
            v-model="catalogFilter"
            type="text"
            class="r-minerva-sync__input r-minerva-sync__input--sm"
            placeholder="篩選名稱..."
          />
          <select v-model="selectedCatalogPath" class="r-minerva-sync__select" :disabled="loading">
            <option v-for="c in filteredCatalog" :key="c.path" :value="c.path">
              [{{ c.group_name }}] {{ c.name }} ({{ c.size_text }})
            </option>
          </select>
        </div>
      </div>

      <div class="r-minerva-sync__field">
        <label>3. 匯入地區篩選</label>
        <select v-model="selectedRegion" class="r-minerva-sync__select">
          <option v-for="r in REGIONS" :key="r.key" :value="r.key">
            {{ r.label }}
          </option>
        </select>
      </div>

      <div class="r-minerva-sync__actions">
        <RButton
          variant="primary"
          :disabled="syncing || loading || !selectedPlatformId || !selectedCatalogPath"
          @click="handleSyncToLibrary"
        >
          <RIcon name="mdi-cloud-sync-outline" />
          {{ syncing ? "正在匯入清單與封面..." : "匯入 / 更新遊戲清單到遊戲庫" }}
        </RButton>
        <RButton
          variant="text"
          :disabled="clearing || syncing || !selectedPlatformId"
          @click="handleClearMissing"
        >
          <RIcon name="mdi-delete-sweep-outline" />
          {{ clearing ? "清除中..." : "清除此平台未下載的雲端清單" }}
        </RButton>
      </div>

      <div v-if="lastResult" class="r-minerva-sync__result">
        <strong>{{ lastResult.platform_name }}</strong>：共新增
        <strong>{{ lastResult.added }}</strong> 款雲端遊戲、略過
        <strong>{{ lastResult.skipped }}</strong> 款已存在遊戲（原始清單共
        {{ lastResult.total_catalog.toLocaleString() }} 筆）。
      </div>
    </div>
  </section>
</template>

<style scoped>
.r-minerva-sync {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  max-width: 780px;
}

.r-minerva-sync__head h2 {
  margin: 0;
  font-size: 1.15rem;
}

.r-minerva-sync__head p {
  margin: 0.35rem 0 0;
  opacity: 0.78;
  font-size: 0.88rem;
  line-height: 1.5;
}

.r-minerva-sync__toggle-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--r-color-surface-variant) 45%, transparent);
  border: 1px solid color-mix(in srgb, var(--r-color-on-surface) 10%, transparent);
}

.r-minerva-sync__switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  cursor: pointer;
}

.r-minerva-sync__form {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
  padding: 1rem 1.25rem;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.03);
}

.r-minerva-sync__field {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}

.r-minerva-sync__field label {
  font-size: 0.85rem;
  font-weight: 600;
  opacity: 0.85;
}

.r-minerva-sync__row {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.r-minerva-sync__select,
.r-minerva-sync__input {
  flex: 1;
  min-width: 220px;
  padding: 0.55rem 0.75rem;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(0, 0, 0, 0.25);
  color: inherit;
  font-size: 0.9rem;
}

.r-minerva-sync__input--sm {
  flex: 0 0 160px;
  min-width: 120px;
}

.r-minerva-sync__actions {
  display: flex;
  gap: 0.75rem;
  flex-wrap: wrap;
  margin-top: 0.25rem;
}

.r-minerva-sync__result {
  padding: 0.65rem 0.85rem;
  border-radius: 8px;
  background: rgba(56, 211, 153, 0.12);
  border: 1px solid rgba(56, 211, 153, 0.3);
  font-size: 0.88rem;
}

.r-minerva-sync__progress {
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  padding: 0.65rem 0.85rem;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.04);
  border: 1px solid rgba(255, 255, 255, 0.1);
}

.r-minerva-sync__progress-head {
  display: flex;
  justify-content: space-between;
  gap: 0.75rem;
  font-size: 0.85rem;
}

.r-minerva-sync__progress-meta {
  font-size: 0.78rem;
  opacity: 0.72;
}

.r-minerva-sync__progress-track {
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.12);
  overflow: hidden;
}

.r-minerva-sync__progress-bar {
  height: 100%;
  border-radius: 999px;
  background: #38bdf8;
  transition: width 0.25s ease;
}

.r-minerva-sync__progress-bar--done {
  background: #38d399;
}

.r-minerva-sync__progress-bar--error {
  background: #f87171;
}

.r-minerva-sync__diff-box {
  margin-top: 4px;
}

.r-minerva-sync__diff-list {
  margin: 4px 0 0;
  padding-left: 18px;
  max-height: 160px;
  overflow-y: auto;
  font-size: 0.78rem;
  line-height: 1.45;
}

.r-minerva-sync__diff-old {
  text-decoration: line-through;
  opacity: 0.7;
}

.r-minerva-sync__diff-new {
  color: #34d399;
  font-weight: 600;
}
</style>
