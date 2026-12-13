<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RIcon } from "@/lib";
import api from "@/services/api";
import storePlatforms, { type Platform } from "@/stores/platforms";

interface TwDiffEntry {
  source: string;
  key: string;
  old: string;
  new: string;
  type: "added" | "updated";
}

interface TwSyncStatus {
  running: boolean;
  phase: string;
  current: number;
  total: number;
  current_source?: string;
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
}

const snackbar = useSnackbar();
const platformsStore = storePlatforms();

const rommPlatforms = ref<Platform[]>([]);
const twSyncPlatformId = ref<number | "all">("all");
const syncingTwNames = ref(false);
const twSyncStatus = ref<TwSyncStatus | null>(null);
let twPollTimer: ReturnType<typeof setInterval> | null = null;

const twSourceDateText = computed(() => {
  const s = twSyncStatus.value?.source_pushed_at;
  if (!s) return "";
  return s.replace("T", " ").replace("Z", " UTC");
});

const twSyncPct = computed(() => {
  const s = twSyncStatus.value;
  if (!s) return 0;
  if (s.phase === "done") return 100;
  if (!s.total) return s.phase === "fetching_dict" ? 5 : 10;
  return Math.min(99, Math.round((s.current / s.total) * 100));
});

const twSyncText = computed(() => {
  const s = twSyncStatus.value;
  if (!s) return "";
  if (s.phase === "fetching_dict") {
    if (s.total > 0) {
      return `正在檢查來源 (${s.current} / ${s.total})：${s.current_source || "準備中..."}`;
    }
    return "正在取得各平台 CSV 清單並準備比對...";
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

function stopTwSyncPoll() {
  if (twPollTimer) {
    clearInterval(twPollTimer);
    twPollTimer = null;
  }
}

async function pollTwSyncStatus(notifyOnFinish = true) {
  try {
    const { data } = await api.get<TwSyncStatus>("/minerva/library/sync-tw-names/status");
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
    const { data } = await api.post<TwSyncStatus>(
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

onMounted(async () => {
  rommPlatforms.value = await platformsStore.fetchPlatforms();
  await pollTwSyncStatus(false);
  if (syncingTwNames.value) {
    twPollTimer = setInterval(() => {
      void pollTwSyncStatus(true);
    }, 1000);
  }
});

onUnmounted(() => {
  stopTwSyncPoll();
});
</script>

<template>
  <section class="r-zhtw-sync">
    <header class="r-zhtw-sync__head">
      <h2>繁體中文名稱對照同步</h2>
      <p>
        從開源中英對照庫（<code>yingw/rom-name-cn</code> 與 GameTDB）逐一檢查各平台 CSV 雜湊（SHA）與來源異動，並將台灣繁體中文名稱與跨區別名寫入遊戲庫（R-Shop 會直接沿用此名稱）。
      </p>
    </header>

    <div class="r-zhtw-sync__controls">
      <div class="r-zhtw-sync__field">
        <label>檢查與同步範圍</label>
        <div class="r-zhtw-sync__row">
          <select
            v-model="twSyncPlatformId"
            class="r-zhtw-sync__select"
            :disabled="syncingTwNames"
          >
            <option value="all">全部平台（逐一檢查各平台 CSV）</option>
            <option v-for="p in rommPlatforms" :key="p.id" :value="p.id">
              單一平台：{{ p.display_name || p.name }} ({{ p.fs_slug }})
            </option>
          </select>
          <RButton
            variant="primary"
            size="sm"
            :disabled="syncingTwNames"
            @click="handleSyncTwNames(false)"
          >
            <RIcon name="mdi-translate" />
            {{ syncingTwNames ? "強制檢查各平台 CSV 中..." : "一鍵強制檢查並更新中文" }}
          </RButton>
          <RButton
            variant="tonal"
            size="sm"
            :disabled="syncingTwNames"
            @click="handleSyncTwNames(true)"
          >
            <RIcon name="mdi-refresh" />
            強制重抓並覆寫快取
          </RButton>
        </div>
      </div>
    </div>

    <div
      v-if="twSyncStatus && (twSyncStatus.phase !== 'idle' || twSourceDateText)"
      class="r-zhtw-sync__progress"
    >
      <div class="r-zhtw-sync__progress-head">
        <span>{{ twSyncText || `已記錄對照庫（${twSyncStatus.dictionary_entries.toLocaleString()} 筆）` }}</span>
        <span v-if="twSyncStatus.phase !== 'idle'">{{ twSyncPct }}%</span>
      </div>
      <div v-if="twSourceDateText" class="r-zhtw-sync__progress-meta">
        來源最後異動日期：{{ twSourceDateText }}
      </div>
      <div
        v-if="twSyncStatus.updated_sources?.length"
        class="r-zhtw-sync__progress-meta"
      >
        本次異動來源檔案：{{ twSyncStatus.updated_sources.join("、") }}
      </div>
      <div
        v-if="twSyncStatus.diff_entries?.length"
        class="r-zhtw-sync__diff-box"
      >
        <div class="r-zhtw-sync__progress-meta">
          詞庫異動明細（修改 {{ twSyncStatus.diff_updated || 0 }} 筆、新增 {{ twSyncStatus.diff_added || 0 }} 筆，顯示前 {{ twSyncStatus.diff_entries.length }} 筆）：
        </div>
        <ul class="r-zhtw-sync__diff-list">
          <li v-for="(d, i) in twSyncStatus.diff_entries" :key="i">
            <code>{{ d.source }}</code> · {{ d.key }}：
            <template v-if="d.type === 'updated'">
              <span class="r-zhtw-sync__diff-old">{{ d.old }}</span> →
              <span class="r-zhtw-sync__diff-new">{{ d.new }}</span>
            </template>
            <template v-else>
              <span class="r-zhtw-sync__diff-new">新增「{{ d.new }}」</span>
            </template>
          </li>
        </ul>
      </div>
      <div
        v-if="twSyncStatus.updated_roms?.length"
        class="r-zhtw-sync__diff-box"
      >
        <div class="r-zhtw-sync__progress-meta">
          遊戲庫實際更新（前 {{ twSyncStatus.updated_roms.length }} 款）：
        </div>
        <ul class="r-zhtw-sync__diff-list">
          <li v-for="(r, i) in twSyncStatus.updated_roms" :key="i">
            {{ r.name }} → <span class="r-zhtw-sync__diff-new">{{ r.zh }}</span>
          </li>
        </ul>
      </div>
      <div v-if="twSyncStatus.phase !== 'idle'" class="r-zhtw-sync__progress-track">
        <div
          class="r-zhtw-sync__progress-bar"
          :class="{
            'r-zhtw-sync__progress-bar--error': twSyncStatus.phase === 'error',
            'r-zhtw-sync__progress-bar--done': twSyncStatus.phase === 'done',
          }"
          :style="{ width: `${twSyncPct}%` }"
        />
      </div>
    </div>
  </section>
</template>

<style scoped>
.r-zhtw-sync {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-5);
  border-radius: var(--radius-lg);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
}

.r-zhtw-sync__head h2 {
  margin: 0 0 var(--space-1);
  font-size: var(--text-lg);
}

.r-zhtw-sync__head p {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--text-sm);
}

.r-zhtw-sync__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.r-zhtw-sync__field label {
  font-size: var(--text-sm);
  font-weight: 600;
}

.r-zhtw-sync__row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  align-items: center;
}

.r-zhtw-sync__select {
  min-width: 260px;
  max-width: 360px;
  padding: 8px 12px;
  border-radius: var(--radius-md);
  background: var(--color-surface-elevated);
  border: 1px solid var(--color-border);
  color: inherit;
  font-size: var(--text-sm);
}

.r-zhtw-sync__progress {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: var(--space-3);
  border-radius: var(--radius-md);
  background: var(--color-surface-elevated);
  border: 1px solid var(--color-border);
  font-size: var(--text-sm);
}

.r-zhtw-sync__progress-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.r-zhtw-sync__progress-meta {
  font-size: 0.78rem;
  color: var(--color-text-muted);
}

.r-zhtw-sync__progress-track {
  width: 100%;
  height: 8px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.08);
  overflow: hidden;
}

.r-zhtw-sync__progress-bar {
  height: 100%;
  border-radius: 999px;
  background: var(--color-primary, #6366f1);
  transition: width 0.25s ease;
}

.r-zhtw-sync__progress-bar--done {
  background: #34d399;
}

.r-zhtw-sync__progress-bar--error {
  background: #f87171;
}

.r-zhtw-sync__diff-box {
  margin-top: 4px;
}

.r-zhtw-sync__diff-list {
  margin: 4px 0 0;
  padding-left: 18px;
  max-height: 220px;
  overflow-y: auto;
  font-size: 0.78rem;
  line-height: 1.5;
}

.r-zhtw-sync__diff-old {
  text-decoration: line-through;
  opacity: 0.7;
}

.r-zhtw-sync__diff-new {
  color: #34d399;
  font-weight: 600;
}
</style>
