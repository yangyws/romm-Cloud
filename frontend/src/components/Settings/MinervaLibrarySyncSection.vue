<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { setMinervaCloudEnabled } from "@/composables/useMinervaCloud";
import { RButton, RIcon } from "@/lib";
import api from "@/services/api";
import storePlatforms from "@/stores/platforms";

const snackbar = useSnackbar();
const platformsStore = storePlatforms();

interface CloudSyncPlatformSummary {
  platform_id: number;
  display_name: string;
  added: number;
  bios_added: number;
  total_catalog: number;
}

const initializingPlatforms = ref(false);
const syncingAllCloud = ref(false);
const savingCloudConfig = ref(false);
const cloudEnabled = ref(false);
const archiveUrl = ref("");
const syncResults = ref<CloudSyncPlatformSummary[]>([]);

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
  try {
    const { data } = await api.post<{
      platforms: CloudSyncPlatformSummary[];
      total_added: number;
      total_catalog: number;
    }>("/minerva/library/sync-all");
    syncResults.value = data.platforms ?? [];
    await platformsStore.fetchPlatforms({ force: true });
    snackbar.success(
      `已同步 ${syncResults.value.length} 個平台雲端清單（共 ${data.total_catalog.toLocaleString()} 筆，本次新增 ${data.total_added.toLocaleString()} 筆）`,
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "同步全平台雲端清單失敗");
  } finally {
    syncingAllCloud.value = false;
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
        variant="primary"
        size="sm"
        :disabled="syncingAllCloud"
        @click="handleSyncAllCloud"
      >
        <RIcon name="mdi-cloud-sync-outline" />
        {{ syncingAllCloud ? "同步雲端清單中..." : "一鍵抓回全平台雲端數量" }}
      </RButton>
    </div>

    <div v-if="syncResults.length > 0" class="r-minerva-sync__form">
      <div class="r-minerva-sync__field">
        <label>各平台雲端清單統計</label>
        <div class="r-minerva-sync__chips">
          <span
            v-for="r in syncResults"
            :key="r.platform_id"
            class="r-minerva-sync__chip r-minerva-sync__chip--active"
          >
            {{ r.display_name }}：{{ r.total_catalog.toLocaleString() }}（+{{ r.added.toLocaleString() }}）
          </span>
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
</style>
