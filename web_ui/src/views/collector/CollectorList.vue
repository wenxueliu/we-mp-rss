<template>
  <div class="collector-list-page">
    <!-- 页面标题 -->
    <div class="page-header">
      <div class="page-title-row">
        <h2 class="page-title"><icon-sync /> 采集管理</h2>
        <a-button type="outline" @click="refreshList" :loading="loading">
          <template #icon><icon-refresh /></template>
          刷新
        </a-button>
      </div>

      <!-- 状态统计 -->
      <div class="status-tabs">
        <a-space>
          <a-tag
            :color="activeFilter === 'all' ? 'blue' : 'gray'"
            style="cursor: pointer"
            @click="activeFilter = 'all'"
          >
            全部 ({{ stats.total }})
          </a-tag>
          <a-tag
            :color="activeFilter === 'running' ? 'blue' : 'gray'"
            style="cursor: pointer"
            @click="activeFilter = 'running'"
          >
            运行中 ({{ stats.running }})
          </a-tag>
          <a-tag
            :color="activeFilter === 'error' ? 'blue' : 'gray'"
            style="cursor: pointer"
            @click="activeFilter = 'error'"
          >
            异常 ({{ stats.error }})
          </a-tag>
        </a-space>
      </div>
    </div>

    <!-- 错误横幅 -->
    <a-alert
      v-if="error"
      type="error"
      :title="error"
      closable
      class="error-banner"
      @close="error = ''"
    >
      <template #action>
        <a-button size="small" @click="refreshList">重试</a-button>
      </template>
    </a-alert>

    <!-- 加载态 -->
    <div v-if="loading && !collectors.length" class="loading-skeleton">
      <a-skeleton :loading="true" :animation="true">
        <a-skeleton-line :rows="3" />
      </a-skeleton>
      <a-skeleton :loading="true" :animation="true" style="margin-top: 16px">
        <a-skeleton-line :rows="3" />
      </a-skeleton>
    </div>

    <!-- 空状态 -->
    <a-empty v-else-if="!hasCollectors" description="暂无采集器">
      <template #image>
        <icon-storage />
      </template>
      请先在配置中启用采集器
    </a-empty>

    <!-- 采集器列表 -->
    <div v-else class="collector-list">
      <collector-card
        v-for="(col, name) in filteredCollectors"
        :key="name"
        :collector="col"
        @sync="handleSync"
        @config="handleOpenConfig"
      />
    </div>

    <!-- 同步结果消息 -->
    <a-modal
      :visible="syncResultVisible"
      title="采集任务"
      :footer="true"
      @ok="closeSyncResult"
      @cancel="closeSyncResult"
    >
      <a-descriptions v-if="lastSyncResult" :column="1" bordered size="small">
        <a-descriptions-item label="数据源">
          {{ lastSyncResult.source }}
        </a-descriptions-item>
        <a-descriptions-item label="同步类型">
          {{ lastSyncResult.sync_type === "incremental" ? "增量" : "全量" }}
        </a-descriptions-item>
        <a-descriptions-item label="状态">
          <a-tag
            :color="
              lastSyncResult.status === 'completed'
                ? 'green'
                : lastSyncResult.status === 'failed'
                  ? 'red'
                  : 'blue'
            "
          >
            {{ statusLabel(lastSyncResult.status) }}
            <icon-loading v-if="taskPolling" style="margin-left: 4px" />
          </a-tag>
        </a-descriptions-item>
        <a-descriptions-item label="说明">
          {{ lastSyncResult.message }}
        </a-descriptions-item>
        <a-descriptions-item v-if="taskElapsedLabel" label="耗时">
          {{ taskElapsedLabel }}
        </a-descriptions-item>
      </a-descriptions>
      <a-alert
        v-if="collectorStalledWarning"
        type="warning"
        :title="collectorStalledWarning"
        style="margin-top: 12px"
        show-icon
      />
    </a-modal>

    <!-- 配置抽屉 -->
    <collector-config-drawer
      v-model:visible="configDrawerVisible"
      :source="configSource"
      @saved="handleConfigSaved"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onBeforeUnmount } from "vue";
import { Message } from "@arco-design/web-vue";
import {
  IconSync,
  IconRefresh,
  IconStorage,
  IconLoading,
} from "@arco-design/web-vue/es/icon";
import CollectorCard from "./components/CollectorCard.vue";
import CollectorConfigDrawer from "./components/CollectorConfigDrawer.vue";
import {
  listCollectors,
  triggerSync,
  getTask,
  type CollectorInfo,
  type TaskResult,
} from "@/api/collector";

const collectors = ref<Record<string, CollectorInfo>>({});
const loading = ref(false);
const error = ref("");
const activeFilter = ref<"all" | "running" | "error">("all");
const syncResultVisible = ref(false);
const lastSyncResult = ref<TaskResult | null>(null);
const configDrawerVisible = ref(false);
const configSource = ref("");

// 任务轮询状态
const taskPolling = ref(false);
const taskStartedAt = ref<number | null>(null);
const taskElapsedLabel = ref("");
const collectorStalledWarning = ref("");
let taskPollTimer: ReturnType<typeof setInterval> | null = null;
let elapsedTimer: ReturnType<typeof setInterval> | null = null;

// 配置：轮询间隔 + 卡死警告阈值
const POLL_INTERVAL_MS = 3000;
const STALL_WARN_THRESHOLD_MS = 45_000; // 45s 仍 pending 给提示
const MAX_POLL_DURATION_MS = 30 * 60_000; // 30 分钟兜底停止

