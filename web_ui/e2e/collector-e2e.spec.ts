/**
 * Playwright 浏览器 E2E 测试 — 采集管理
 *
 * 覆盖场景:
 *   - 登录流程 (UI)
 *   - 采集器列表展示（含 Twitter 采集器验证）
 *   - 采集器详情页
 *   - 页面间导航
 *   - 异常处理
 *   - 页面加载性能基线
 *
 * 前置条件:
 *   bash test/deploy.sh build && bash test/deploy.sh up
 *   npx playwright install chromium
 *   npx playwright test --config=playwright.config.ts
 */

import { test, expect, type Page } from "@playwright/test";

// ══════════════════════════════════════════════════════════════
// 测试用户凭证
// ══════════════════════════════════════════════════════════════

const CREDENTIALS = {
  username: "admin",
  password: "admin@123",
};

// ══════════════════════════════════════════════════════════════
// 辅助函数
// ══════════════════════════════════════════════════════════════

/**
 * 通过 API 登录并设置 localStorage token
 * 比 UI 登录更快，用于需要认证的页面测试
 */
async function loginViaApi(page: Page) {
  const response = await page.request.post("/api/v1/wx/auth/login", {
    form: {
      username: CREDENTIALS.username,
      password: CREDENTIALS.password,
    },
  });
  expect(response.ok()).toBeTruthy();
  const body = await response.json();
  // 响应格式: { code: 0, message: "success", data: { access_token, token_type, expires_in } }
  expect(body.code).toBe(0);
  expect(body.data.access_token).toBeTruthy();
  const token = body.data.access_token;

  // 先在目标源上打开页面，之后才能访问 localStorage
  await page.goto("/");
  // 设置 token 到 localStorage（与 Login.vue 行为一致）
  await page.evaluate(
    ({ token }) => {
      localStorage.setItem("token", token);
      localStorage.setItem(
        "token_expire",
        String(Date.now() + 24 * 60 * 60 * 1000),
      );
    },
    { token },
  );
}

// ══════════════════════════════════════════════════════════════
// 功能 E2E — Happy Path
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 采集管理 — 功能 (Happy Path)", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-F-HP-1: 采集列表页 — 显示所有采集器，包含 Twitter", async ({
    page,
  }) => {
    await page.goto("/collectors");

    // 等待采集器统计信息加载（stats 显示全部 x 个采集器）
    await page.waitForSelector(".page-header", { timeout: 15000 });

    // 统计信息应显示 3 个采集源
    await expect(page.getByText("全部 (3)")).toBeVisible();

    // Twitter 采集器应在 API 返回中（页面会渲染采集器卡片）
    await page.waitForSelector(".collector-card", { timeout: 10000 });

    // 验证 Twitter 采集器卡片存在
    const twitterCard = page.locator(".collector-card").filter({
      has: page.locator(".collector-name", { hasText: "twitter" }),
    });
    await expect(twitterCard).toBeVisible();

    // 验证 Twitter 采集器的 cron 配置信息
    await expect(
      twitterCard.locator("code", { hasText: "0 3 * * *" }),
    ).toBeVisible();
    await expect(
      twitterCard.locator("code", { hasText: "0 */2 * * *" }),
    ).toBeVisible();

    // 验证操作按钮存在
    await expect(
      twitterCard.getByRole("button", { name: "增量采集" }),
    ).toBeVisible();
    await expect(
      twitterCard.getByRole("button", { name: "详情" }),
    ).toBeVisible();
  });

  test("E2E-F-HP-2: 采集详情页 — 正确渲染 Twitter 采集器详情", async ({
    page,
  }) => {
    await page.goto("/collectors/twitter");

    // 等待详情页加载
    await page.waitForSelector(".overview-card", { timeout: 15000 });

    // 验证概览信息
    await expect(page.locator(".collector-name")).toHaveText("twitter");

    // 验证 cron 配置显示
    await expect(
      page.locator("code", { hasText: "0 3 * * *" }),
    ).toBeVisible();
    await expect(
      page.locator("code", { hasText: "0 */2 * * *" }),
    ).toBeVisible();

    // 验证同步按钮存在
    await expect(
      page.getByRole("button", { name: "触发增量采集" }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "触发全量采集" }),
    ).toBeVisible();

    // 验证元数据区块存在（可能为空表或无记录提示）
    await page.waitForSelector(".metadata-card", { timeout: 10000 });
    const hasNoRecords = page.locator(".metadata-card >> text=暂无采集记录");
    const hasTable = page.locator(".metadata-card .arco-table");
    // 二选一：要么有表格，要么显示空状态
    await expect(
      Promise.race([
        hasNoRecords.waitFor({ timeout: 3000 }).then(() => true),
        hasTable.waitFor({ timeout: 3000 }).then(() => true),
      ]),
    ).resolves.toBe(true);
  });

  test("E2E-F-HP-3: 从列表页导航到详情页", async ({ page }) => {
    await page.goto("/collectors");
    await page.waitForSelector(".collector-card", { timeout: 15000 });

    // 点击 Twitter 采集器的"详情"按钮
    const twitterCard = page.locator(".collector-card").filter({
      has: page.locator(".collector-name", { hasText: "twitter" }),
    });
    await twitterCard.getByRole("button", { name: "详情" }).click();

    // 应导航到 Twitter 详情页
    await page.waitForURL("**/collectors/twitter", { timeout: 10000 });
    await expect(page.locator(".collector-name")).toHaveText("twitter");
  });

  test("E2E-F-HP-4: 详情页返回列表页", async ({ page }) => {
    await page.goto("/collectors/twitter");
    await page.waitForSelector(".overview-card", { timeout: 15000 });

    // 点击"返回采集列表"按钮
    await page.getByRole("button", { name: "返回采集列表" }).click();

    // 应返回到采集列表页
    await page.waitForURL("**/collectors", { timeout: 10000 });
    await page.waitForSelector(".collector-card", { timeout: 10000 });
  });
});

