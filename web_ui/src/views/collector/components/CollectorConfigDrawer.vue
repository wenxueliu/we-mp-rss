<template>
  <a-drawer
    :visible="visible"
    :title="`采集器配置 - ${source}`"
    :width="drawerWidth"
    @cancel="handleCancel"
    @ok="handleSave"
    :ok-loading="saving"
  >
    <a-form :model="form" layout="vertical">
      <a-form-item label="启用采集">
        <a-switch v-model="form.enabled" />
        <template #help>关闭后该采集器将不再按计划执行</template>
      </a-form-item>

      <a-form-item label="全量更新 Cron 表达式">
        <a-input
          v-model="form.fullSyncCron"
          placeholder="如: 0 3 * * * (每天凌晨3点)"
        />
        <template #help>为空表示不启用全量更新</template>
      </a-form-item>

      <a-form-item label="增量更新 Cron 表达式">
        <a-input
          v-model="form.incrementalSyncCron"
          placeholder="如: 0 */2 * * * (每2小时)"
        />
        <template #help>为空表示不启用增量更新</template>
      </a-form-item>
    </a-form>
  </a-drawer>
</template>

<script setup lang="ts">
import { reactive, ref, watch, computed } from "vue";
import { Message } from "@arco-design/web-vue";
import { listSchedules, createSchedule, updateSchedule } from "@/api/scheduler";

const props = withDefaults(
  defineProps<{
    visible: boolean;
    source: string;
  }>(),
  {
    visible: false,
    source: "",
  },
);

const emit = defineEmits<{
  "update:visible": [value: boolean];
  saved: [];
}>();

const saving = ref(false);
const loading = ref(false);

// 移动端 drawer 宽度自适应
const isMobile = ref(window.innerWidth < 480);
const drawerWidth = computed(() => (isMobile.value ? "100vw" : 420));

// 监听窗口大小变化
if (typeof window !== "undefined") {
  window.addEventListener("resize", () => {
    isMobile.value = window.innerWidth < 480;
  });
}

const form = reactive({
  enabled: true,
  fullSyncCron: "",
  incrementalSyncCron: "",
});

// 存储现有计划的 ID，用于更新而非创建
let fullScheduleId: number | null = null;
let incScheduleId: number | null = null;

const loadConfig = async () => {
  if (!props.source) return;
  loading.value = true;
  try {
    const schedules = await listSchedules();
    const sourceSchedules = schedules.filter(
      (s: any) => s.source === props.source,
    );

    // 重置
    fullScheduleId = null;
    incScheduleId = null;
    form.enabled = true;
    form.fullSyncCron = "";
    form.incrementalSyncCron = "";

    // 检查是否有任何 schedule 是启用的
    // form.enabled 应追踪"是否有至少一个 schedule 启用"
    let anyEnabled = false;
    for (const s of sourceSchedules) {
      if (s.sync_type === "full") {
        form.fullSyncCron = s.cron_expr || "";
        fullScheduleId = s.id;
      } else if (s.sync_type === "incremental") {
        form.incrementalSyncCron = s.cron_expr || "";
        incScheduleId = s.id;
      }
      if (s.enabled) {
        anyEnabled = true;
      }
    }
    // 只有当至少有一个 schedule 是启用的时候，form.enabled 才为 true
    form.enabled = anyEnabled;
  } catch (err: any) {
    Message.error(err || "加载配置失败");
  } finally {
    loading.value = false;
  }
};

watch(
  () => props.visible,
  (val) => {
    if (val) {
      loadConfig();
    }
  },
);

const handleCancel = () => {
  emit("update:visible", false);
};

const handleSave = async () => {
  saving.value = true;
  try {
    const baseParams = { source: props.source, enabled: form.enabled };

    // 保存全量计划
    if (form.fullSyncCron) {
      if (fullScheduleId) {
        await updateSchedule(fullScheduleId, {
          ...baseParams,
          sync_type: "full",
          cron_expr: form.fullSyncCron,
        });
      } else {
        const created = await createSchedule({
          ...baseParams,
          sync_type: "full",
          cron_expr: form.fullSyncCron,
        });
        fullScheduleId = (created as any).id;
      }
    } else if (fullScheduleId) {
      // cron 表达式清空 → 禁用该计划
      await updateSchedule(fullScheduleId, { enabled: false });
    }

    // 保存增量计划
    if (form.incrementalSyncCron) {
      if (incScheduleId) {
        await updateSchedule(incScheduleId, {
          ...baseParams,
          sync_type: "incremental",
          cron_expr: form.incrementalSyncCron,
        });
      } else {
        const created = await createSchedule({
          ...baseParams,
          sync_type: "incremental",
          cron_expr: form.incrementalSyncCron,
        });
        incScheduleId = (created as any).id;
      }
    } else if (incScheduleId) {
      await updateSchedule(incScheduleId, { enabled: false });
    }

    Message.success("配置已保存");
    emit("saved");
    emit("update:visible", false);
  } catch (err: any) {
    Message.error(err || "保存配置失败");
  } finally {
    saving.value = false;
  }
};
</script>
