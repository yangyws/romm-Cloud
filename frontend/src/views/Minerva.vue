<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RChip, RIcon } from "@/lib";
import api from "@/services/api";
import { formatBytes } from "@/utils";

interface MinervaTask {
  gid: string;
  torrent_id: string;
  file_index: number;
  file_name: string;
  platform_folder: string;
  rom_id?: number | null;
  status: string;
  total_length: number;
  completed_length: number;
  progress_pct: number;
  download_speed: number;
  connections: number;
  num_seeders: number;
  eta_seconds: number | null;
  error: string;
  created_at: number;
}

const snackbar = useSnackbar();
const tasks = ref<MinervaTask[]>([]);
const aria2Connected = ref(true);
const busyGid = ref<string>("");
const clearingFinished = ref(false);
let pollTimer: ReturnType<typeof setInterval> | null = null;

const hasActiveTasks = computed(() =>
  tasks.value.some((t) => t.status === "downloading" || t.status === "paused"),
);
const completedCount = computed(
  () => tasks.value.filter((t) => t.status === "completed").length,
);
const errorCount = computed(
  () => tasks.value.filter((t) => t.status === "error").length,
);

function formatEta(seconds: number | null): string {
  if (seconds === null || seconds <= 0) return "--";
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m < 60) return `${m}m ${s}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

async function loadTasks() {
  try {
    const prevDownloading = new Set(
      tasks.value.filter((t) => t.status === "downloading").map((t) => t.gid),
    );
    const { data } = await api.get<{
      aria2_connected: boolean;
      tasks: MinervaTask[];
    }>("/minerva/tasks");
    aria2Connected.value = data.aria2_connected;
    tasks.value = data.tasks;

    for (const t of data.tasks) {
      if (prevDownloading.has(t.gid) && t.status === "completed") {
        snackbar.success(
          `已完成下載並匯入 ${t.platform_folder}/${t.file_name}`,
        );
      }
    }
  } catch {
    // ignore transient poll failures
  }
}

async function handlePause(gid: string) {
  busyGid.value = gid;
  try {
    await api.post(`/minerva/tasks/${gid}/pause`);
    await loadTasks();
    snackbar.success("已暫停下載");
  } catch {
    snackbar.error("暫停任務失敗");
  } finally {
    busyGid.value = "";
  }
}

async function handleResume(gid: string) {
  busyGid.value = gid;
  try {
    await api.post(`/minerva/tasks/${gid}/resume`);
    await loadTasks();
    snackbar.success("已繼續下載");
  } catch {
    snackbar.error("繼續任務失敗");
  } finally {
    busyGid.value = "";
  }
}

async function handleCancel(gid: string) {
  busyGid.value = gid;
  try {
    await api.delete(`/minerva/tasks/${gid}`);
    await loadTasks();
    snackbar.success("已取消並移除任務");
  } catch {
    snackbar.error("取消任務失敗");
  } finally {
    busyGid.value = "";
  }
}

async function handleClearFinished(scope: "completed" | "error" | "finished") {
  clearingFinished.value = true;
  try {
    const { data } = await api.delete<{ removed: number }>(
      `/minerva/tasks/clear-finished?scope=${scope}`,
    );
    await loadTasks();
    const label =
      scope === "error" ? "失敗任務" : scope === "finished" ? "已結束任務" : "已入庫任務";
    snackbar.success(`已清除 ${data.removed} 筆${label}`);
  } catch {
    snackbar.error("清除任務失敗");
  } finally {
    clearingFinished.value = false;
  }
}

onMounted(async () => {
  await loadTasks();
  pollTimer = setInterval(() => {
    if (hasActiveTasks.value) {
      void loadTasks();
    }
  }, 2000);
});

onUnmounted(() => {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
});
</script>

<template>
  <div class="r-taskmgr">
    <header class="r-taskmgr__header">
      <div>
        <h1 class="r-taskmgr__title">Minerva BT 任務總管</h1>
        <p class="r-taskmgr__subtitle">
          集中監控 Aria2 BT 下載進度，支援暫停、繼續與取消；下載完成會自動移入對應平台並標記為本地已有 ROM。
        </p>
      </div>
      <div class="r-taskmgr__head-actions">
        <RChip :color="aria2Connected ? 'success' : 'warning'" size="sm">
          {{ aria2Connected ? "Aria2 引擎連線中" : "Aria2 待機中（有任務時啟動）" }}
        </RChip>
        <RButton
          v-if="completedCount > 0"
          variant="tonal"
          size="sm"
          :disabled="clearingFinished"
          @click="handleClearFinished('completed')"
        >
          <RIcon name="mdi-broom" />
          清除已入庫 ({{ completedCount }})
        </RButton>
        <RButton
          v-if="errorCount > 0"
          variant="tonal"
          size="sm"
          :disabled="clearingFinished"
          @click="handleClearFinished('error')"
        >
          <RIcon name="mdi-delete-sweep-outline" />
          清除失敗 ({{ errorCount }})
        </RButton>
        <RButton variant="text" size="sm" @click="loadTasks">
          <RIcon name="mdi-refresh" />
          重新整理
        </RButton>
      </div>
    </header>

    <section class="r-taskmgr__card">
      <div v-if="tasks.length > 0" class="r-taskmgr__list">
        <div v-for="task in tasks" :key="task.gid" class="r-taskmgr__item">
          <div class="r-taskmgr__top">
            <div class="r-taskmgr__info">
              <div class="r-taskmgr__name">{{ task.file_name }}</div>
              <div class="r-taskmgr__meta">
                目標：roms/{{ task.platform_folder }}/ ·
                {{ formatBytes(task.completed_length) }} / {{ formatBytes(task.total_length) }}
                <template v-if="task.status === 'downloading'">
                  · {{ formatBytes(task.download_speed) }}/s · Peers: {{ task.connections }} (Seeds: {{ task.num_seeders }}) · 剩餘 {{ formatEta(task.eta_seconds) }}
                </template>
                <template v-else-if="task.status === 'paused'">
                  · 已暫停
                </template>
              </div>
              <div v-if="task.error" class="r-taskmgr__error">
                {{ task.error }}
              </div>
            </div>

            <div class="r-taskmgr__controls">
              <RChip
                :color="
                  task.status === 'completed'
                    ? 'success'
                    : task.status === 'error'
                      ? 'error'
                      : task.status === 'paused'
                        ? 'warning'
                        : 'primary'
                "
                size="sm"
              >
                {{
                  task.status === "completed"
                    ? "已入庫"
                    : task.status === "error"
                      ? "失敗"
                      : task.status === "paused"
                        ? `已暫停 ${task.progress_pct}%`
                        : `${task.progress_pct}%`
                }}
              </RChip>

              <RButton
                v-if="task.status === 'downloading'"
                variant="tonal"
                size="sm"
                :disabled="busyGid === task.gid"
                @click="handlePause(task.gid)"
              >
                <RIcon name="mdi-pause" />
                暫停
              </RButton>
              <RButton
                v-else-if="task.status === 'paused'"
                variant="primary"
                size="sm"
                :disabled="busyGid === task.gid"
                @click="handleResume(task.gid)"
              >
                <RIcon name="mdi-play" />
                繼續
              </RButton>
              <RButton
                variant="text"
                size="sm"
                :disabled="busyGid === task.gid"
                @click="handleCancel(task.gid)"
              >
                <RIcon name="mdi-close" />
                {{ task.status === "completed" || task.status === "error" ? "移除" : "取消" }}
              </RButton>
            </div>
          </div>

          <div class="r-taskmgr__track">
            <div
              class="r-taskmgr__bar"
              :class="{
                'is-done': task.status === 'completed',
                'is-paused': task.status === 'paused',
              }"
              :style="{ width: `${Math.min(100, Math.max(0, task.progress_pct))}%` }"
            />
          </div>
        </div>
      </div>
      <p v-else class="r-taskmgr__empty">
        目前沒有任何 BT 下載任務。您可以到各平台遊戲庫點進尚未下載的遊戲，按「從 Minerva BT 下載 ROM」就會出現在這裡。
      </p>
    </section>
  </div>
</template>

<style scoped>
.r-taskmgr {
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
  max-width: 1100px;
  padding: 1rem 0;
}

.r-taskmgr__header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
  flex-wrap: wrap;
}

.r-taskmgr__title {
  margin: 0;
  font-size: 1.5rem;
  font-weight: 700;
}

.r-taskmgr__subtitle {
  margin: 0.35rem 0 0;
  opacity: 0.78;
  font-size: 0.9rem;
}

.r-taskmgr__head-actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.r-taskmgr__card {
  background: var(--romm-surface, rgba(255, 255, 255, 0.04));
  border: 1px solid var(--romm-border, rgba(255, 255, 255, 0.1));
  border-radius: 12px;
  padding: 1rem 1.25rem;
}

.r-taskmgr__list {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}

.r-taskmgr__item {
  padding: 0.8rem;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.03);
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
}

.r-taskmgr__top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.r-taskmgr__info {
  min-width: 0;
  flex: 1;
}

.r-taskmgr__name {
  font-weight: 600;
  font-size: 0.95rem;
  word-break: break-word;
}

.r-taskmgr__meta {
  font-size: 0.78rem;
  opacity: 0.74;
  margin-top: 0.2rem;
}

.r-taskmgr__error {
  color: #ff6b6b;
  font-size: 0.8rem;
  margin-top: 0.25rem;
}

.r-taskmgr__controls {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex-wrap: wrap;
}

.r-taskmgr__track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.1);
  overflow: hidden;
}

.r-taskmgr__bar {
  height: 100%;
  background: var(--romm-accent, #7c5cff);
  transition: width 0.3s ease;
}

.r-taskmgr__bar.is-done {
  background: #38d399;
}

.r-taskmgr__bar.is-paused {
  background: #f59e0b;
}

.r-taskmgr__empty {
  margin: 0;
  opacity: 0.7;
  font-size: 0.9rem;
}

.r-taskmgr__advanced {
  font-size: 0.9rem;
  opacity: 0.88;
}

.r-taskmgr__advanced summary {
  cursor: pointer;
  user-select: none;
  font-weight: 600;
}

.r-taskmgr__advanced-body {
  margin-top: 0.75rem;
}
</style>
