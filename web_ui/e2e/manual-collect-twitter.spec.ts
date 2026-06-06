import { test, expect } from "@playwright/test";

const BASE_URL = "http://localhost:25809";
const CREDS = { username: "admin", password: "admin@123" };

test.describe("手动采集 Twitter 测试", () => {
  test("手动采集 Twitter — 点击按钮 → 任务入队 → 详情页查看", async ({ page }) => {
    const capturedErrors: string[] = [];
    const failedRequests: { url: string; failure: string }[] = [];

    page.on("console", (msg) => {
      if (msg.type() === "error") capturedErrors.push(msg.text());
    });
    page.on("requestfailed", (req) => {
      const f = req.failure();
      if (f) failedRequests.push({ url: req.url(), failure: f.errorText });
    });

    // Step 1: Login
    await page.goto(`${BASE_URL}/login`);
    await page.waitForSelector(".login-card", { timeout: 15000 });
    await page.getByPlaceholder("请输入帐号").fill(CREDS.username);
    await page.getByPlaceholder("请输入密码").fill(CREDS.password);
    await page.getByRole("button", { name: "登录" }).click();
    await page.waitForURL(/^(?!.*\/login)/, { timeout: 15000 });
    console.log("Login OK");

    // Step 2: 采集管理
    await page.goto(`${BASE_URL}/collectors`);
    await page.waitForSelector(".collector-list-page", { timeout: 15000 });

    // Step 3: Find Twitter card
    const twitterCard = page.locator(".collector-card").filter({ hasText: "twitter" });
    await expect(twitterCard.first()).toBeVisible({ timeout: 10000 });
    console.log("Twitter card found");

    // Step 4: Click 手动采集
    await twitterCard.first().getByRole("button", { name: "手动采集" }).click();
    console.log("手动采集 clicked");

    // Step 5: Wait for sync result modal
    await page.waitForTimeout(1000);
    // Use the modal title to find the specific one
    const syncModal = page.locator(".arco-modal-wrapper").filter({ hasText: "同步结果" });
    await expect(syncModal).toBeVisible({ timeout: 10000 });

    const descText = await syncModal.locator(".arco-descriptions").textContent();
    expect(descText).toContain("排队中");
    console.log("Modal shows queued status");

    await page.screenshot({
      path: "_context-output/test-artifacts/e2e/manual-collect-twitter/output/01-manual-click-modal.png",
      fullPage: true,
    });

    // Close modal: click OK button
    const okBtn = syncModal.locator(".arco-modal-footer").getByRole("button", { name: /确/ });
    if (await okBtn.isVisible({ timeout: 2000 }).catch(() => false)) {
      await okBtn.click();
    } else {
      await page.keyboard.press("Escape");
    }
    await expect(syncModal).not.toBeVisible({ timeout: 5000 });
    console.log("Modal closed");

    // Step 6: Twitter detail page
    await twitterCard.first().getByRole("button", { name: "详情" }).click();
    await page.waitForURL("**/collectors/twitter", { timeout: 15000 });
    await page.waitForSelector(".collector-detail-page", { timeout: 10000 });
    console.log("On Twitter detail page");

    // Step 7: Check 手动采集任务 section
    const taskSection = page.locator(".arco-card").filter({ hasText: "手动采集任务" });
    await expect(taskSection).toBeVisible({ timeout: 5000 });

    const taskTable = taskSection.locator(".arco-table");
    const emptyState = taskSection.locator(".arco-empty");

    if (await taskTable.isVisible().catch(() => false)) {
      const rowCount = await taskTable.locator("tbody .arco-table-tr").count();
      console.log(`Task rows: ${rowCount}`);
      expect(rowCount).toBeGreaterThanOrEqual(1);
    } else if (await emptyState.isVisible().catch(() => false)) {
      console.log("Task list empty (task may have been processed already)");
    }

    await page.screenshot({
      path: "_context-output/test-artifacts/e2e/manual-collect-twitter/output/02-detail-full.png",
      fullPage: true,
    });

    // Diagnostics
    console.log(`\n=== Diagnostics ===`);
    if (capturedErrors.length) {
      console.log(`Console errors (${capturedErrors.length}):`);
      capturedErrors.forEach((e) => console.log(`  ${e}`));
    } else {
      console.log("No console errors");
    }
    if (failedRequests.length) {
      console.log(`Failed requests (${failedRequests.length}):`);
      failedRequests.forEach((r) => console.log(`  ${r.url}: ${r.failure}`));
    } else {
      console.log("No failed requests");
    }
  });
});
