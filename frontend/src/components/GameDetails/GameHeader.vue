<script setup lang="ts">
// GameHeader: right-column header for the details view.
// Four rows, top to bottom:
//   1. Title, or the game's scraped logo when the user opts in (+ previous /
//      next game arrows on the right, desktop only)
//   2. Meta (year · platform-icon + platform · verified RTag)
//   3. Tags (regions + languages + custom tags) as RTag primitives,
//      each a `searchLocation` pivot into the filtered search
//   4. GameActions (Play · Download · Favorite · Share · More)
//
// Metadata-provider links live in the Metadata tab, not the header.
// Genre/franchise belong in the Overview tab info grid.
import { computed, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import GameActions from "@/components/GameActions/GameActions.vue";
import MainSiblingToggle from "@/components/GameDetails/MainSiblingToggle.vue";
import PrevNextNav from "@/components/GameDetails/PrevNextNav.vue";
import VersionSwitcher from "@/components/GameDetails/VersionSwitcher.vue";
import PlatformIcon from "@/components/shared/PlatformIcon.vue";
import { useBreakpoint } from "@/composables/useBreakpoint";
import { useGameActions } from "@/composables/useGameActions";
import { useMinervaCloud } from "@/composables/useMinervaCloud";
import { useSnackbar } from "@/composables/useSnackbar";
import { useUISettings } from "@/composables/useUISettings";
import { RButton, RIcon, RTag, RTooltip } from "@/lib";
import api from "@/services/api";
import romApi from "@/services/api/rom";
import storeGalleryRoms from "@/stores/galleryRoms";
import storeRoms, { type DetailedRom } from "@/stores/roms";
import { formatBytes } from "@/utils";
import { versionedResourceUrl } from "@/utils/romFiles";
import { searchLocation } from "@/utils/searchLocation";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
// Phones render the arrows around the cover instead (GameDetails).
const { smAndDown, xs } = useBreakpoint();

const props = defineProps<{
  rom: DetailedRom;
  title: string;
  platformLabel: string;
  releaseDate: string | null;
  verified: boolean;
  regions: string[];
  languages: string[];
  tags: string[];
}>();

const actions = useGameActions(() => props.rom);
const { showLogoTitle } = useUISettings();
const snackbar = useSnackbar();
const romsStore = storeRoms();
const galleryRomsStore = storeGalleryRoms();

interface MinervaRomTask {
  gid: string;
  rom_id?: number | null;
  status: string;
  progress_pct: number;
  download_speed: number;
  connections: number;
  num_seeders: number;
  completed_length: number;
  total_length: number;
  error: string;
}

const btStarting = ref(false);
const btTask = ref<MinervaRomTask | null>(null);
const hasMinervaCloud = ref(false);
const { minervaCloudEnabled, refreshMinervaCloudEnabled } = useMinervaCloud();
let btPollTimer: ReturnType<typeof setInterval> | null = null;

watch(
  () => props.rom.id,
  async (id) => {
    hasMinervaCloud.value = false;
    btTask.value = null;
    if (btPollTimer) {
      clearInterval(btPollTimer);
      btPollTimer = null;
    }
    if (!id) return;
    const enabled = minervaCloudEnabled.value || (await refreshMinervaCloudEnabled());
    if (!enabled) return;
    try {
      const { data } = await api.get<{ available: boolean }>(
        `/minerva/rom-availability/${id}`,
      );
      hasMinervaCloud.value = Boolean(data.available);
    } catch {
      // ignore if minerva index unavailable
    }
    if (props.rom.missing_from_fs) {
      await pollBtTask();
      if (
        btTask.value &&
        (btTask.value.status === "downloading" ||
          btTask.value.status === "paused" ||
          btTask.value.status === "queued")
      ) {
        btPollTimer = setInterval(() => {
          void pollBtTask();
        }, 2000);
      }
    }
  },
  { immediate: true },
);

async function pollBtTask() {
  try {
    const prevStatus = btTask.value?.status;
    const { data } = await api.get<{ tasks: MinervaRomTask[] }>("/minerva/tasks");
    const slug = props.rom.platform_fs_slug?.toLowerCase();
    const found =
      data.tasks.find(
        (t) =>
          t.rom_id === props.rom.id ||
          (t.file_name === props.rom.fs_name &&
            (!slug || t.platform_folder?.toLowerCase() === slug)),
      ) ?? null;
    btTask.value = found;
    if (found && found.status === "completed") {
      if (btPollTimer) {
        clearInterval(btPollTimer);
        btPollTimer = null;
      }
      if (prevStatus === "downloading" || prevStatus === "paused") {
        snackbar.success(`已完成下載並入庫：${props.rom.fs_name}`);
      }
      const { data: freshRom } = await romApi.getRom({ romId: props.rom.id });
      romsStore.cacheDetailedRom(freshRom);
      romsStore.update(freshRom);
      galleryRomsStore.update(freshRom);
    } else if (found && found.status === "error") {
      if (btPollTimer) {
        clearInterval(btPollTimer);
        btPollTimer = null;
      }
    }
  } catch {
    // ignore transient poll error
  }
}

async function startMinervaBtDownload() {
  btStarting.value = true;
  try {
    const { data } = await api.post<{ status?: string }>(
      `/minerva/download-rom/${props.rom.id}`,
    );
    if (data?.status === "queued") {
      snackbar.info(`同種子包已有下載中任務，已加入排隊等待：${props.rom.fs_name}`);
    } else {
      snackbar.success(`已開始 BT 下載：${props.rom.fs_name}`);
    }
    await pollBtTask();
    if (!btPollTimer) {
      btPollTimer = setInterval(() => {
        void pollBtTask();
      }, 2000);
    }
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "啟動 Minerva BT 下載失敗");
  } finally {
    btStarting.value = false;
  }
}