const stats = computed(() => {
  const entries = Object.values(collectors.value);
  return {
    total: entries.length,
    running: entries.filter((c) => c.status === "running").length,
    error: entries.filter((c) => c.last_sync?.status === "ERROR").length,
  };
});

const filteredCollectors = computed(() => {
  const entries = Object.entries(collectors.value);
  switch (activeFilter.value) {
    case "running":
      return Object.fromEntries(
        entries.filter(([, c]) => c.status === "running"),
      );
    case "error":
      return Object.fromEntries(
        entries.filter(([, c]) => c.last_sync?.status === "ERROR"),
      );
    default:
      return collectors.value;
  }
});

const hasCollectors = computed(() => {
  return Object.keys(filteredCollectors.value).length > 0;
});

const fetchCollectors = async () => {
  loading.value = true;
  error.value = "";
  try {
    collectors.value = await listCollectors();
  } catch (err: any) {
    error.value = err || "加载采集器列表失败";
  } finally {
    loading.value = false;
  }
};

const refreshList = () => {
  fetchCollectors();
};

const statusLabel = (status: string): string => {
  switch (status) {
    case "pending": return "排队中";
    case "processing": return "采集中";
    case "completed": return "已完成";
    case "failed": return "失败";
    default: return status;
  }
};

const handleSync = async (source: string, syncType: "incremental" | "full") => {
  try {
    const result = await triggerSync(source, syncType);
    lastSyncResult.value = result;
    syncResultVisible.value = true;
    await fetchCollectors();
    // 启动任务状态轮询，让用户能看到 processing→completed/failed 的实时变化
    startTaskPolling(result);
  } catch (err: any) {
    Message.error(err || "触发同步失败");
    await fetchCollectors();
  }
};

const startTaskPolling = (initial: TaskResult) => {
  stopTaskPolling();
  if (!initial.task_id) return;
  taskPolling.value = true;
  taskStartedAt.value = Date.now();
  taskElapsedLabel.value = "0s";
  collectorStalledWarning.value = "";

  // 每秒更新耗时显示
  elapsedTimer = setInterval(() => {
    if (taskStartedAt.value == null) return;
    const elapsedMs = Date.now() - taskStartedAt.value;
    taskElapsedLabel.value = formatElapsed(elapsedMs);
    // 长时间 pending → 提示 collector 进程可能没启动
    if (
      lastSyncResult.value &&
      lastSyncResult.value.status === "pending" &&
      elapsedMs > STALL_WARN_THRESHOLD_MS &&
      !collectorStalledWarning.value
    ) {
      collectorStalledWarning.value =
        "任务已排队 " +
        Math.floor(elapsedMs / 1000) +
        " 秒仍未开始处理，采集器进程可能未运行。" +
        "请检查宿主机是否启动了 `python3 main.py collector` 进程。";
    }
  }, 1000);

  // 任务状态轮询
  taskPollTimer = setInterval(async () => {
    if (taskStartedAt.value == null) {
      stopTaskPolling();
      return;
    }
    const elapsedMs = Date.now() - taskStartedAt.value;
    if (elapsedMs > MAX_POLL_DURATION_MS) {
      // 30 分钟兜底停止，避免无限轮询
      stopTaskPolling();
      return;
    }
    try {
      const task = await getTask(initial.task_id);
      if (!lastSyncResult.value) return;
      // 同步状态与说明
      lastSyncResult.value = {
        ...lastSyncResult.value,
        status: task.status,
        message:
          task.error_message ||
          (task.status === "completed"
            ? "采集任务已完成"
            : task.status === "processing"
              ? "采集器正在处理任务……"
              : task.status === "pending"
                ? "采集任务已加入队列，等待采集器进程拉取"
                : task.status === "failed"
                  ? "采集失败"
                  : lastSyncResult.value.message),
      };
      // 完成/失败 → 停止轮询，刷新列表
      if (task.status === "completed" || task.status === "failed") {
        stopTaskPolling();
        await fetchCollectors();
      }
    } catch (err) {
      // 单次失败容忍，下次再试
    }
  }, POLL_INTERVAL_MS);
};

const stopTaskPolling = () => {
  taskPolling.value = false;
  if (taskPollTimer) {
    clearInterval(taskPollTimer);
    taskPollTimer = null;
  }
  if (elapsedTimer) {
    clearInterval(elapsedTimer);
    elapsedTimer = null;
  }
};

const closeSyncResult = () => {
  syncResultVisible.value = false;
  stopTaskPolling();
  taskStartedAt.value = null;
  taskElapsedLabel.value = "";
  collectorStalledWarning.value = "";
};

const formatElapsed = (ms: number): string => {
  const totalSec = Math.floor(ms / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const m = Math.floor(totalSec / 60);
  const s = totalSec % 60;
  return `${m}m ${s}s`;
};

const handleOpenConfig = (source: string) => {
  configSource.value = source;
  configDrawerVisible.value = true;
};

const handleConfigSaved = () => {
  fetchCollectors();
};

onMounted(() => {
  fetchCollectors();
});

onBeforeUnmount(() => {
  stopTaskPolling();
});
</script>

<style scoped>
.collector-list-page {
  max-width: 960px;
  margin: 0 auto;
  padding: 24px;
}

.page-header {
  margin-bottom: 24px;
}

.page-title-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
}

.page-title {
  font-size: 24px;
  font-weight: 600;
  margin: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.status-tabs {
  margin-bottom: 8px;
}

.error-banner {
  margin-bottom: 16px;
}

.loading-skeleton {
  padding: 16px 0;
}

.collector-list {
  display: flex;
  flex-direction: column;
  gap: 0;
}
</style>
