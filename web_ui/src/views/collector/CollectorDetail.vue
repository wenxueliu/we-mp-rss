<template>
  <div class="collector-detail-page">
    <!-- 返回按钮 -->
    <div class="back-row">
      <a-button type="text" @click="goBack">
        <template #icon><icon-left /></template>
        返回采集列表
      </a-button>
    </div>

    <!-- 加载中 -->
    <a-skeleton v-if="loading" :loading="true" :animation="true">
      <a-skeleton-line :rows="5" />
    </a-skeleton>

    <!-- 错误态 -->
    <a-alert v-else-if="error" type="error" :title="error" closable>
      <template #action>
        <a-button size="small" @click="fetchDetail">重试</a-button>
      </template>
    </a-alert>

    <template v-else>
      <!-- 采集器概要 -->
      <a-card class="overview-card" :bordered="true">
        <template #title>
          <div class="overview-title">
            <span class="collector-icon">📡</span>
            <span class="collector-name">{{ source }}</span>
            <collector-status-badge
              v-if="statusInfo"
              :status="statusInfo.status"
            />
          </div>
        </template>
        <div class="overview-grid">
          <div class="overview-item">
            <span class="overview-label">数据源</span>
            <span class="overview-value">{{ sourceLabel }}</span>
          </div>
          <div class="overview-item">
            <span class="overview-label">全量同步</span>
            <span class="overview-value">
              <code v-if="statusInfo?.full_sync_cron">{{
                statusInfo.full_sync_cron
              }}</code>
              <span v-else class="text-muted">未配置</span>
            </span>
          </div>
          <div class="overview-item">
            <span class="overview-label">增量同步</span>
            <span class="overview-value">
              <code v-if="statusInfo?.incremental_sync_cron">{{
                statusInfo.incremental_sync_cron
              }}</code>
              <span v-else class="text-muted">未配置</span>
            </span>
          </div>
          <div class="overview-item">
            <span class="overview-label">最后同步</span>
            <span class="overview-value">
              {{ lastSyncTime }}
            </span>
          </div>
        </div>
        <div class="overview-actions">
          <a-button
            type="primary"
            size="small"
            :disabled="statusInfo?.status === 'running'"
            :loading="syncing"
            @click="handleSync('incremental')"
          >
            <template #icon><icon-thunderbolt /></template>
            手动采集
          </a-button>
          <a-button
            size="small"
            :disabled="statusInfo?.status === 'running'"
            :loading="syncing"
            @click="handleSync('incremental')"
          >
            <template #icon><icon-thunderbolt /></template>
            增量采集
          </a-button>
          <a-button
            size="small"
            :disabled="statusInfo?.status === 'running'"
            :loading="syncing"
            @click="handleSync('full')"
          >
            <template #icon><icon-thunderbolt /></template>
            全量采集
          </a-button>
        </div>
      </a-card>

      <!-- 元数据表 -->
      <a-card class="metadata-card" :bordered="true" style="margin-top: 16px">
        <template #title>
          <div class="metadata-title">
            <span>采集记录</span>
            <a-button size="mini" @click="fetchMetadata">
              <template #icon><icon-refresh /></template>
            </a-button>
          </div>
        </template>

        <a-empty
          v-if="!metadataLoading && !metadata.length"
          description="暂无采集记录"
        />

        <a-table
          v-else
          :data="metadata"
          :columns="columns"
          :pagination="{
            total: metadata.length,
            current: 1,
            pageSize: 20,
            showTotal: true,
          }"
          :loading="metadataLoading"
          size="small"
          :bordered="false"
        >
          <template #sync_type="{ record }">
            <a-tag
              :color="record.sync_type === 'incremental' ? 'blue' : 'purple'"
              size="small"
            >
              {{ record.sync_type === "incremental" ? "增量" : "全量" }}
            </a-tag>
          </template>

          <template #last_status="{ record }">
            <a-tag :color="statusTagColor(record.last_status)" size="small">
              {{ record.last_status }}
            </a-tag>
          </template>

          <template #error_message="{ record }">
            <span v-if="record.error_message" class="error-text">
              {{ record.error_message }}
            </span>
            <span v-else class="text-muted">—</span>
          </template>

          <template #started_at="{ record }">
            {{ formatDateTime(record.started_at) }}
          </template>
        </a-table>
      </a-card>

      <!-- 手动采集任务列表 -->
      <a-card class="metadata-card" :bordered="true" style="margin-top: 16px">
        <template #title>
          <div class="metadata-title">
            <span>手动采集任务</span>
            <a-button size="mini" @click="fetchTasks">
              <template #icon><icon-refresh /></template>
            </a-button>
          </div>
        </template>

        <a-empty
          v-if="!tasksLoading && !tasks.length"
          description="暂无手动采集任务"
        />

        <a-table
          v-else
          :data="tasks"
          :columns="taskColumns"
          :loading="tasksLoading"
          size="small"
          :bordered="false"
          :pagination="false"
        >
          <template #sync_type="{ record }">
            <a-tag
              :color="record.sync_type === 'incremental' ? 'blue' : 'purple'"
              size="small"
            >
              {{ record.sync_type === "incremental" ? "增量" : "全量" }}
            </a-tag>
          </template>

          <template #status="{ record }">
            <a-tag :color="taskStatusColor(record.status)" size="small">
              {{ taskStatusLabel(record.status) }}
            </a-tag>
          </template>

          <template #created_at="{ record }">
            {{ formatDateTime(record.created_at) }}
          </template>
        </a-table>
      </a-card>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import { Message } from "@arco-design/web-vue";
