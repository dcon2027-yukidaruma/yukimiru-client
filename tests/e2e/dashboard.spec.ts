import { expect, test } from "@playwright/test";

test("a resident can verify forecasts and see an unavailable state", async ({
  page,
}) => {
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "屋根雪の状況" }),
  ).toBeVisible();
  await expect(page.getByText("相談開始の目安")).toBeVisible();
  for (const hour of [24, 48, 72]) {
    await expect(
      page.getByText(`${hour}時間後`, { exact: true }),
    ).toBeVisible();
  }
  expect(
    await page
      .locator("html")
      .evaluate((element) => element.scrollWidth <= window.innerWidth),
  ).toBe(true);

  await page.getByLabel("デモシナリオ").selectOption("unavailable");
  await expect(page.getByText("判定不能", { exact: true })).toBeVisible();
  await expect(page.getByText("相談開始の目安")).toHaveCount(0);
  await expect(page.getByText("24時間後", { exact: true })).toHaveCount(0);
  await page.getByLabel("デモシナリオ").selectOption("monitor");
  await expect(
    page.getByRole("heading", { name: "引き続き経過を確認してください" }),
  ).toBeVisible();
});

test("municipal staff can filter, record demo support and inspect a house", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByRole("button", { name: "自治体", exact: true }).click();
  await expect(page.getByRole("heading", { name: "支援状況" })).toBeVisible();
  const list = page.getByRole("list", { name: "住宅一覧" });
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await page.getByLabel("要確認のみ").check();
  await expect(list.getByRole("listitem")).toHaveCount(2);
  const status = page.getByLabel("模擬屋根 Aの対応状況");
  await status.selectOption("arranged");
  await expect(status).toHaveValue("arranged");
  await page.getByRole("button", { name: "模擬屋根 C" }).click();
  await expect(page.getByLabel("対象の屋根")).toHaveValue("demo-roof-03");
  await expect(page.getByText("判定不能", { exact: true })).toBeVisible();
});
