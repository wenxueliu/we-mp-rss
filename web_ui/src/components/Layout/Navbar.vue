<template>
  <a-layout-header class="navbar">
    <div class="navbar-container">
      <!-- Hamburger button for mobile -->
      <button class="hamburger-btn" @click="drawerVisible = true" v-show="isMobile">
        <icon-menu />
      </button>
      <!-- Desktop horizontal menu -->
      <a-menu
        mode="horizontal"
        :selected-keys="selectedKeys"
        @menu-item-click="handleMenuClick"
        class="navbar-menu"
        v-if="!isMobile"
      >
        <a-menu-item key="/" class="nav-item">
          <template #icon>
            <icon-home />
          </template>
          <span class="nav-text">订阅管理</span>
        </a-menu-item>
        <a-menu-item key="/recommend" class="nav-item">
          <template #icon>
            <icon-thumb-up />
          </template>
          <span class="nav-text">推荐内容</span>
        </a-menu-item>
        <a-menu-item key="/interaction-history" class="nav-item">
          <template #icon>
            <icon-history />
          </template>
          <span class="nav-text">交互历史</span>
        </a-menu-item>
        <a-menu-item key="/sources" class="nav-item">
          <template #icon>
            <icon-link />
          </template>
          <span class="nav-text">内容源</span>
        </a-menu-item>
        <a-menu-item key="/collectors" class="nav-item">
          <template #icon>
            <icon-sync />
          </template>
          <span class="nav-text">采集管理</span>
        </a-menu-item>
        <a-menu-item key="/wechat-status" class="nav-item">
          <template #icon>
            <icon-wechat />
          </template>
          <span class="nav-text">授权管理</span>
        </a-menu-item>
        <a-menu-item key="/export/records" class="nav-item">
          <template #icon>
            <icon-export />
          </template>
          <span class="nav-text">导出记录</span>
        </a-menu-item>
        <a-menu-item key="/tags" class="nav-item">
          <template #icon>
            <icon-tag />
          </template>
          <span class="nav-text">标签管理</span>
        </a-menu-item>
        <a-menu-item key="/message-tasks" class="nav-item">
          <template #icon>
            <icon-notification />
          </template>
          <span class="nav-text">消息任务</span>
        </a-menu-item>
        <a-menu-item key="/filter-rules" class="nav-item">
          <template #icon>
            <icon-filter />
          </template>
          <span class="nav-text">过滤规则</span>
        </a-menu-item>
        <a-menu-item key="/task-queue" class="nav-item">
          <template #icon>
            <icon-list />
          </template>
          <span class="nav-text">任务队列</span>
        </a-menu-item>
        <a-menu-item key="/cascade/feed-status" class="nav-item">
          <template #icon>
            <icon-storage />
          </template>
          <span class="nav-text">公众号状态</span>
        </a-menu-item>
        <a-menu-item key="/cascade" class="nav-item">
          <template #icon>
            <icon-share-external />
          </template>
          <span class="nav-text">级联管理</span>
        </a-menu-item>
        <a-menu-item key="/access-keys" class="nav-item">
          <template #icon>
            <icon-lock />
          </template>
          <span class="nav-text">Access Key</span>
        </a-menu-item>
        <a-menu-item key="/env-exception" class="nav-item">
          <template #icon>
            <icon-exclamation-circle />
          </template>
          <span class="nav-text">异常统计</span>
        </a-menu-item>
        <a-menu-item key="/configs" class="nav-item">
          <template #icon>
            <icon-settings />
          </template>
          <span class="nav-text">配置信息</span>
        </a-menu-item>
        <a-menu-item key="/sys-info" class="nav-item">
          <template #icon>
            <icon-info-circle />
          </template>
          <span class="nav-text">系统信息</span>
        </a-menu-item>
      </a-menu>
      <!-- Mobile drawer navigation -->
      <a-drawer
        :visible="drawerVisible"
        placement="left"
        :width="280"
        :footer="false"
        @ok="drawerVisible = false"
        @cancel="drawerVisible = false"
        :mask-style="{ background: 'rgba(0,0,0,0.4)' }"
        :body-style="{ padding: '12px 0' }"
      >
        <a-menu
          mode="vertical"
          :selected-keys="selectedKeys"
          @menu-item-click="handleMobileMenuClick"
        >
          <a-menu-item key="/">
            <template #icon><icon-home /></template>
            订阅管理
          </a-menu-item>
          <a-menu-item key="/recommend">
            <template #icon><icon-thumb-up /></template>
            推荐内容
          </a-menu-item>
          <a-menu-item key="/interaction-history">
            <template #icon><icon-history /></template>
            交互历史
          </a-menu-item>
          <a-menu-item key="/sources">
            <template #icon><icon-link /></template>
            内容源
          </a-menu-item>
          <a-menu-item key="/collectors">
            <template #icon><icon-sync /></template>
            采集管理
          </a-menu-item>
          <a-menu-item key="/wechat-status">
            <template #icon><icon-wechat /></template>
            授权管理
          </a-menu-item>
          <a-menu-item key="/export/records">
            <template #icon><icon-export /></template>
            导出记录
          </a-menu-item>
          <a-menu-item key="/tags">
            <template #icon><icon-tag /></template>
            标签管理
          </a-menu-item>
          <a-menu-item key="/message-tasks">
            <template #icon><icon-notification /></template>
            消息任务
          </a-menu-item>
          <a-menu-item key="/filter-rules">
            <template #icon><icon-filter /></template>
            过滤规则
          </a-menu-item>
          <a-menu-item key="/task-queue">
            <template #icon><icon-list /></template>
            任务队列
          </a-menu-item>
          <a-menu-item key="/cascade/feed-status">
            <template #icon><icon-storage /></template>
            公众号状态
          </a-menu-item>
          <a-menu-item key="/cascade">
            <template #icon><icon-share-external /></template>
            级联管理
          </a-menu-item>
          <a-menu-item key="/access-keys">
            <template #icon><icon-lock /></template>
            Access Key
          </a-menu-item>
          <a-menu-item key="/env-exception">
            <template #icon><icon-exclamation-circle /></template>
            异常统计
          </a-menu-item>
          <a-menu-item key="/configs">
            <template #icon><icon-settings /></template>
            配置信息
          </a-menu-item>
          <a-menu-item key="/sys-info">
            <template #icon><icon-info-circle /></template>
            系统信息
          </a-menu-item>
        </a-menu>
      </a-drawer>
    </div>
  </a-layout-header>