async function pauseBtTask() {
  if (!btTask.value) return;
  await api.post(`/minerva/tasks/${btTask.value.gid}/pause`);
  await pollBtTask();
}

async function resumeBtTask() {
  if (!btTask.value) return;
  await api.post(`/minerva/tasks/${btTask.value.gid}/resume`);
  await pollBtTask();
}

async function cancelBtTask() {
  if (!btTask.value) return;
  await api.delete(`/minerva/tasks/${btTask.value.gid}`);
  btTask.value = null;
  if (btPollTimer) {
    clearInterval(btPollTimer);
    btPollTimer = null;
  }
}

onUnmounted(() => {
  if (btPollTimer) {
    clearInterval(btPollTimer);
    btPollTimer = null;
  }
});

const logoSrc = computed(() => {
  const path = props.rom.ss_metadata?.logo_path;
  return path ? versionedResourceUrl(path, props.rom.updated_at) : null;
});
// Load state is keyed on the URL, so a rescan that replaces the logo gets a
// fresh try.
const failedSrc = ref<string | null>(null);
const loadedLogo = ref<{ src: string; ratio: number } | null>(null);
const logoUrl = computed(() =>
  showLogoTitle.value && logoSrc.value !== failedSrc.value
    ? logoSrc.value
    : null,
);

// Every logo gets the same area, so a square one reads as large as a wide one.
const LOGO_MAX_WIDTH = 420;
const LOGO_BOX = {
  regular: { area: 40000, maxHeight: 176 },
  xs: { area: 22000, maxHeight: 120 },
};
const logoStyle = computed(() => {
  const box = xs.value ? LOGO_BOX.xs : LOGO_BOX.regular;
  const ratio =
    loadedLogo.value?.src === logoSrc.value ? loadedLogo.value.ratio : null;
  const width = ratio
    ? Math.min(Math.sqrt(box.area * ratio), box.maxHeight * ratio)
    : null;
  return {
    maxWidth: `min(100%, ${LOGO_MAX_WIDTH}px)`,
    maxHeight: `${box.maxHeight}px`,
    width: width ? `${Math.round(width)}px` : undefined,
  };
});
function onLogoLoad(event: Event) {
  const img = event.target as HTMLImageElement;
  if (logoSrc.value && img.naturalWidth && img.naturalHeight) {
    loadedLogo.value = {
      src: logoSrc.value,
      ratio: img.naturalWidth / img.naturalHeight,
    };
  }
}
</script>

