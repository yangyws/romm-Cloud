<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { setMinervaCloudEnabled } from "@/composables/useMinervaCloud";
import { RButton, RIcon } from "@/lib";
import api from "@/services/api";
import storePlatforms from "@/stores/platforms";

const snackbar = useSnackbar();
const platformsStore = storePlatforms();

type PlatformSyncStatus =
  | "idle"
  | "pending"
  | "running"
  | "paused"
  | "ok"
  | "no_match"
  | "error";

interface CloudSyncPlatformSummary {
  platform_id: number;
  display_name: string;
  cloud_rom_count: number;
  selected: boolean;
  added: number;
  removed?: number;
  bios_added: number;
  total_catalog: number;
  total_bios?: number;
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
const hasRunSync = ref(false);
const stopSyncRequested = ref(false);
const cancelSyncRequested = ref(false);

const runningPlatformsText = computed(() =>
  syncResults.value
    .filter((r) => r.status === "running")
    .map((r) => r.display_name)
    .join("、"),
);

const selectedRows = computed(() =>
  syncResults.value.filter((r) => r.selected),
);

const selectedSyncCount = computed(() => selectedRows.value.length);

const targetSyncRows = computed(() =>
  syncResults.value.filter(
    (r) =>
      r.status === "pending" ||
      r.status === "running" ||
      r.status === "ok" ||
      r.status === "no_match" ||
      r.status === "error",
  ),
);

const completedSyncCount = computed(
  () =>
    syncResults.value.filter(
      (r) => r.status === "ok" || r.status === "no_match" || r.status === "error",
    ).length,
);

const activeBatchTotal = computed(() => {
  const active = syncResults.value.filter(
    (r) => r.selected || r.status !== "idle",
  ).length;
  return active || syncResults.value.length;
});

const syncProgressPercent = computed(() => {
  if (activeBatchTotal.value === 0) return 0;
  return Math.min(
    100,
    Math.round((completedSyncCount.value / activeBatchTotal.value) * 100),
  );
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

const pausedSyncCount = computed(
  () => syncResults.value.filter((r) => r.status === "paused").length,
);

function mergePlatformsIntoRows(
  platforms: { id: number; display_name?: string; name: string; slug: string; rom_count: number }[],
) {
  const prevById = new Map(syncResults.value.map((r) => [r.platform_id, r]));
  const sorted = [...platforms].sort((a, b) =>
    (a.display_name || a.name || a.slug).localeCompare(
      b.display_name || b.name || b.slug,
    ),
  );
  syncResults.value = sorted.map((p) => {
    const prev = prevById.get(p.id);
    return {
      platform_id: p.id,
      display_name: p.display_name || p.name || p.slug,
      cloud_rom_count: prev ? prev.cloud_rom_count : 0,
      selected: prev ? prev.selected : true,
      added: prev ? prev.added : 0,
      bios_added: prev ? prev.bios_added : 0,
      total_catalog: prev ? prev.total_catalog : 0,
      total_bios: prev ? prev.total_bios ?? 0 : 0,
      status: prev ? prev.status : "idle",
      error: prev ? prev.error : null,
    };
  });
}

async function loadSyncJobsHistory() {
  try {
    const { data } = await api.get<{
      jobs: CloudSyncPlatformSummary[];
      cloud_counts?: Record<string, number>;
    }>("/minerva/library/sync-jobs");
    const byId = new Map((data.jobs ?? []).map((j) => [j.platform_id, j]));
    const cloudCounts = data.cloud_counts ?? {};
    for (const r of syncResults.value) {
      const cnt = cloudCounts[String(r.platform_id)];
      if (typeof cnt === "number") {
        r.cloud_rom_count = cnt;
      }
      const saved = byId.get(r.platform_id);
      if (!saved) continue;
      if (
        r.status === "idle" &&
        (saved.status === "ok" ||
          saved.status === "no_match" ||
          saved.status === "error")
      ) {
        r.status = saved.status;
        r.added = saved.added ?? 0;
        r.bios_added = saved.bios_added ?? 0;
        r.total_catalog = saved.total_catalog ?? 0;
        r.total_bios = saved.total_bios ?? 0;
        r.error = saved.error ?? null;
      }
    }
  } catch {
    // non-fatal
  }
}

async function loadPlatformChecklist() {
  const fetched = await platformsStore.fetchPlatforms({ force: true });
  const source = fetched?.length ? fetched : platformsStore.allPlatforms;
  mergePlatformsIntoRows(source);
  await loadSyncJobsHistory();
}

function selectAllPlatforms() {
  for (const r of syncResults.value) {
    r.selected = true;
  }
}

function clearAllPlatforms() {
  for (const r of syncResults.value) {
    r.selected = false;
  }
}

function selectUnfinishedPlatforms() {
  for (const r of syncResults.value) {
    r.selected = r.status !== "ok" && r.status !== "no_match";
  }
}

async function clearCompletedSyncStatus() {
  if (
    typeof window !== "undefined" &&
    !window.confirm("確定要清除所有平台的同步狀態紀錄並恢復為「待同步」嗎？（不會刪除已匯入的 ROM）")
  ) {
    return;
  }
  try {
    await api.delete("/minerva/library/sync-jobs");
  } catch {
    // non-fatal
  }
  for (const r of syncResults.value) {
    r.status = "idle";
    r.added = 0;
    r.bios_added = 0;
    r.total_catalog = 0;
    r.error = null;
  }
  hasRunSync.value = false;
  snackbar.success("已清除同步狀態紀錄，全部恢復為「待同步」");
}

async function handleInitEmptyPlatforms() {
  initializingPlatforms.value = true;
  try {
    const { data } = await api.post<{ created: string[]; total_folders: number }>(
      "/minerva/platforms/init-empty",
    );
    platformsStore.setShowEmptyPlatforms(true);
    await loadPlatformChecklist();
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

function handleStopSync() {
  stopSyncRequested.value = !stopSyncRequested.value;
}

async function handleCancelSync() {
  cancelSyncRequested.value = true;
  stopSyncRequested.value = true;
  try {
    await api.post("/minerva/library/sync-cancel");
  } catch {
    // non-fatal
  }
  for (const r of syncResults.value) {
    if (r.status === "pending" || r.status === "running" || r.status === "paused") {
      r.status = "idle";
      r.error = null;
    }
  }
  syncingAllCloud.value = false;
  stopSyncRequested.value = false;
  cancelSyncRequested.value = false;
  currentSyncPlatform.value = "";
  snackbar.success("已取消同步（已完成的平台紀錄已保留）");
}

function handleResumePausedSync() {
  for (const r of syncResults.value) {
    r.selected = r.status === "paused";
  }
  void handleSyncAllCloud();
}

async function handleSyncAllCloud() {
  if (selectedSyncCount.value === 0) {
    snackbar.error("請至少勾選一個平台");
    return;
  }
  syncingAllCloud.value = true;
  hasRunSync.value = true;
  stopSyncRequested.value = false;
  cancelSyncRequested.value = false;
  currentSyncPlatform.value = "準備同步...";
  try {
    if (syncResults.value.length === 0) {
      await loadPlatformChecklist();
    }
    const queue = syncResults.value.filter((r) => r.selected);
    for (const row of queue) {
      row.status = "pending";
      row.error = null;
    }

    const CONCURRENCY = 4;
    let nextIndex = 0;
    const worker = async () => {
      while (nextIndex < queue.length && !stopSyncRequested.value) {
        const idx = nextIndex++;
        const row = queue[idx];
        if (!row) break;
        row.status = "running";
        const baseCloudCount = row.cloud_rom_count;
        try {
          let { data } = await api.post<CloudSyncPlatformSummary>(
            `/minerva/library/sync-platform/${row.platform_id}`,
          );
          while (data.status === "running") {
            if (stopSyncRequested.value) {
              row.status = "paused";
              break;
            }
            await new Promise((resolve) => setTimeout(resolve, 1000));
            if (stopSyncRequested.value) {
              row.status = "paused";
              break;
            }
            let pollOk = false;
            for (let attempt = 0; attempt < 3; attempt++) {
              try {
                const res = await api.get<CloudSyncPlatformSummary>(
                  `/minerva/library/sync-platform/${row.platform_id}/status`,
                );
                data = res.data;
                row.added = data.added ?? row.added;
                row.removed = data.removed ?? row.removed ?? 0;
                row.bios_added = data.bios_added ?? row.bios_added;
                row.total_catalog = data.total_catalog ?? row.total_catalog;
                row.total_bios = data.total_bios ?? row.total_bios ?? 0;
                pollOk = true;
                break;
              } catch {
                if (attempt < 2) {
                  await new Promise((resolve) => setTimeout(resolve, 2000));
                }
              }
            }
            if (!pollOk) {
              throw new Error("查詢同步狀態失敗");
            }
          }
          if (row.status === "paused" && stopSyncRequested.value) {
            if (cancelSyncRequested.value) {
              row.status = "idle";
            }
            continue;
          }
          row.added = data.added ?? 0;
          row.removed = data.removed ?? 0;
          row.bios_added = data.bios_added ?? 0;
          row.total_catalog = data.total_catalog ?? 0;
          row.total_bios = data.total_bios ?? 0;
          row.cloud_rom_count = Math.max(
            0,
            baseCloudCount + (row.added || 0) - (row.removed || 0),
          );
          row.status = data.status || "ok";
          row.error = data.error ?? null;
        } catch (err: unknown) {
          const e = err as { response?: { data?: { detail?: string } }; message?: string };
          row.status = "error";
          row.error = e?.response?.data?.detail || e?.message || "請求失敗";
        }
      }
    };
    await Promise.all(
      Array.from({ length: Math.min(CONCURRENCY, queue.length) }, () => worker()),
    );

    currentSyncPlatform.value = "";
    if (cancelSyncRequested.value) {
      for (const row of queue) {
        if (
          row.status === "pending" ||
          row.status === "running" ||
          row.status === "paused"
        ) {
          row.status = "idle";
        }
      }
    } else if (stopSyncRequested.value) {
      for (const row of queue) {
        if (row.status === "pending" || row.status === "running") {
          row.status = "paused";
        }
      }
    }
    await loadPlatformChecklist();
    if (cancelSyncRequested.value) {
      // already notified in handleCancelSync
    } else if (stopSyncRequested.value) {
      snackbar.success(
        "已暫停同步（可點擊「只選未完成 / 失敗」接續同步剩餘平台）",
      );
    } else {
      const batchAdded = queue.reduce((acc, r) => acc + (r.added || 0), 0);
      const batchRemoved = queue.reduce((acc, r) => acc + (r.removed || 0), 0);
      const removedPart =
        batchRemoved > 0 ? `，移除 ${batchRemoved.toLocaleString()} 筆` : "";
      snackbar.success(
        `已同步 ${queue.length} 個勾選平台（本次新增 ${batchAdded.toLocaleString()} 筆${removedPart}；全平台累計 ${totalSyncCatalog.value.toLocaleString()} 筆）`,
      );
    }
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } }; message?: string };
    snackbar.error(
      e?.response?.data?.detail || e?.message || "同步雲端清單失敗",
    );
  } finally {
    syncingAllCloud.value = false;
    stopSyncRequested.value = false;
    currentSyncPlatform.value = "";
  }
}

onMounted(() => {
  if (platformsStore.allPlatforms.length > 0) {
    mergePlatformsIntoRows(platformsStore.allPlatforms);
    void loadSyncJobsHistory();
  }
  void loadCloudConfig().catch(() => {
    snackbar.error("載入雲端清單設定失敗");
  });
  void loadPlatformChecklist().catch(() => {});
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
        :disabled="syncingAllCloud || selectedSyncCount === 0"
        @click="handleSyncAllCloud"
      >
        <RIcon name="mdi-cloud-sync-outline" />
        {{
          syncingAllCloud
            ? "同步雲端清單中..."
            : `同步已勾選平台（${selectedSyncCount}）`
        }}
      </RButton>
      <RButton
        v-if="cloudEnabled && syncingAllCloud"
        variant="tonal"
        :color="stopSyncRequested ? 'primary' : 'error'"
        size="sm"
        @click="handleStopSync"
      >
        <RIcon
          :name="
            stopSyncRequested
              ? 'mdi-play-circle-outline'
              : 'mdi-pause-circle-outline'
          "
        />
        {{ stopSyncRequested ? "取消暫停" : "暫停同步" }}
      </RButton>
      <RButton
        v-else-if="cloudEnabled && pausedSyncCount > 0"
        variant="flat"
        color="primary"
        size="sm"
        @click="handleResumePausedSync"
      >
        <RIcon name="mdi-play-circle-outline" />
        繼續同步（{{ pausedSyncCount }}）
      </RButton>
      <RButton
        v-if="cloudEnabled && (syncingAllCloud || pausedSyncCount > 0)"
        variant="tonal"
        color="error"
        size="sm"
        @click="handleCancelSync"
      >
        <RIcon name="mdi-close-circle-outline" />
        取消同步
      </RButton>
    </div>

    <div v-if="cloudEnabled && syncResults.length > 0" class="r-minerva-sync__form">
      <div v-if="hasRunSync || targetSyncRows.length > 0" class="r-minerva-sync__progress">
        <div class="r-minerva-sync__progress-head">
          <span>
            {{
              syncingAllCloud
                ? `正在同步（4 並行）：${runningPlatformsText || currentSyncPlatform || "..."}`
                : "雲端清單同步進度"
            }}
          </span>
          <span class="r-minerva-sync__progress-actions">
            <span>
              {{ completedSyncCount }} / {{ activeBatchTotal }}（{{ syncProgressPercent }}%）
            </span>
            <RButton
              v-if="syncingAllCloud"
              variant="tonal"
              :color="stopSyncRequested ? 'primary' : 'error'"
              size="sm"
              @click="handleStopSync"
            >
              <RIcon
                :name="
                  stopSyncRequested
                    ? 'mdi-play-circle-outline'
                    : 'mdi-pause-circle-outline'
                "
              />
              {{ stopSyncRequested ? "取消暫停" : "暫停同步" }}
            </RButton>
            <RButton
              v-else-if="pausedSyncCount > 0"
              variant="flat"
              color="primary"
              size="sm"
              @click="handleResumePausedSync"
            >
              <RIcon name="mdi-play-circle-outline" />
              繼續同步（{{ pausedSyncCount }}）
            </RButton>
            <RButton
              v-if="syncingAllCloud || pausedSyncCount > 0"
              variant="tonal"
              color="error"
              size="sm"
              @click="handleCancelSync"
            >
              <RIcon name="mdi-close-circle-outline" />
              取消同步
            </RButton>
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
        <div class="r-minerva-sync__checklist-head">
          <label>
            平台勾選清單與執行狀況（已勾選 {{ selectedSyncCount }} /
            {{ syncResults.length }}）
          </label>
          <div class="r-minerva-sync__checklist-actions">
            <RButton
              variant="tonal"
              size="sm"
              :disabled="syncingAllCloud"
              @click="selectAllPlatforms"
            >
              全選
            </RButton>
            <RButton
              variant="tonal"
              size="sm"
              :disabled="syncingAllCloud"
              @click="clearAllPlatforms"
            >
              取消全選
            </RButton>
            <RButton
              variant="tonal"
              size="sm"
              :disabled="syncingAllCloud"
              @click="selectUnfinishedPlatforms"
            >
              只選未完成 / 失敗
            </RButton>
          </div>
        </div>
        <div class="r-minerva-sync__status-list">
          <label
            v-for="r in syncResults"
            :key="r.platform_id"
            class="r-minerva-sync__status-row"
            :class="`r-minerva-sync__status-row--${r.status}`"
          >
            <span class="r-minerva-sync__status-left">
              <input
                v-model="r.selected"
                type="checkbox"
                :disabled="syncingAllCloud"
              />
              <span class="r-minerva-sync__status-name">{{ r.display_name }}</span>
              <span class="r-minerva-sync__status-count">
                （雲端 {{ r.cloud_rom_count.toLocaleString() }}）
              </span>
            </span>
            <span class="r-minerva-sync__status-detail">
              <template v-if="r.status === 'idle'">待同步</template>
              <template v-else-if="r.status === 'pending'">等待中</template>
              <template v-else-if="r.status === 'running'">
                <span class="r-minerva-sync__running-text">
                  <span class="r-minerva-sync__spinner" aria-hidden="true" />
                  <template v-if="r.total_catalog > 0 || (r.total_bios || 0) > 0">
                    同步中：共 {{ r.total_catalog.toLocaleString() }} 筆遊戲<template
                      v-if="(r.total_bios || 0) > 0"
                    >
                      、{{ (r.total_bios || 0).toLocaleString() }} 筆 BIOS</template
                    >（+{{ r.added.toLocaleString() }} ROM）
                  </template>
                  <template v-else>同步中（讀取清單中...）</template>
                </span>
              </template>
              <template v-else-if="r.status === 'paused'">已暫停</template>
              <template v-else-if="r.status === 'ok'">
                完成：共 {{ r.total_catalog.toLocaleString() }} 筆遊戲<template
                  v-if="(r.total_bios || 0) > 0"
                >
                  、{{ (r.total_bios || 0).toLocaleString() }} 筆 BIOS</template
                >（<template v-if="r.added > 0 || (r.removed || 0) === 0">+{{ r.added.toLocaleString() }} ROM</template><template v-if="r.added > 0 && (r.removed || 0) > 0">、</template><template v-if="(r.removed || 0) > 0">-{{ (r.removed || 0).toLocaleString() }} ROM</template><template
                  v-if="r.bios_added > 0"
                >
                  、+{{ r.bios_added.toLocaleString() }} BIOS</template
                >）
              </template>
              <template v-else-if="r.status === 'no_match'">無對應雲端清單</template>
              <template v-else>失敗：{{ r.error || "未知錯誤" }}</template>
            </span>
          </label>
        </div>
        <div class="r-minerva-sync__checklist-footer">
          <RButton
            variant="tonal"
            color="error"
            size="sm"
            :disabled="syncingAllCloud"
            @click="clearCompletedSyncStatus"
          >
            <RIcon name="mdi-broom" />
            重設同步狀態紀錄（全部恢復待同步）
          </RButton>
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
  align-items: center;
  gap: 0.75rem;
  font-size: 0.85rem;
}

.r-minerva-sync__progress-actions {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  flex-shrink: 0;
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
  cursor: pointer;
  border: 1px solid rgba(255, 255, 255, 0.08);
  background: rgba(255, 255, 255, 0.02);
}

.r-minerva-sync__checklist-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
}

.r-minerva-sync__checklist-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}

.r-minerva-sync__checklist-footer {
  display: flex;
  justify-content: flex-end;
  padding-top: 0.45rem;
  border-top: 1px solid rgba(255, 255, 255, 0.08);
}

.r-minerva-sync__status-left {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
}

.r-minerva-sync__status-count {
  font-size: 0.78rem;
  opacity: 0.65;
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

.r-minerva-sync__running-text {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}

.r-minerva-sync__spinner {
  display: inline-block;
  width: 13px;
  height: 13px;
  border: 2px solid rgba(56, 189, 248, 0.3);
  border-top-color: #38bdf8;
  border-radius: 50%;
  animation: r-minerva-spin 0.8s linear infinite;
  flex-shrink: 0;
}

@keyframes r-minerva-spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}
</style>
