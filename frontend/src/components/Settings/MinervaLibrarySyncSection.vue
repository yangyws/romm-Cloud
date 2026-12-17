<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { setMinervaCloudEnabled } from "@/composables/useMinervaCloud";
import { RButton, RIcon } from "@/lib";
import api from "@/services/api";
import storePlatforms from "@/stores/platforms";

const snackbar = useSnackbar();
const platformsStore = storePlatforms();

type PlatformSyncStatus = "pending" | "running" | "ok" | "no_match" | "error";

interface CloudSyncPlatformSummary {
  platform_id: number;
  display_name: string;
  added: number;
  bios_added: number;
  total_catalog: number;
  status: PlatformSyncStatus;
  error?: string | null;
}

const initializingPlatforms = ref(false);
const syncingAllCloud = ref(false);
const savingCloudConfig = ref(false);
const cloudEnabled = ref(false);
const archiveUrl = ref("");
const syncResults = ref<CloudSyncPlatformSummary[]>([]);
const currentSyncPlatform = ref("");

const completedSyncCount = computed(
  () =>
    syncResults.value.filter(
      (r) => r.status === "ok" || r.status === "no_match" || r.status === "error",
    ).length,
);

const syncProgressPercent = computed(() => {
  if (syncResults.value.length === 0) return 0;
  return Math.round((completedSyncCount.value / syncResults.value.length) * 100);
});

const totalSyncCatalog = computed(() =>
  syncResults.value.reduce((acc, r) => acc + (r.total_catalog || 0), 0),
);

const totalSyncAdded = computed(() =>
  syncResults.value.reduce((acc, r) => acc + (r.added || 0), 0),
);

const noMatchSyncCount = computed(
  () => syncResults.value.filter((r) => r.status === "no_match").length,
);

const errorSyncCount = computed(
  () => syncResults.value.filter((r) => r.status === "error").length,
);

async function handleInitEmptyPlatforms() {
  initializingPlatforms.value = true;
  try {
    const { data } = await api.post<{ created: string[]; total_folders: number }>(
      "/minerva/platforms/init-empty",
    );
    platformsStore.setShowEmptyPlatforms(true);
    await platformsStore.fetchPlatforms({ force: true });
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

async function loadCloudConfig() {
  const { data } = await api.get<{
    enabled: boolean;
    archive_url: string;
  }>("/minerva/config");
  cloudEnabled.value = Boolean(data.enabled);
  setMinervaCloudEnabled(cloudEnabled.value);
  archiveUrl.value = data.archive_url ?? "";
}

async function saveCloudConfig() {
  savingCloudConfig.value = true;
  try {
    const trimmed = archiveUrl.value.trim();
    const { data } = await api.post<{
      enabled: boolean;
      archive_url: string;
    }>("/minerva/config", { archive_url: trimmed });
    cloudEnabled.value = Boolean(data.enabled);
    setMinervaCloudEnabled(cloudEnabled.value);
    archiveUrl.value = data.archive_url ?? "";
    snackbar.success(
      cloudEnabled.value
        ? "已儲存並套用雲端清單網址（掃描任一平台皆會自動匯入對應 ROM 與 BIOS）"
        : "已清除網址並停用雲端清單",
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "儲存雲端清單設定失敗");
  } finally {
    savingCloudConfig.value = false;
  }
}

async function handleSyncAllCloud() {
  syncingAllCloud.value = true;
  currentSyncPlatform.value = "載入平台清單中...";
  try {
    const fetched = await platformsStore.fetchPlatforms({ force: true });
    const source = fetched?.length ? fetched : platformsStore.allPlatforms;
    const platforms = [...source].sort((a, b) =>
      (a.display_name || a.name || a.slug).localeCompare(
        b.display_name || b.name || b.slug,
      ),
    );
    syncResults.value = platforms.map((p) => ({
      platform_id: p.id,
      display_name: p.display_name || p.name || p.slug,
      added: 0,
      bios_added: 0,
      total_catalog: 0,
      status: "pending",
      error: null,
    }));

    for (const row of syncResults.value) {
      row.status = "running";
      currentSyncPlatform.value = row.display_name;
      try {
        const { data } = await api.post<CloudSyncPlatformSummary>(
          `/minerva/library/sync-platform/${row.platform_id}`,
          undefined,
          { timeout: 0 },
        );
        row.added = data.added ?? 0;
        row.bios_added = data.bios_added ?? 0;
        row.total_catalog = data.total_catalog ?? 0;
        row.status = data.status || "ok";
        row.error = data.error ?? null;
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } }; message?: string };
        row.status = "error";
        row.error = e?.response?.data?.detail || e?.message || "請求失敗";
      }
    }

    currentSyncPlatform.value = "";
    await platformsStore.fetchPlatforms({ force: true });
    snackbar.success(
      `已同步 ${syncResults.value.length} 個平台（共 ${totalSyncCatalog.value.toLocaleString()} 筆，新增 ${totalSyncAdded.value.toLocaleString()} 筆，無對應 ${noMatchSyncCount.value} 個）`,
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } }; message?: string };
    snackbar.error(
      e?.response?.data?.detail || e?.message || "同步全平台雲端清單失敗",
    );
  } finally {
    syncingAllCloud.value = false;
    currentSyncPlatform.value = "";
  }
}