<template>
  <div class="r-det-header">
    <div class="r-det-header__title-row">
      <h1
        class="r-det-header__title"
        :class="{ 'r-det-header__title--logo': logoUrl }"
      >
        <img
          v-if="logoUrl"
          :src="logoUrl"
          :alt="title"
          class="r-det-header__logo"
          :style="logoStyle"
          @load="onLogoLoad"
          @error="failedSrc = logoSrc"
        />
        <template v-else>{{ title }}</template>
      </h1>
      <PrevNextNav v-if="!smAndDown" :rom-id="rom.id" />
    </div>

    <div class="r-det-header__meta">
      <router-link
        v-if="actions.platformPath.value"
        :to="actions.platformPath.value"
        class="r-det-header__platform"
        :aria-label="t('platform.browse-platform', { platform: platformLabel })"
      >
        <PlatformIcon
          :slug="rom.platform_slug"
          :fs-slug="rom.platform_fs_slug"
          :alt="platformLabel"
          :size="16"
        />
        {{ platformLabel }}
      </router-link>
      <span v-if="releaseDate" class="r-det-header__sep"> · </span>
      <span v-if="releaseDate">{{ releaseDate }}</span>
      <span v-if="verified" class="r-det-header__sep"> · </span>
      <!-- Icon-only verified indicator. The check decagram is a strong
           enough signal on its own; the "Verified" word was just noise
           in a row that's already mostly text. The tooltip spells out
           what "verified" means (a database hash match) so the badge
           isn't cryptic; the short label is the accessible name. -->
      <span
        v-if="verified"
        class="r-det-header__verified"
        :aria-label="t('rom.verified-rom')"
        tabindex="0"
      >
        <RIcon icon="mdi-check-decagram" :size="18" color="success" />
        <RTooltip
          :text="t('rom.verified-rom-hint')"
          location="top"
          activator="parent"
        />
      </span>

      <span
        v-if="regions.length || languages.length || tags.length"
        class="r-det-header__sep"
      >
        ·
      </span>

      <span
        v-if="regions.length || languages.length || tags.length"
        class="r-det-header__tags"
      >
        <router-link
          v-for="r in regions"
          :key="`r-${r}`"
          :to="searchLocation('regions', r)"
          class="r-det-header__tag-link"
        >
          <RTag :text="r" tone="info" size="small" />
        </router-link>
        <router-link
          v-for="l in languages"
          :key="`l-${l}`"
          :to="searchLocation('languages', l)"
          class="r-det-header__tag-link"
        >
          <RTag :text="l" tone="brand" size="small" />
        </router-link>
        <router-link
          v-for="tag in tags"
          :key="`t-${tag}`"
          :to="searchLocation('tags', tag)"
          class="r-det-header__tag-link"
        >
          <RTag :text="tag" size="small" />
        </router-link>
      </span>
    </div>

    <div v-if="rom.sibling_roms.length > 0" class="r-det-header__versions">
      <VersionSwitcher :rom="rom" />
      <MainSiblingToggle :rom="rom" />
    </div>

    <GameActions :rom="rom" />

    <div v-if="rom.missing_from_fs" class="r-det-header__minerva-box">
      <div class="r-det-header__minerva-row">
        <div class="r-det-header__minerva-info">
          <RTag text="雲端有 ROM" tone="brand" size="small" />
          <RIcon name="mdi-cloud-download-outline" />
          <span>尚未 BT 下載 ROM</span>
        </div>
        <div class="r-det-header__minerva-btns">
          <RButton
            v-if="!btTask || btTask.status === 'error'"
            variant="primary"
            size="sm"
            :disabled="btStarting"
            @click="startMinervaBtDownload"
          >
            <RIcon name="mdi-download" />
            {{ btStarting ? "啟動 Aria2 中..." : "從 Minerva BT 下載 ROM" }}
          </RButton>
          <template v-else-if="btTask.status === 'downloading'">
            <RButton variant="tonal" size="sm" @click="pauseBtTask">
              <RIcon name="mdi-pause" />
              暫停 ({{ btTask.progress_pct }}%)
            </RButton>
            <RButton variant="text" size="sm" @click="cancelBtTask">
              <RIcon name="mdi-close" />
              取消
            </RButton>
          </template>
          <template v-else-if="btTask.status === 'queued'">
            <RTag text="排隊等待中（同種子包完成後自動開始）" tone="warning" size="small" />
            <RButton variant="text" size="sm" @click="cancelBtTask">
              <RIcon name="mdi-close" />
              取消排隊
            </RButton>
          </template>
          <template v-else-if="btTask.status === 'paused'">
            <RButton variant="primary" size="sm" @click="resumeBtTask">
              <RIcon name="mdi-play" />
              繼續 ({{ btTask.progress_pct }}%)
            </RButton>
            <RButton variant="text" size="sm" @click="cancelBtTask">
              <RIcon name="mdi-close" />
              取消
            </RButton>
          </template>
        </div>
      </div>
      <div v-if="btTask && (btTask.status === 'downloading' || btTask.status === 'paused')" class="r-det-header__minerva-prog">
        <div class="r-det-header__minerva-meta">
          {{ formatBytes(btTask.completed_length) }} / {{ formatBytes(btTask.total_length) }} ·
          {{ formatBytes(btTask.download_speed) }}/s ·
          Peers: {{ btTask.connections }} (Seeds: {{ btTask.num_seeders }})
        </div>
        <div class="r-det-header__minerva-track">
          <div
            class="r-det-header__minerva-bar"
            :style="{ width: `${Math.min(100, Math.max(0, btTask.progress_pct))}%` }"
          />
        </div>
      </div>
      <div v-else-if="btTask?.error" class="r-det-header__minerva-err">
        {{ btTask.error }}
      </div>
    </div>
    <div v-else class="r-det-header__local-badge">
      <RTag text="本地已有 ROM" tone="success" size="small" />
      <RTag v-if="hasMinervaCloud" text="雲端有 ROM" tone="info" size="small" />
    </div>
  </div>
