import { ref } from "vue";
import api from "@/services/api";

const minervaCloudEnabled = ref(false);
const minervaConfigLoaded = ref(false);
let pendingFetch: Promise<boolean> | null = null;

export function setMinervaCloudEnabled(enabled: boolean) {
  minervaCloudEnabled.value = enabled;
  minervaConfigLoaded.value = true;
}

export async function refreshMinervaCloudEnabled(force = false): Promise<boolean> {
  if (minervaConfigLoaded.value && !force) {
    return minervaCloudEnabled.value;
  }
  if (pendingFetch && !force) {
    return pendingFetch;
  }
  pendingFetch = api
    .get<{ enabled: boolean }>("/minerva/config")
    .then(({ data }) => {
      minervaCloudEnabled.value = Boolean(data.enabled);
      return minervaCloudEnabled.value;
    })
    .catch(() => {
      minervaCloudEnabled.value = false;
      return false;
    })
    .finally(() => {
      minervaConfigLoaded.value = true;
      pendingFetch = null;
    });
  return pendingFetch;
}

export function useMinervaCloud() {
  if (!minervaConfigLoaded.value && !pendingFetch) {
    void refreshMinervaCloudEnabled(false);
  }
  return {
    minervaCloudEnabled,
    minervaConfigLoaded,
    refreshMinervaCloudEnabled,
    setMinervaCloudEnabled,
  };
}
