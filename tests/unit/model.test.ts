import { afterEach, describe, expect, it, vi } from "vitest";
import { demoSnapshot, isDemoScenario } from "../../src/demo";
import {
  fetchSnapshot,
  formatObservedAt,
  formatValue,
  getCondition,
  sortForSupport,
} from "../../src/model";

const now = Date.parse("2026-12-11T12:00:00Z");

describe("roof snapshots", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each(["consult", "unavailable", "monitor"] as const)(
    "replays the %s scenario",
    (scenario) => {
      expect(isDemoScenario(scenario)).toBe(true);
      expect(getCondition(demoSnapshot(scenario, now).roofs[0], now)).toBe(
        scenario,
      );
    },
  );

  it("rejects unknown scenarios including prototype names", () => {
    expect(isDemoScenario("toString")).toBe(false);
  });

  it("fails closed on stale, future, invalid, or missing observations", () => {
    const roof = demoSnapshot("monitor", now).roofs[0];
    for (const observedAt of [
      null,
      "invalid",
      new Date(now - 30 * 60_000).toISOString(),
      new Date(now + 1).toISOString(),
    ]) {
      expect(getCondition({ ...roof, observedAt }, now)).toBe("unavailable");
    }
  });

  it("requires the core measurements and all three forecast horizons", () => {
    const roof = demoSnapshot("monitor", now).roofs[0];
    expect(
      getCondition(
        { ...roof, measurements: { ...roof.measurements, loadKg: null } },
        now,
      ),
    ).toBe("unavailable");
    expect(
      getCondition(
        { ...roof, measurements: { ...roof.measurements, depthCm: null } },
        now,
      ),
    ).toBe("unavailable");
    expect(
      getCondition({ ...roof, forecast: roof.forecast.slice(0, 2) }, now),
    ).toBe("unavailable");
    expect(
      getCondition(
        {
          ...roof,
          measurements: { ...roof.measurements, loadKg: 0, depthCm: 0 },
        },
        now,
      ),
    ).toBe("monitor");
    expect(
      getCondition({ ...roof, condition: "consult", consultBy: null }, now),
    ).toBe("unavailable");
  });

  it("prioritizes consultation, then unresolved observations, without sorting the input in place", () => {
    const { roofs } = demoSnapshot("consult", now);
    expect(sortForSupport(roofs, now).map(({ name }) => name)).toEqual([
      "模擬屋根 A",
      "模擬屋根 C",
      "模擬屋根 B",
    ]);
    expect(roofs[1].name).toBe("模擬屋根 B");
  });

  it("formats measurements and Japanese observation time", () => {
    expect(formatObservedAt("2026-12-11T12:00:00Z")).toMatch(/21:00 JST$/);
    expect(formatObservedAt(null)).toBe("観測時刻なし");
    expect(formatValue(0)).toBe("0");
    expect(formatValue(null)).toBe("—");
  });

  it("loads and validates the API response", async () => {
    const snapshot = demoSnapshot("consult", now);
    const signal = new AbortController().signal;
    const fetchMock = vi.fn().mockResolvedValue(Response.json(snapshot));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSnapshot("/api/", signal)).resolves.toEqual(snapshot);
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/roof-snapshots", {
      signal,
      cache: "no-store",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
  });

  it("rejects HTTP errors and invalid or duplicate housing data", async () => {
    const roof = demoSnapshot("monitor", now).roofs[0];
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response("", { status: 503 }))
      .mockResolvedValueOnce(Response.json({ roofs: [roof, roof] }))
      .mockResolvedValueOnce(
        Response.json({
          roofs: [{ ...roof, forecast: [{ hours: 12, loadKg: 4 }] }],
        }),
      );
    vi.stubGlobal("fetch", fetchMock);
    const signal = new AbortController().signal;

    await expect(fetchSnapshot("/api", signal)).rejects.toThrow("HTTP 503");
    await expect(fetchSnapshot("/api", signal)).rejects.toThrow();
    await expect(fetchSnapshot("/api", signal)).rejects.toThrow();
  });
});
