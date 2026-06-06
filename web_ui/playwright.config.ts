import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright E2E Test Configuration
 *
 * 前置条件:
 *   1. 启动测试环境: cd services/shiji && bash test/deploy.sh build && bash test/deploy.sh up
 *   2. Playwright 浏览器: npx playwright install chromium
 *
 * 运行:
 *   npx playwright test --config=playwright.config.ts
 *   npx playwright test --config=playwright.config.ts --headed  # 可视化模式
 *   npx playwright test --config=playwright.config.ts --debug    # 调试模式
 */
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: [["html", { outputFolder: "playwright-report" }], ["list"]],
  timeout: 30000,

  use: {
    // 测试环境地址 (Docker: test/deploy.sh up → port 25809)
    baseURL: process.env.PLAYWRIGHT_BASE_URL || "http://localhost:25809",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },

  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        locale: "zh-CN",
      },
    },
  ],
});
