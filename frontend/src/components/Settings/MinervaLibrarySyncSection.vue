<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { setMinervaCloudEnabled } from "@/composables/useMinervaCloud";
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
const bindings = ref<Record<number, string[]>>({});
const bindingBusy = ref(false);

const currentBoundPaths = computed(
  () => (selectedPlatformId.value ? bindings.value[selectedPlatformId.value] ?? [] : []),
);
const selectedCatalogPath = ref("");
const selectedRegion = ref("USA");

const loading = ref(false);
const syncing = ref(false);
const clearing = ref(false);
const initializingPlatforms = ref(false);
const savingCloudConfig = ref(false);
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
  setMinervaCloudEnabled(cloudEnabled.value);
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
    const { data } = await api.post<{
      enabled: boolean;
      archive_url: string;
      cleared_missing?: number;
    }>(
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
    setMinervaCloudEnabled(cloudEnabled.value);
    if (clearUrl) {
      cloudConfig.value.archive_url = "";
      catalog.value = [];
      selectedCatalogPath.value = "";
      snackbar.success("已停用並隱藏雲端清單（已下載的本地 ROM 不受影響）");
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

async function refreshBindings() {
  try {
    const { data } = await api.get<{ bindings: Record<number, string[]> }>(
      "/minerva/library/bindings",
    );
    bindings.value = data.bindings ?? {};
  } catch {
    bindings.value = {};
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
      await refreshBindings();
    } else {
      catalog.value = [];
      bindings.value = {};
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

async function togglePlatformChip(p: PlatformItem) {
  selectedPlatformId.value = p.id;
  autoMatchCatalogForPlatform(p);
  const bound = (bindings.value[p.id] ?? []).length > 0;
  if (bound) {
    await handleUnbindPlatform();
  } else if (selectedCatalogPath.value) {
    await handleBindPlatform();
  }
}

async function handleBindPlatform() {
  if (!selectedPlatformId.value || !selectedCatalogPath.value) return;
  bindingBusy.value = true;
  try {
    await api.post("/minerva/library/bind", {
      platform_id: selectedPlatformId.value,
      path: selectedCatalogPath.value,
    });
    await refreshBindings();
    snackbar.success("已啟用此平台的雲端清單（執行 RomM「掃描」時將自動匯入 ROM 與封面）");
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "啟用雲端清單失敗");
  } finally {
    bindingBusy.value = false;
  }
}

async function handleUnbindPlatform() {
  if (!selectedPlatformId.value) return;
  bindingBusy.value = true;
  try {
    await api.delete(`/minerva/library/bind/${selectedPlatformId.value}`);
    await refreshBindings();
    snackbar.success("已取消啟用此平台的雲端清單");
  } catch {
    snackbar.error("取消啟用失敗");
  } finally {
    bindingBusy.value = false;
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
});
</script>

<template>
  <section class="r-minerva-sync">
    <header class="r-minerva-sync__head">
      <h2>雲端遊戲清單獨立模組（romm-Cloud）</h2>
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
    </div>

    <div class="r-minerva-sync__form">
      <div class="r-minerva-sync__field">
        <label>1. 點擊平台切換雲端清單（反白＝啟用，再點一次取消反白＝停用）</label>
        <div class="r-minerva-sync__chips">
          <button
            v-for="p in rommPlatforms"
            :key="p.id"
            type="button"
            class="r-minerva-sync__chip"
            :class="{
              'r-minerva-sync__chip--active': (bindings[p.id] ?? []).length > 0,
              'r-minerva-sync__chip--current': selectedPlatformId === p.id,
            }"
            :disabled="bindingBusy || loading"
            @click="togglePlatformChip(p)"
          >
            {{ p.display_name || p.name }}
          </button>
        </div>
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
          :disabled="bindingBusy || syncing || loading || !selectedPlatformId || !selectedCatalogPath"
          @click="handleBindPlatform"
        >
          <RIcon name="mdi-check-circle-outline" />
          {{ bindingBusy ? "儲存中..." : "更新此平台對應清單" }}
        </RButton>
        <RButton
          variant="text"
          :disabled="syncing || loading || !selectedPlatformId || !selectedCatalogPath"
          @click="handleSyncToLibrary"
        >
          <RIcon name="mdi-cloud-sync-outline" />
          {{ syncing ? "正在匯入清單與封面..." : "立即匯入此平台" }}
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

      <div v-if="currentBoundPaths.length > 0" class="r-minerva-sync__result">
        目前此平台已啟用雲端清單：<code>{{ currentBoundPaths.join(", ") }}</code>（執行 RomM「掃描」時會自動一併掃入 ROM、BIOS 與封面）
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

.r-minerva-sync__chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
  margin-bottom: 0.5rem;
}

.r-minerva-sync__chip {
  padding: 0.35rem 0.75rem;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.04);
  color: rgba(255, 255, 255, 0.65);
  font-size: 0.82rem;
  cursor: pointer;
  transition: all 0.15s ease;
}

.r-minerva-sync__chip--active {
  background: var(--r-color-primary, #5c6bc0);
  border-color: var(--r-color-primary, #5c6bc0);
  color: #fff;
  font-weight: 600;
}

.r-minerva-sync__chip--current {
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.35);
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