</template>

<style scoped>
.r-det-header {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 24px;
}

.r-det-header__title-row {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}

.r-det-header__title {
  flex: 1;
  min-width: 0;
  font-size: var(--r-font-size-4xl);
  font-weight: var(--r-font-weight-extrabold);
  line-height: 1.1;
  letter-spacing: -0.02em;
  margin: 0 0 2px 0;
  color: var(--r-color-fg-heading);
  text-shadow: 0 2px 20px var(--r-color-title-shadow);
}

.r-det-header__title--logo {
  display: flex;
}
/* A rim in the theme's text colour keeps dark lettering readable on dark,
   and light lettering on light. */
.r-det-header__logo {
  --logo-rim: color-mix(in srgb, var(--r-color-fg) 50%, transparent);
  filter: drop-shadow(0 0 1px var(--logo-rim))
    drop-shadow(0 0 1px var(--logo-rim));
}

.r-det-header__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13.5px;
  color: var(--r-color-fg-secondary);
}
.r-det-header__sep {
  opacity: 0.3;
}
.r-det-header__platform {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: inherit;
  text-decoration: none;
  cursor: pointer;
  border-radius: var(--r-radius-sm);
  transition: color 0.12s ease;
}
.r-det-header__platform:hover {
  color: var(--r-color-fg);
}

.r-det-header__minerva-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 14px;
  border-radius: 10px;
  border: 1px solid rgba(124, 92, 255, 0.35);
  background: rgba(124, 92, 255, 0.1);
}

.r-det-header__minerva-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.r-det-header__minerva-btns {
  display: flex;
  align-items: center;
  gap: 6px;
}

.r-det-header__minerva-info {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.9rem;
  font-weight: 600;
}

.r-det-header__minerva-meta {
  font-size: 0.78rem;
  opacity: 0.8;
  margin-bottom: 4px;
}

.r-det-header__minerva-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.12);
  overflow: hidden;
}

.r-det-header__minerva-bar {
  height: 100%;
  background: #7c5cff;
  transition: width 0.3s ease;
}

.r-det-header__minerva-err {
  color: #ff6b6b;
  font-size: 0.8rem;
}

.r-det-header__local-badge {
  display: flex;
  align-items: center;
}

.r-det-header__verified {
  position: relative;
  display: inline-flex;
  align-items: center;
  line-height: 1;
}

.r-det-header__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.r-det-header__tag-link {
  display: inline-flex;
  text-decoration: none;
  border-radius: var(--r-radius-chip);
}
/* Strengthen the border in the tag's own tone so the affordance reads the
   same for region / language / custom tags. */
.r-det-header__tag-link:hover :deep(.r-tag) {
  --r-tag-border: var(--r-tag-fg);
}

.r-det-header__versions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

html[data-bp~="xs"] .r-det-header__title {
  font-size: 20px;
}

/* Mobile: the cover sits centred above this header, so centre the title and
   its meta / tag rows to match instead of the desktop left-align. */
html[data-bp~="sm-and-down"] .r-det-header {
  align-items: center;
  text-align: center;
  padding-top: 4px;
}
html[data-bp~="sm-and-down"] .r-det-header__title-row {
  align-self: stretch;
}
html[data-bp~="sm-and-down"] .r-det-header__title--logo {
  justify-content: center;
}
html[data-bp~="sm-and-down"] .r-det-header__meta,
html[data-bp~="sm-and-down"] .r-det-header__tags,
html[data-bp~="sm-and-down"] .r-det-header__versions {
  justify-content: center;
}
</style>