</template>

<script setup lang="ts">
import { ref, watchEffect, onMounted, onBeforeUnmount } from "vue";
import { useRouter, useRoute } from "vue-router";

const router = useRouter();
const route = useRoute();
const selectedKeys = ref<string[]>(["/"]);
const drawerVisible = ref(false);
const isMobile = ref(window.innerWidth < 768);

const checkMobile = () => {
  isMobile.value = window.innerWidth < 768;
};

watchEffect(() => {
  selectedKeys.value = [route.path];
});

const handleMenuClick = (key: string) => {
  if (route.path === key) return;
  router.push(key).catch((err) => {
    if (!err.message?.includes("Avoided redundant navigation")) {
      // 静默处理路由导航错误
    }
  });
};

const handleMobileMenuClick = (key: string) => {
  drawerVisible.value = false;
  handleMenuClick(key);
};

onMounted(() => {
  window.addEventListener("resize", checkMobile);
});

onBeforeUnmount(() => {
  window.removeEventListener("resize", checkMobile);
});
</script>

<style scoped>
.navbar {
  background: var(--pure-white) !important;
  border-bottom: 1px solid var(--border-lavender);
  padding: 0 !important;
  height: auto !important;
  line-height: normal;
}

.navbar-container {
  max-width: 1200px;
  margin: 0 auto;
  padding: 0 24px;
  display: flex;
  align-items: center;
}

.navbar-menu {
  background: transparent !important;
  border-bottom: none !important;
}

/* Expo-style menu items */
:deep(.arco-menu-item) {
  color: var(--slate-gray) !important;
  font-weight: 500;
  border-radius: var(--radius-pill) !important;
  padding: 8px 16px !important;
  margin: 8px 4px !important;
  transition: all 0.2s ease !important;
}

:deep(.arco-menu-item:hover) {
  color: var(--near-black) !important;
  background: var(--cloud-gray) !important;
}

:deep(.arco-menu-item.arco-menu-selected) {
  color: var(--expo-black) !important;
  background: var(--cloud-gray) !important;
  font-weight: 600;
}

:deep(.arco-menu-item .arco-icon) {
  color: var(--slate-gray) !important;
  transition: color 0.2s ease !important;
}

:deep(.arco-menu-item:hover .arco-icon) {
  color: var(--near-black) !important;
}

:deep(.arco-menu-item.arco-menu-selected .arco-icon) {
  color: var(--expo-black) !important;
}

.nav-text {
  font-size: 14px;
}

/* Hamburger button for mobile */
.hamburger-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border: none;
  background: transparent;
  color: var(--slate-gray);
  font-size: 20px;
  cursor: pointer;
  border-radius: var(--radius-pill);
  transition: all 0.2s ease;
}

.hamburger-btn:hover {
  background: var(--cloud-gray);
  color: var(--near-black);
}

/* Mobile drawer menu items */
:deep(.arco-drawer) .arco-menu-item {
  height: 44px;
  line-height: 44px;
  font-size: 14px;
}

/* Responsive: hide text on smaller screens, show icons */
@media (max-width: 1024px) {
  :deep(.arco-menu-item) {
    padding: 8px 12px !important;
  }
  .nav-text {
    display: none;
  }
}

@media (max-width: 768px) {
  .navbar-container {
    padding: 0 12px;
  }

  :deep(.arco-menu-item) {
    padding: 8px !important;
    margin: 8px 2px !important;
  }

  .nav-text {
    display: none;
  }
}
</style>
