<template>
  <div class="schedule-list-page">
    <div class="page-header">
      <div class="page-title-row">
        <h2 class="page-title"><icon-sync /> 采集计划管理</h2>
        <a-space>
          <a-button type="outline" @click="refreshList" :loading="loading">
            <template #icon><icon-refresh /></template>
            刷新
          </a-button>
          <a-button type="primary" @click="handleAdd">
            <template #icon><icon-plus /></template>
            新建计划
          </a-button>
        </a-space>
      </div>
    </div>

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

    <a-table
      :loading="loading"
      :data="schedules"
      :pagination="{ pageSize: 20 }"
      row-key="id"
      :bordered="false"
      :hoverable="true"
    >
      <template #columns>
        <a-table-column title="ID" data-index="id" :width="64" />
        <a-table-column title="采集源" data-index="source" :width="120" />
        <a-table-column title="同步类型" :width="120">
          <template #cell="{ record }">
            <a-tag :color="record.sync_type === 'incremental' ? 'blue' : 'purple'">
              {{ record.sync_type === 'incremental' ? '增量' : '全量' }}
            </a-tag>
          </template>
        </a-table-column>
        <a-table-column title="Cron 表达式" data-index="cron_expr" :width="160" />
        <a-table-column title="状态" :width="100">
          <template #cell="{ record }">
            <a-switch
              :model-value="record.enabled"
              @change="(val: boolean) => handleToggle(record, val)"
              type="round"
            />
          </template>
        </a-table-column>
        <a-table-column title="上次运行" :width="180">
          <template #cell="{ record }">
            {{ record.last_run_at ? formatTime(record.last_run_at) : '从未运行' }}
          </template>
        </a-table-column>
        <a-table-column title="创建时间" :width="180">
          <template #cell="{ record }">
            {{ formatTime(record.created_at) }}
          </template>
        </a-table-column>
        <a-table-column title="操作" :width="180" :fixed-right="true">
          <template #cell="{ record }">
            <a-button type="text" size="small" @click="handleEdit(record)">
              编辑
            </a-button>
            <a-popconfirm
              content="确定删除此采集计划？"
              @ok="handleDelete(record)"
            >
              <a-button type="text" size="small" status="danger">删除</a-button>
            </a-popconfirm>
          </template>
        </a-table-column>
      </template>
    </a-table>

    <!-- 创建/编辑 对话框 -->
    <a-modal
      :visible="formVisible"
      :title="editingSchedule ? '编辑采集计划' : '新建采集计划'"
      :ok-loading="saving"
      @ok="handleSave"
      @cancel="handleCancel"
    >
      <a-form :model="formData" :style="{ maxWidth: '480px' }">
        <a-form-item
          field="source"
          label="采集源"
          :rules="[{ required: true, message: '请选择采集源' }]"
        >
          <a-select v-model="formData.source" placeholder="选择采集源">
            <a-option value="zhihu">知乎</a-option>
            <a-option value="twitter">Twitter</a-option>
            <a-option value="hackernews">HackerNews</a-option>
            <a-option value="wx">微信</a-option>
            <a-option value="bilibili">B站</a-option>
          </a-select>
        </a-form-item>
        <a-form-item
          field="sync_type"
          label="同步类型"
          :rules="[{ required: true, message: '请选择同步类型' }]"
        >
          <a-radio-group v-model="formData.sync_type" type="button">
            <a-radio value="incremental">增量</a-radio>
            <a-radio value="full">全量</a-radio>
          </a-radio-group>
        </a-form-item>
        <a-form-item
          field="cron_expr"
          label="Cron 表达式"
          :rules="[
            { required: true, message: '请输入 cron 表达式' },
            { match: /^(\S+\s+){4}\S+$/, message: '需要 5 字段格式' },
          ]"
        >
          <a-input
            v-model="formData.cron_expr"
            placeholder="如 */30 * * * *"
          />
        </a-form-item>
        <a-form-item field="enabled" label="启用">
          <a-switch v-model="formData.enabled" />
        </a-form-item>
      </a-form>
    </a-modal>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from "vue";
import { Message } from "@arco-design/web-vue";
import { IconSync, IconRefresh, IconPlus } from "@arco-design/web-vue/es/icon";
import {
  listSchedules,
  createSchedule,
  updateSchedule,
  deleteSchedule,
  type CollectorSchedule,
} from "@/api/scheduler";

const loading = ref(false);
const saving = ref(false);
const error = ref("");
const schedules = ref<CollectorSchedule[]>([]);
const formVisible = ref(false);
const editingSchedule = ref<CollectorSchedule | null>(null);

const formData = reactive({
  source: "zhihu",
  sync_type: "incremental",
  cron_expr: "*/30 * * * *",
  enabled: true,
});

const formatTime = (iso: string) => {
  const d = new Date(iso);
  return d.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
};

const fetchSchedules = async () => {
  loading.value = true;
  error.value = "";
  try {
    schedules.value = await listSchedules();
  } catch (err: any) {
    error.value = err?.message || "加载采集计划失败";
  } finally {
    loading.value = false;
  }
};

const refreshList = () => {
  fetchSchedules();
};

const handleAdd = () => {
  editingSchedule.value = null;
  formData.source = "zhihu";
  formData.sync_type = "incremental";
  formData.cron_expr = "*/30 * * * *";
  formData.enabled = true;
  formVisible.value = true;
};

const handleEdit = (schedule: CollectorSchedule) => {
  editingSchedule.value = schedule;
  formData.source = schedule.source;
  formData.sync_type = schedule.sync_type;
  formData.cron_expr = schedule.cron_expr;
  formData.enabled = schedule.enabled;
  formVisible.value = true;
};

const handleSave = async () => {
  saving.value = true;
  try {
    if (editingSchedule.value) {
      await updateSchedule(editingSchedule.value.id, {
        source: formData.source,
        sync_type: formData.sync_type,
        cron_expr: formData.cron_expr,
        enabled: formData.enabled,
      });
      Message.success("计划已更新");
    } else {
      await createSchedule({
        source: formData.source,
        sync_type: formData.sync_type,
        cron_expr: formData.cron_expr,
        enabled: formData.enabled,
      });
      Message.success("计划已创建");
    }
    formVisible.value = false;
    await fetchSchedules();
  } catch (err: any) {
    Message.error(err?.message || "保存失败");
  } finally {
    saving.value = false;
  }
};

const handleCancel = () => {
  formVisible.value = false;
};

const handleToggle = async (schedule: CollectorSchedule, enabled: boolean) => {
  try {
    await updateSchedule(schedule.id, { enabled });
    Message.success(enabled ? "已启用" : "已禁用");
    await fetchSchedules();
  } catch (err: any) {
    Message.error(err?.message || "切换状态失败");
  }
};

const handleDelete = async (schedule: CollectorSchedule) => {
  try {
    await deleteSchedule(schedule.id);
    Message.success("计划已删除");
    await fetchSchedules();
  } catch (err: any) {
    Message.error(err?.message || "删除失败");
  }
};

onMounted(() => {
  fetchSchedules();
});
</script>

<style scoped>
.schedule-list-page {
  max-width: 1200px;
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

.error-banner {
  margin-bottom: 16px;
}
</style>
