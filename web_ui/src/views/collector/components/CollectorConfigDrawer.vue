<template>
  <a-drawer
    :visible="visible"
    :title="`采集器配置 - ${source}`"
    :width="420"
    @cancel="handleCancel"
    @ok="handleSave"
    :ok-loading="saving"
  >
    <a-form :model="form" layout="vertical">
      <a-form-item label="启用采集器">
        <a-switch v-model="form.enabled" />
      </a-form-item>

      <a-form-item label="全量更新 Cron 表达式">
        <a-input
          v-model="form.fullSyncCron"
          placeholder="如: 0 3 * * 0 (每周日3点)"
        />
        <template #help> 为空表示不启用全量更新 </template>
      </a-form-item>

      <a-form-item label="增量更新 Cron 表达式">
        <a-input
          v-model="form.incrementalSyncCron"
          placeholder="如: */30 * * * * (每30分钟)"
        />
        <template #help> 为空表示不启用增量更新 </template>
      </a-form-item>

      <a-form-item label="每页采集数量">
        <a-input-number
          v-model="form.maxPerPage"
          :min="5"
          :max="50"
          :default-value="20"
        />
      </a-form-item>

      <a-form-item label="最大采集页数">
        <a-input-number
          v-model="form.maxPages"
          :min="1"
          :max="100"
          :default-value="10"
        />
      </a-form-item>
    </a-form>
  </a-drawer>
</template>

<script setup lang="ts">
import { reactive, ref, watch } from "vue";
import { Message } from "@arco-design/web-vue";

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
  save: [source: string, config: Record<string, any>];
}>();

const saving = ref(false);

const form = reactive({
  enabled: true,
  fullSyncCron: "",
  incrementalSyncCron: "",
  maxPerPage: 20,
  maxPages: 10,
});

watch(
  () => props.visible,
  (val) => {
    if (val) {
      // Reset to defaults when opened
      form.enabled = true;
      form.fullSyncCron = "";
      form.incrementalSyncCron = "";
      form.maxPerPage = 20;
      form.maxPages = 10;
    }
  },
);

const handleCancel = () => {
  emit("update:visible", false);
};

const handleSave = async () => {
  saving.value = true;
  try {
    emit("save", props.source, { ...form });
    Message.success("配置已保存");
    emit("update:visible", false);
  } catch (err) {
    Message.error("保存失败");
  } finally {
    saving.value = false;
  }
};
</script>
