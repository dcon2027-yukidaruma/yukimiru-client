import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../../src/App";
import { demoSnapshot } from "../../src/demo";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("shows measurements and all horizons and switches between demo scenarios", async () => {
  const user = userEvent.setup();
  render(<App />);

  expect(
    screen.getByRole("heading", { name: "早めに相談しましょう" }),
  ).toBeTruthy();
  expect(screen.getByText("192", { exact: false })).toBeTruthy();
  expect(
    within(screen.getByRole("list", { name: "時間別の推定重量" })).getAllByRole(
      "listitem",
    ),
  ).toHaveLength(3);
  await user.selectOptions(screen.getByLabelText("デモシナリオ"), "monitor");
  expect(
    screen.getByRole("heading", { name: "引き続き経過を確認してください" }),
  ).toBeTruthy();
  await user.selectOptions(
    screen.getByLabelText("デモシナリオ"),
    "unavailable",
  );
  expect(screen.getByText("判定不能")).toBeTruthy();
  expect(screen.queryByText("相談開始の目安")).toBeNull();
  expect(screen.queryByText("24時間後")).toBeNull();
  await user.selectOptions(screen.getByLabelText("対象の屋根"), "demo-roof-02");
  expect(screen.getByText("24時間後")).toBeTruthy();
});

it("filters support, makes demo updates, and opens the selected house", async () => {
  const user = userEvent.setup();
  render(<App />);
  await user.click(screen.getByRole("button", { name: "自治体" }));
  const list = screen.getByRole("list", { name: "住宅一覧" });
  expect(within(list).getAllByRole("listitem")).toHaveLength(3);
  await user.click(screen.getByLabelText("要確認のみ"));
  expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  const status =
    screen.getByLabelText<HTMLSelectElement>("模擬屋根 Aの対応状況");
  await user.selectOptions(status, "arranged");
  expect(status.value).toBe("arranged");
  await user.click(screen.getByRole("button", { name: "模擬屋根 C" }));
  expect(screen.getByLabelText<HTMLSelectElement>("対象の屋根").value).toBe(
    "demo-roof-03",
  );
  expect(screen.getByText("判定不能")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "自治体" }));
  expect(
    screen.getByLabelText<HTMLSelectElement>("模擬屋根 Aの対応状況").value,
  ).toBe("arranged");
  await user.click(screen.getByRole("button", { name: "住民・家族" }));
  expect(screen.getByRole("heading", { name: "屋根雪の状況" })).toBeTruthy();
});

it("marks a displayed observation unavailable as it ages", () => {
  vi.useFakeTimers();
  render(<App />);
  expect(screen.getByText("相談開始の目安")).toBeTruthy();
  act(() => vi.advanceTimersByTime(27 * 60_000));
  expect(screen.getByText("判定不能")).toBeTruthy();
  expect(screen.queryByText("相談開始の目安")).toBeNull();
});

it("shows live errors, retries, and displays read-only support status", async () => {
  const user = userEvent.setup();
  const fixture = demoSnapshot("consult", Date.now());
  fixture.roofs[0].consultBy = new Date(Date.now() - 60_000).toISOString();
  const fetchMock = vi
    .fn()
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(Response.json(fixture));
  vi.stubGlobal("fetch", fetchMock);

  render(<App apiBaseUrl="/api" />);
  expect(screen.getByRole("status").textContent).toContain("取得中");
  expect((await screen.findByRole("alert")).textContent).toContain("判定不能");
  expect(screen.queryByLabelText("デモシナリオ")).toBeNull();
  await user.click(screen.getByRole("button", { name: "更新" }));
  expect(await screen.findByText("目安の時刻を過ぎています")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "自治体" }));
  expect(screen.getByText("連絡済み")).toBeTruthy();
  expect(screen.queryByLabelText("模擬屋根 Aの対応状況")).toBeNull();
});

it("renders empty data for both audiences", async () => {
  const user = userEvent.setup();
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValueOnce(Response.json({ roofs: [] })),
  );
  render(<App apiBaseUrl="/api" />);
  expect(await screen.findByText("表示できる住宅がありません。")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "自治体" }));
  expect(screen.getByText("該当する住宅はありません。")).toBeTruthy();
});
