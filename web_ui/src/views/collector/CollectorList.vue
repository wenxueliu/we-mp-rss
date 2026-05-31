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
      title="同步结果"
      :footer="true"
      @ok="syncResultVisible = false"
      @cancel="syncResultVisible = false"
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
              lastSyncResult.status === 'SUCCESS'
                ? 'green'
                : lastSyncResult.status === 'ERROR'
                  ? 'red'
                  : 'orange'
            "
          >
            {{ lastSyncResult.status }}
          </a-tag>
        </a-descriptions-item>
        <a-descriptions-item label="获取数量">
          {{ lastSyncResult.items_fetched }}
        </a-descriptions-item>
        <a-descriptions-item
          v-if="lastSyncResult.error_message"
          label="错误信息"
        >
          {{ lastSyncResult.error_message }}
        </a-descriptions-item>
      </a-descriptions>
    </a-modal>

    <!-- 配置抽屉 -->
    <collector-config-drawer
      v-model:visible="configDrawerVisible"
      :source="configSource"
      @save="handleSaveConfig"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from "vue";
import { Message } from "@arco-design/web-vue";
import {
  IconSync,
  IconRefresh,
  IconStorage,
} from "@arco-design/web-vue/es/icon";
import CollectorCard from "./components/CollectorCard.vue";
import CollectorConfigDrawer from "./components/CollectorConfigDrawer.vue";
import {
  listCollectors,
  triggerSync,
  type CollectorInfo,
  type SyncResult,
} from "@/api/collector";

const collectors = ref<Record<string, CollectorInfo>>({});
const loading = ref(false);
const error = ref("");
const activeFilter = ref<"all" | "running" | "error">("all");
const syncResultVisible = ref(false);
const lastSyncResult = ref<SyncResult | null>(null);
const configDrawerVisible = ref(false);
const configSource = ref("");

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

const handleSync = async (source: string, syncType: "incremental" | "full") => {
  try {
    const result = await triggerSync(source, syncType);
    lastSyncResult.value = result;
    syncResultVisible.value = true;
    // Refresh list to update status
    await fetchCollectors();
  } catch (err: any) {
    Message.error(err || "触发同步失败");
    await fetchCollectors();
  }
};

const handleOpenConfig = (source: string) => {
  configSource.value = source;
  configDrawerVisible.value = true;
};

const handleSaveConfig = (source: string, config: Record<string, any>) => {
  Message.success(`采集器 ${source} 配置已保存`);
};

onMounted(() => {
  fetchCollectors();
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
