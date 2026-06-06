<template>
  <a-card class="collector-card" :bordered="true" :loading="loading">
    <template #title>
      <div class="card-header">
        <div class="card-header-left">
          <span class="collector-icon">📡</span>
          <span class="collector-name">{{ collector.name }}</span>
          <collector-status-badge
            v-if="collector.status"
            :status="collector.status"
          />
        </div>
        <div class="card-header-right">
          <a-popover v-if="collector.last_sync" position="bottom">
            <a-tag color="arcoblue" size="small">
              上次: {{ formatTime(collector.last_sync.synced_at) }}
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
        </div>
      </div>
    </template>

    <div class="card-body">
      <div class="info-grid">
        <div class="info-item">
          <span class="info-label">数据源</span>
          <span class="info-value">{{ sourceLabel }}</span>
        </div>
        <div class="info-item">
          <span class="info-label">全量同步</span>
          <span class="info-value">
            <code v-if="collector.full_sync_cron">{{
              collector.full_sync_cron
            }}</code>
            <span v-else class="text-muted">未配置</span>
          </span>
        </div>
        <div class="info-item">
          <span class="info-label">增量同步</span>
          <span class="info-value">
            <code v-if="collector.incremental_sync_cron">{{
              collector.incremental_sync_cron
            }}</code>
            <span v-else class="text-muted">未配置</span>
          </span>
        </div>
      </div>
    </div>

    <template #actions>
      <div class="card-actions">
        <a-button
          type="primary"
          size="small"
          :disabled="collector.status === 'running'"
          :loading="syncingManual"
          @click="handleSync('incremental', 'manual')"
        >
          <template #icon><icon-thunderbolt /></template>
          手动采集
        </a-button>
        <a-button
          size="small"
          :disabled="collector.status === 'running'"
          :loading="syncingIncremental"
          @click="handleSync('incremental', 'incremental')"
        >
          <template #icon><icon-thunderbolt /></template>
          增量采集
        </a-button>
        <a-button
          size="small"
          :disabled="collector.status === 'running'"
          :loading="syncingFull"
          @click="handleSync('full', 'full')"
        >
          <template #icon><icon-thunderbolt /></template>
          全量采集
        </a-button>
        <a-button size="small" @click="handleDetail">
          <template #icon><icon-file /></template>
          详情
        </a-button>
        <a-button size="small" @click="handleConfig">
          <template #icon><icon-settings /></template>
          配置
        </a-button>
      </div>
    </template>
  </a-card>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import { Message } from "@arco-design/web-vue";
import {
  IconThunderbolt,
  IconFile,
  IconSettings,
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
const syncingManual = ref(false);
const syncingIncremental = ref(false);
const syncingFull = ref(false);

const sourceLabel = computed(() => {
  switch (props.collector.name) {
    case "zhihu":
      return "知乎";
    case "wx":
      return "微信公众号";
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

const handleSync = (type: "incremental" | "full", buttonType: "manual" | "incremental" | "full") => {
  // 只激活点击按钮的 loading 状态
  if (buttonType === "manual") {
    syncingManual.value = true;
  } else if (buttonType === "incremental") {
    syncingIncremental.value = true;
  } else {
    syncingFull.value = true;
  }
  emit("sync", props.collector.name, type);
  // Reset syncing after a timeout so the UI isn't stuck
  setTimeout(() => {
    if (buttonType === "manual") {
      syncingManual.value = false;
    } else if (buttonType === "incremental") {
      syncingIncremental.value = false;
    } else {
      syncingFull.value = false;
    }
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
  margin-bottom: 16px;
  border-radius: 12px;
  transition: box-shadow 0.2s ease;
}

.collector-card:hover {
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.08);
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
}

.card-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.collector-icon {
  font-size: 20px;
}

.collector-name {
  font-weight: 600;
  font-size: 16px;
}

.card-body {
  padding: 4px 0;
}

.info-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px;
}

.info-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.info-label {
  font-size: 12px;
  color: var(--color-text-3);
}

.info-value {
  font-size: 14px;
  font-weight: 500;
}

.info-value code {
  font-size: 12px;
  background: var(--color-fill-2);
  padding: 2px 6px;
  border-radius: 4px;
}

.text-muted {
  color: var(--color-text-3);
  font-style: italic;
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  padding: 8px 0;
}

.sync-detail-popover {
  font-size: 13px;
  line-height: 1.6;
}

.sync-detail-popover p {
  margin: 2px 0;
}

@media (max-width: 768px) {
  .info-grid {
    grid-template-columns: 1fr;
  }

  .card-actions {
    flex-direction: column;
    justify-content: stretch;
  }

  .card-actions :deep(.arco-btn) {
    width: 100%;
  }
}
</style>
