import type { Condition, Roof, Snapshot } from "./model";
import { forecastHours } from "./model";

export const demoScenarios = {
  consult: "積雪の増加",
  monitor: "経過観察",
  unavailable: "観測データなし",
} satisfies Record<Condition, string>;

export function isDemoScenario(value: string): value is Condition {
  return Object.hasOwn(demoScenarios, value);
}

export function demoSnapshot(scenario: Condition, now: number): Snapshot {
  const at = (minutes: number) =>
    new Date(now + minutes * 60_000).toISOString();
  const forecast = (values: [number, number, number]) =>
    forecastHours.map((hours, index) => ({ hours, loadKg: values[index] }));

  const first: Roof = {
    id: "demo-roof-01",
    name: "模擬屋根 A",
    area: "長岡市・実証エリア",
    observedAt: at(-4),
    condition: scenario,
    consultBy: scenario === "consult" ? at(360) : null,
    measurements: {
      loadKg: 192,
      depthCm: 28,
      temperatureC: -1.6,
      humidityPercent: 76,
    },
    forecast: forecast([228, 294, 318]),
    supportStatus: "new",
  };

  if (scenario === "monitor") {
    first.measurements = {
      loadKg: 82,
      depthCm: 13,
      temperatureC: -0.8,
      humidityPercent: 71,
    };
    first.forecast = forecast([89, 87, 80]);
  }
  if (scenario === "unavailable") {
    first.observedAt = null;
    first.measurements = {
      loadKg: null,
      depthCm: null,
      temperatureC: null,
      humidityPercent: null,
    };
    first.forecast = [];
  }

  return {
    roofs: [
      first,
      {
        id: "demo-roof-02",
        name: "模擬屋根 B",
        area: "長岡市・実証エリア",
        observedAt: at(-7),
        condition: "monitor",
        consultBy: null,
        measurements: {
          loadKg: 64,
          depthCm: 11,
          temperatureC: -2.1,
          humidityPercent: 68,
        },
        forecast: forecast([70, 79, 87]),
        supportStatus: "contacted",
      },
      {
        id: "demo-roof-03",
        name: "模擬屋根 C",
        area: "長岡市・実証エリア",
        observedAt: at(-95),
        condition: "monitor",
        consultBy: null,
        measurements: {
          loadKg: 105,
          depthCm: 17,
          temperatureC: -1.9,
          humidityPercent: 72,
        },
        forecast: forecast([119, 132, 145]),
        supportStatus: "new",
      },
    ],
  };
}
