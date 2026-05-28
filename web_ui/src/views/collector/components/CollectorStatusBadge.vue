<template>
  <a-tag :color="tagColor" size="small">
    <template #icon>
      <component :is="statusIcon" />
    </template>
    {{ displayText }}
  </a-tag>
</template>

<script setup lang="ts">
import { computed } from "vue";
import {
  IconCheckCircle,
  IconLoading,
  IconCloseCircle,
  IconMinusCircle,
} from "@arco-design/web-vue/es/icon";

const props = withDefaults(
  defineProps<{
    status: "idle" | "running" | "error" | "pending" | string;
    syncType?: "incremental" | "full" | string;
  }>(),
  {
    syncType: "",
  },
);

const statusIcon = computed(() => {
  switch (props.status) {
    case "idle":
      return IconCheckCircle;
    case "running":
      return IconLoading;
    case "error":
      return IconCloseCircle;
    default:
      return IconMinusCircle;
  }
});

const tagColor = computed(() => {
  switch (props.status) {
    case "idle":
      return "green";
    case "running":
      return "blue";
    case "error":
      return "red";
    default:
      return "gray";
  }
});

const displayText = computed(() => {
  switch (props.status) {
    case "idle":
      return "IDLE";
    case "running":
      return "RUNNING";
    case "error":
      return "ERROR";
    default:
      return props.status.toUpperCase();
  }
});
</script>
