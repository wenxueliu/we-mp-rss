/**
 * Playwright 浏览器 E2E 测试 — 推荐内容搜索
 *
 * 覆盖场景:
 *   - 搜索有结果：验证结果列表渲染（修复 Bug 1 — 响应被错误地强转为数组）
 *   - description 字段：验证卡片显示摘要（修复 Bug 2 — summary→description 字段名）
 *   - 无结果：验证"未找到匹配内容"空状态
 *   - 清空搜索：恢复默认推荐列表
 *   - is_processed 过滤：已点赞的内容不显示在搜索结果中（修复 Bug 3）
 *
 * 前置条件:
 *   bash test/deploy.sh build && bash test/deploy.sh up
 *   npx playwright install chromium
 *   npx playwright test --config=playwright.config.ts e2e/recommend-search.spec.ts
 */

import { test, expect, type Page } from "@playwright/test";

// ══════════════════════════════════════════════════════════════
// 测试用户凭证
// ══════════════════════════════════════════════════════════════

const CREDENTIALS = {
  username: "admin",
  password: "admin@123",
};

// 常用关键词（基于 test DB 中已存在的 tech/AI 领域内容，频次高）
const COMMON_KEYWORD = "AI";
const NO_MATCH_KEYWORD = "ZZZZ_NONEXISTENT_KEYWORD_QQQ_2026";

// ══════════════════════════════════════════════════════════════
// 辅助函数
// ══════════════════════════════════════════════════════════════

/**
 * 通过 API 登录并设置 localStorage token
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
  expect(body.code).toBe(0);
  expect(body.data.access_token).toBeTruthy();
  const token = body.data.access_token;

  await page.goto("/");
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

/**
 * 等待搜索防抖 + API 响应
 * SearchBar 防抖 300ms，给 800ms 缓冲
 */
async function waitForSearchSettled() {
  await new Promise((r) => setTimeout(r, 800));
}

// ══════════════════════════════════════════════════════════════
// 功能 E2E — Happy Path
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 推荐内容 — 搜索 (Happy Path)", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-SEARCH-HP-1: 搜索有匹配关键词 — 渲染结果卡片（含 description 字段）", async ({
    page,
  }) => {
    await page.goto("/recommend");
    await page.waitForSelector(".search-input", { timeout: 10000 });

    const searchInput = page.getByPlaceholder("搜索标题、摘要...");
    await searchInput.fill(COMMON_KEYWORD);
    await waitForSearchSettled();

    // 至少一张结果卡片
    const cards = page.locator(".recommendation-card");
    await expect(cards.first()).toBeVisible({ timeout: 10000 });
    const count = await cards.count();
    expect(count).toBeGreaterThan(0);

    // Bug 2 验证：description 字段正确渲染（非空）
    const firstCard = cards.first();
    const description = firstCard.locator(".description");
    await expect(description).toBeVisible();
    const descText = (await description.textContent())?.trim() ?? "";
    expect(descText.length).toBeGreaterThan(0);
  });

  test("E2E-SEARCH-HP-2: 搜索结果卡片显示标题、作者、来源、日期", async ({
    page,
  }) => {
    await page.goto("/recommend");
    await page.waitForSelector(".search-input", { timeout: 10000 });

    const searchInput = page.getByPlaceholder("搜索标题、摘要...");
    await searchInput.fill(COMMON_KEYWORD);
    await waitForSearchSettled();

    const firstCard = page.locator(".recommendation-card").first();
    await expect(firstCard).toBeVisible({ timeout: 10000 });

    // 标题必显示
    await expect(firstCard.locator(".title")).toBeVisible();
    // 标题非空
    const titleText = (await firstCard.locator(".title").textContent())?.trim() ?? "";
    expect(titleText.length).toBeGreaterThan(0);

    // 元数据区（作者/来源/日期）至少有一个元素可见（数据中至少部分有作者或来源）
    const meta = firstCard.locator(".meta");
    await expect(meta).toBeVisible();
  });
});