// ══════════════════════════════════════════════════════════════
// 功能 E2E — Error Path
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 采集管理 — 异常处理", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-F-ER-1: 访问不存在的采集源 → 显示错误提示", async ({ page }) => {
    await page.goto("/collectors/nonexistent_source", {
      waitUntil: "networkidle",
    });

    // 前端应显示错误 alert（包含采集中文错误信息）
    await expect(
      page.locator(".arco-alert-title"),
    ).toContainText(/不存在/, { timeout: 10000 });
  });

  test("E2E-F-ER-2: 未登录访问采集页 → 重定向到登录页", async ({ page }) => {
    // 不使用 beforeEach 的登录状态，清除 localStorage
    await page.goto("/");
    await page.evaluate(() => localStorage.clear());
    // 现在访问采集页应被重定向
    await page.goto("/collectors");
    await page.waitForURL("**/login", { timeout: 10000 });
    await expect(page.getByPlaceholder("请输入帐号")).toBeVisible();
  });
});

// ══════════════════════════════════════════════════════════════
// 非功能 E2E — 性能基线
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 采集管理 — 性能基线", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-NF-PF-1: 采集列表页 — 首屏加载 < 5s", async ({ page }) => {
    const startTime = Date.now();

    await page.goto("/collectors", { waitUntil: "networkidle" });
    await page.waitForSelector(".collector-card", { timeout: 15000 });

    const loadTime = Date.now() - startTime;
    expect(loadTime).toBeLessThan(5000);
  });

  test("E2E-NF-PF-2: 采集详情页 — 首屏加载 < 5s", async ({ page }) => {
    const startTime = Date.now();

    await page.goto("/collectors/twitter", { waitUntil: "networkidle" });
    await page.waitForSelector(".overview-card", { timeout: 15000 });

    const loadTime = Date.now() - startTime;
    expect(loadTime).toBeLessThan(5000);
  });
});

// ══════════════════════════════════════════════════════════════
// 登录 E2E — 完整 UI 流程
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 登录流程", () => {
  test("E2E-LOGIN-1: 用户名密码登录 → 成功跳转首页", async ({ page }) => {
    await page.goto("/login");

    // 填写登录表单
    await page.getByPlaceholder("请输入帐号").fill(CREDENTIALS.username);
    await page.getByPlaceholder("请输入密码").fill(CREDENTIALS.password);

    // 点击登录按钮
    await page.getByRole("button", { name: "登录" }).click();

    // 登录成功应跳转到首页（文章列表）
    await page.waitForURL("**/", { timeout: 10000 });
    // token 应已存储
    const token = await page.evaluate(() => localStorage.getItem("token"));
    expect(token).toBeTruthy();
  });

  test("E2E-LOGIN-2: 错误密码 → 停留在登录页", async ({ page }) => {
    await page.goto("/login");

    await page.getByPlaceholder("请输入帐号").fill(CREDENTIALS.username);
    await page.getByPlaceholder("请输入密码").fill("wrong_password");

    await page.getByRole("button", { name: "登录" }).click();

    // 登录失败应停留在登录页（URL 不变）
    await expect(page).toHaveURL(/\/login/);
    // 不应有 token
    const token = await page.evaluate(() => localStorage.getItem("token"));
    expect(token).toBeNull();
  });
});