onMounted(() => {
  void loadCloudConfig().catch(() => {
    snackbar.error("載入雲端清單設定失敗");
  });
});
</script>

<template>
  <section class="r-minerva-sync">
    <header class="r-minerva-sync__head">
      <h2>雲端遊戲清單獨立模組（romm-Cloud）</h2>
      <p>
        只需填入雲端清單來源網址並儲存，系統就會在執行 RomM「掃描」時自動為所有平台篩選並分類匯入 ROM 與 BIOS。
      </p>
    </header>

    <div class="r-minerva-sync__form">
      <div class="r-minerva-sync__field">
        <label>雲端清單來源網址（填入並儲存即套用全平台）</label>
        <div class="r-minerva-sync__row">
          <input
            v-model="archiveUrl"
            type="url"
            class="r-minerva-sync__input"
            placeholder="https://your-cloud-catalog.example"
          />
          <RButton
            variant="primary"
            size="sm"
            :disabled="savingCloudConfig"
            @click="saveCloudConfig"
          >
            {{ savingCloudConfig ? "儲存中..." : "儲存" }}
          </RButton>
        </div>
      </div>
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
        <span>在側邊欄顯示空白平台（含尚未匯入遊戲的新建資料夾，方便掃描）</span>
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
      <RButton
        v-if="cloudEnabled"
        variant="flat"
        color="primary"
        size="sm"
        :loading="syncingAllCloud"
        :disabled="syncingAllCloud"
        @click="handleSyncAllCloud"
      >
        <RIcon name="mdi-cloud-sync-outline" />
        {{ syncingAllCloud ? "同步雲端清單中..." : "一鍵抓回全平台雲端數量" }}
      </RButton>
    </div>

    <div v-if="syncResults.length > 0" class="r-minerva-sync__form">
      <div class="r-minerva-sync__progress">
        <div class="r-minerva-sync__progress-head">
          <span>
            {{
              syncingAllCloud
                ? `正在同步：${currentSyncPlatform || "..."}`
                : "全平台雲端清單同步完成"
            }}
          </span>
          <span>
            {{ completedSyncCount }} / {{ syncResults.length }}（{{ syncProgressPercent }}%）
          </span>
        </div>
        <div class="r-minerva-sync__progress-track">
          <div
            class="r-minerva-sync__progress-bar"
            :class="{
              'r-minerva-sync__progress-bar--done': !syncingAllCloud && errorSyncCount === 0,
              'r-minerva-sync__progress-bar--error': !syncingAllCloud && errorSyncCount > 0,
            }"
            :style="{ width: `${syncProgressPercent}%` }"
          />
        </div>
        <div class="r-minerva-sync__progress-meta">
          總雲端筆數：{{ totalSyncCatalog.toLocaleString() }}｜本次新增：{{
            totalSyncAdded.toLocaleString()
          }}｜無對應清單：{{ noMatchSyncCount }}｜失敗：{{ errorSyncCount }}
        </div>
      </div>

      <div class="r-minerva-sync__field">
        <label>各平台執行狀況</label>
        <div class="r-minerva-sync__status-list">
          <div
            v-for="r in syncResults"
            :key="r.platform_id"
            class="r-minerva-sync__status-row"
            :class="`r-minerva-sync__status-row--${r.status}`"
          >
            <span class="r-minerva-sync__status-name">{{ r.display_name }}</span>
            <span class="r-minerva-sync__status-detail">
              <template v-if="r.status === 'pending'">等待中</template>
              <template v-else-if="r.status === 'running'">同步中...</template>
              <template v-else-if="r.status === 'ok'">
                完成：共 {{ r.total_catalog.toLocaleString() }} 筆（+{{
                  r.added.toLocaleString()
                }}
                ROM<template v-if="r.bios_added > 0">
                  、+{{ r.bios_added.toLocaleString() }} BIOS</template
                >）
              </template>
              <template v-else-if="r.status === 'no_match'">無對應雲端清單</template>
              <template v-else>失敗：{{ r.error || "未知錯誤" }}</template>
            </span>
          </div>
        </div>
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

.r-minerva-sync__status-list {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  max-height: 360px;
  overflow-y: auto;
  padding-right: 0.25rem;
}

.r-minerva-sync__status-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.75rem;
  padding: 0.45rem 0.7rem;
  border-radius: 8px;
  font-size: 0.84rem;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(255, 255, 255, 0.02);
}

.r-minerva-sync__status-row--running {
  border-color: rgba(56, 189, 248, 0.55);
  background: rgba(56, 189, 248, 0.12);
}

.r-minerva-sync__status-row--ok {
  border-color: rgba(56, 211, 153, 0.35);
  background: rgba(56, 211, 153, 0.08);
}

.r-minerva-sync__status-row--error {
  border-color: rgba(248, 113, 113, 0.45);
  background: rgba(248, 113, 113, 0.1);
}

.r-minerva-sync__status-row--no_match,
.r-minerva-sync__status-row--pending {
  opacity: 0.65;
}

.r-minerva-sync__status-name {
  font-weight: 600;
}

.r-minerva-sync__status-detail {
  font-size: 0.8rem;
  text-align: right;
}
</style>