// ══════════════════════════════════════════════════════════════
// 功能 E2E — Error / Empty Path
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 推荐内容 — 搜索 (异常与空状态)", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-SEARCH-ER-1: 搜索无匹配关键词 — 显示'未找到匹配内容'", async ({
    page,
  }) => {
    await page.goto("/recommend");
    await page.waitForSelector(".search-input", { timeout: 10000 });

    const searchInput = page.getByPlaceholder("搜索标题、摘要...");
    await searchInput.fill(NO_MATCH_KEYWORD);
    await waitForSearchSettled();

    // 空状态文案可见
    await expect(page.getByText("未找到匹配内容")).toBeVisible({ timeout: 10000 });
    // 没有任何结果卡片
    await expect(page.locator(".recommendation-card")).toHaveCount(0);
  });
});

// ══════════════════════════════════════════════════════════════
// 功能 E2E — 状态切换
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 推荐内容 — 搜索 (状态切换)", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-SEARCH-FUNC-1: 清空搜索框 — 恢复默认推荐列表（含分页）", async ({
    page,
  }) => {
    await page.goto("/recommend");
    await page.waitForSelector(".search-input", { timeout: 10000 });

    // 触发一次搜索
    const searchInput = page.getByPlaceholder("搜索标题、摘要...");
    await searchInput.fill(COMMON_KEYWORD);
    await page.waitForSelector(".recommendation-card", { timeout: 10000 });

    // 清空搜索
    await searchInput.fill("");
    await waitForSearchSettled();

    // 推荐列表回归 + 分页器可见
    await page.waitForSelector(".recommendation-card", { timeout: 10000 });
    await expect(page.locator(".arco-pagination")).toBeVisible({ timeout: 5000 });
    // 空状态消失
    await expect(page.getByText("未找到匹配内容")).toHaveCount(0);
  });
});

// ══════════════════════════════════════════════════════════════
// 功能 E2E — Bug 3 回归（is_processed 过滤）
// ══════════════════════════════════════════════════════════════

test.describe("E2E: 推荐内容 — 搜索 (is_processed 过滤)", () => {
  test.beforeEach(async ({ page }) => {
    await loginViaApi(page);
  });

  test("E2E-SEARCH-FUNC-2: 已点赞内容不再出现在搜索结果中", async ({
    page,
  }) => {
    // 1) 通过 API 获取一条未处理的内容（getContents 已过滤 is_processed=False）
    const listResponse = await page.request.get(
      "/api/v1/wx/recommend/contents?page=1&page_size=1",
    );
    expect(listResponse.ok()).toBeTruthy();
    const listBody = await listResponse.json();
    expect(listBody.code).toBe(0);
    const items = listBody.data?.items ?? [];
    expect(items.length).toBeGreaterThan(0);

    const target = items[0];
    const targetId: number = target.id;
    const targetTitle: string = target.title ?? "";
    expect(targetTitle.length).toBeGreaterThan(0);

    // 截取标题前 30 字符作为唯一识别片段（用于 has-text 匹配）
    const titleSnippet = targetTitle.replace(/\s+/g, " ").trim().substring(0, 30);
    const targetCardSelector = `.recommendation-card:has-text("${titleSnippet}")`;

    // 2) 搜索应能找到这条内容
    await page.goto("/recommend");
    await page.waitForSelector(".search-input", { timeout: 10000 });
    const searchInput1 = page.getByPlaceholder("搜索标题、摘要...");
    await searchInput1.fill(titleSnippet);
    await waitForSearchSettled();
    await expect(page.locator(targetCardSelector).first()).toBeVisible({
      timeout: 10000,
    });

    // 3) 通过 API 标记为已处理（点赞 = is_processed=True）
    const likeResponse = await page.request.post(
      `/api/v1/wx/recommend/contents/${targetId}/interact`,
      { data: { action: "like" } },
    );
    expect(likeResponse.ok()).toBeTruthy();

    // 4) 重新搜索同样的关键词
    await page.goto("/recommend");
    await page.waitForSelector(".search-input", { timeout: 10000 });
    const searchInput2 = page.getByPlaceholder("搜索标题、摘要...");
    await searchInput2.fill(titleSnippet);
    await waitForSearchSettled();

    // 5) 目标内容不应再出现（Bug 3 验证）
    const matchCount = await page.locator(targetCardSelector).count();
    expect(matchCount).toBe(0);
  });
});
