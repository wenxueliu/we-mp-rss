<template>
  <a-card class="collector-card" :bordered="true" :loading="loading">
    <div class="card-body">
      <div class="info-row">
        <span class="collector-icon">📡</span>
        <span class="collector-name">{{ collector.name }}</span>
        <collector-status-badge
          v-if="collector.status"
          :status="collector.status"
        />
        <a-popover v-if="collector.last_sync" position="bottom">
          <a-tag color="arcoblue" size="small">
            {{ formatTime(collector.last_sync.synced_at) }}
          </a-tag>
          <template #content>
            <div class="sync-detail-popover">
              <p>状态: {{ collector.last_sync.status }}</p>
              <p v-if="collector.last_sync.items_fetched !== undefined">
                获取: {{ collector.last_sync.items_fetched }} 篇
              </p>
              <p v-if="collector.last_sync.error_message">
                错误: {{ collector.last_sync.error_message }}
              </p>
            </div>
          </template>
        </a-popover>
        <code v-if="collector.full_sync_cron" class="cron-tag">{{
          collector.full_sync_cron
        }}</code>
        <code v-if="collector.incremental_sync_cron" class="cron-tag">{{
          collector.incremental_sync_cron
        }}</code>
       <span v-if="!collector.full_sync_cron && !collector.incremental_sync_cron" class="text-muted">未配置</span>
      </div>
    </div>

    <template #actions>
      <div class="card-actions">
               <a-dropdown>
          <a-button type="primary" size="mini" :disabled="collector.status === 'running'" :loading="syncing">
            采集
            <template #icon><icon-down /></template>
          </a-button>
          <template #content>
            <a-doption @click="handleSync('incremental')">增量采集</a-doption>
            <a-doption @click="handleSync('full')">全量采集</a-doption>
          </template>
        </a-dropdown>
        <a-button size="mini" @click="handleDetail">详情</a-button>
        <a-button size="mini" @click="handleConfig">配置</a-button>
      </div>
    </template>
  </a-card>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import {
  IconDown,
} from "@arco-design/web-vue/es/icon";
import CollectorStatusBadge from "./CollectorStatusBadge.vue";
import type { CollectorInfo } from "@/api/collector";

const props = withDefaults(
  defineProps<{
    collector: CollectorInfo;
    loading?: boolean;
  }>(),
  {
    loading: false,
  },
);

const emit = defineEmits<{
  sync: [source: string, syncType: "incremental" | "full"];
  config: [source: string];
}>();

const router = useRouter();
const syncing = ref(false);

const sourceLabel = computed(() => {
  switch (props.collector.name) {
    case "zhihu":
      return "知乎";
    case "wx":
      return "微信公众号";
    case "bilibili":
      return "B站收藏夹";
    default:
      return props.collector.name;
  }
});

const formatTime = (timeStr: string | undefined | null): string => {
  if (!timeStr) return "未知";
  try {
    const d = new Date(timeStr);
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  } catch {
    return timeStr;
  }
};

const handleSync = (type: "incremental" | "full") => {
  syncing.value = true;
  emit("sync", props.collector.name, type);
  setTimeout(() => {
    syncing.value = false;
  }, 3000);
};

const handleDetail = () => {
  router.push(`/collectors/${props.collector.name}`);
};

const handleConfig = () => {
  emit("config", props.collector.name);
};
</script>

<style scoped>
.collector-card {
  margin-bottom: 8px;
  border-radius: 8px;
  transition: box-shadow 0.2s ease;
}

.collector-card:hover {
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.08);
}

.card-body {
  padding: 0;
}

.info-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.collector-icon {
  font-size: 14px;
}

.collector-name {
  font-weight: 600;
  font-size: 14px;
}

.cron-tag {
  font-size: 11px;
  background: var(--color-fill-2);
  padding: 1px 5px;
  border-radius: 3px;
  color: var(--color-text-2);
}

.text-muted {
  color: var(--color-text-3);
  font-size: 12px;
}

.card-actions {
  display: flex;
  gap: 4px;
}

.sync-detail-popover {
  font-size: 12px;
  line-height: 1.5;
}

.sync-detail-popover p {
  margin: 2px 0;
}
</style>