import {
  IconLeft,
  IconThunderbolt,
  IconRefresh,
} from "@arco-design/web-vue/es/icon";
import CollectorStatusBadge from "./components/CollectorStatusBadge.vue";
import {
  getCollectorStatus,
  queryMetadata,
  triggerSync,
  listTasks,
  type CollectorStatus,
  type SyncMetadata,
  type CollectorTaskItem,
} from "@/api/collector";

const route = useRoute();
const router = useRouter();
const source = computed(() => route.params.source as string);

const statusInfo = ref<CollectorStatus | null>(null);
const metadata = ref<SyncMetadata[]>([]);
const tasks = ref<CollectorTaskItem[]>([]);
const loading = ref(true);
const metadataLoading = ref(false);
const tasksLoading = ref(false);
const syncing = ref(false);
const error = ref("");

const columns = [
  { title: "时间", slotName: "started_at", width: 160 },
  { title: "模式", slotName: "sync_type", width: 80 },
  { title: "状态", slotName: "last_status", width: 110 },
  { title: "获取数", dataIndex: "items_fetched", width: 80 },
  { title: "累计数", dataIndex: "items_total", width: 80 },
  { title: "错误信息", slotName: "error_message", ellipsis: true },
];

const taskColumns = [
  { title: "创建时间", slotName: "created_at", width: 160 },
  { title: "模式", slotName: "sync_type", width: 80 },
  { title: "状态", slotName: "status", width: 100 },
];

const sourceLabel = computed(() => {
  switch (source.value) {
    case "zhihu":
      return "知乎";
    case "wx":
      return "微信公众号";
    default:
      return source.value;
  }
});

const lastSyncTime = computed(() => {
  if (!statusInfo.value?.last_sync?.synced_at) return "暂无";
  return formatDateTime(statusInfo.value.last_sync.synced_at);
});

const fetchDetail = async () => {
  loading.value = true;
  error.value = "";
  try {
    statusInfo.value = await getCollectorStatus(source.value);
  } catch (err: any) {
    error.value = err || "加载采集器状态失败";
  } finally {
    loading.value = false;
  }
};

const fetchMetadata = async () => {
  metadataLoading.value = true;
  try {
    metadata.value = await queryMetadata(source.value, 20);
  } catch (err: any) {
    Message.error(err || "加载采集记录失败");
  } finally {
    metadataLoading.value = false;
  }
};

const fetchTasks = async () => {
  tasksLoading.value = true;
  try {
    tasks.value = await listTasks(source.value, 10);
  } catch (err: any) {
    // 静默失败，不影响主流程
  } finally {
    tasksLoading.value = false;
  }
};

const handleSync = async (syncType: "incremental" | "full") => {
  syncing.value = true;
  try {
    const result = await triggerSync(source.value, syncType);
    Message.success(`采集任务已加入队列（任务 #${result.task_id}），采集器将在下次轮询时执行`);
    await fetchTasks();
  } catch (err: any) {
    Message.error(err || "触发同步失败");
  } finally {
    syncing.value = false;
  }
};

const statusTagColor = (status: string): string => {
  switch (status) {
    case "SUCCESS":
      return "green";
    case "DUPLICATE":
      return "orange";
    case "NO_MORE":
      return "gray";
    case "ERROR":
      return "red";
    default:
      return "gray";
  }
};

const goBack = () => {
  router.push("/collectors");
};

const taskStatusColor = (status: string): string => {
  switch (status) {
    case "pending": return "blue";
    case "processing": return "orange";
    case "completed": return "green";
    case "failed": return "red";
    default: return "gray";
  }
};

const taskStatusLabel = (status: string): string => {
  switch (status) {
    case "pending": return "排队中";
    case "processing": return "采集中";
    case "completed": return "已完成";
    case "failed": return "失败";
    default: return status;
  }
};

const formatDateTime = (timeStr: string | undefined | null): string => {
  if (!timeStr) return "—";
  try {
    const d = new Date(timeStr);
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  } catch {
    return timeStr;
  }
};

onMounted(() => {
  fetchDetail();
  fetchMetadata();
  fetchTasks();
});
</script>

<style scoped>
.collector-detail-page {
  max-width: 960px;
  margin: 0 auto;
  padding: 24px;
}

.back-row {
  margin-bottom: 16px;
}

.overview-card {
  border-radius: 12px;
}

.overview-title {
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

.overview-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 16px;
  margin: 8px 0;
}

.overview-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.overview-label {
  font-size: 12px;
  color: var(--color-text-3);
}

.overview-value {
  font-size: 14px;
  font-weight: 500;
}

.overview-value code {
  font-size: 12px;
  background: var(--color-fill-2);
  padding: 2px 6px;
  border-radius: 4px;
}

.overview-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--color-border-2);
}

.text-muted {
  color: var(--color-text-3);
  font-style: italic;
}

.error-text {
  color: var(--color-danger);
  font-size: 12px;
}

.metadata-card {
  border-radius: 12px;
}

.metadata-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 768px) {
  .overview-grid {
    grid-template-columns: repeat(2, 1fr);
  }

  .overview-actions {
    flex-direction: column;
  }

  .overview-actions :deep(.arco-btn) {
    width: 100%;
  }
}
</style>
