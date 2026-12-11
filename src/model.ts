import { z } from "zod";

export const forecastHours = [24, 48, 72] as const;
export const conditions = ["consult", "unavailable", "monitor"] as const;
export const supportStatuses = ["new", "contacted", "arranged"] as const;

const dateTime = z.iso.datetime({ offset: true });
const nonNegative = z.number().nonnegative().nullable();

const roofSchema = z.object({
  id: z.string().min(1),
  name: z.string().min(1),
  area: z.string().min(1),
  observedAt: dateTime.nullable(),
  condition: z.enum(conditions),
  consultBy: dateTime.nullable(),
  measurements: z.object({
    loadKg: nonNegative,
    depthCm: nonNegative,
    temperatureC: z.number().nullable(),
    humidityPercent: z.number().min(0).max(100).nullable(),
  }),
  forecast: z
    .array(
      z.object({
        hours: z.literal(forecastHours),
        loadKg: z.number().nonnegative(),
      }),
    )
    .max(3),
  supportStatus: z.enum(supportStatuses),
});

const snapshotSchema = z.object({
  roofs: z
    .array(roofSchema)
    .refine(
      (roofs) => new Set(roofs.map(({ id }) => id)).size === roofs.length,
    ),
});

export type Roof = z.infer<typeof roofSchema>;
export type Snapshot = z.infer<typeof snapshotSchema>;
export type Condition = Roof["condition"];
export type SupportStatus = Roof["supportStatus"];

export const conditionLabels: Record<Condition, string> = {
  consult: "相談の目安",
  unavailable: "判定不能",
  monitor: "経過観察",
};

export const supportLabels: Record<SupportStatus, string> = {
  new: "未対応",
  contacted: "連絡済み",
  arranged: "対応調整済み",
};

const freshnessMs = 30 * 60 * 1000;
const displayDate = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo",
  month: "numeric",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const displayNumber = new Intl.NumberFormat("ja-JP", {
  maximumFractionDigits: 1,
});

export function getCondition(roof: Roof, now: number): Condition {
  if (roof.condition === "unavailable" || roof.observedAt === null)
    return "unavailable";
  const age = now - Date.parse(roof.observedAt);
  if (!Number.isFinite(age) || age < 0 || age >= freshnessMs)
    return "unavailable";
  if (roof.measurements.loadKg === null || roof.measurements.depthCm === null)
    return "unavailable";
  if (
    !forecastHours.every((hours) =>
      roof.forecast.some((point) => point.hours === hours),
    )
  ) {
    return "unavailable";
  }
  if (roof.condition === "consult" && roof.consultBy === null)
    return "unavailable";
  return roof.condition;
}

export function formatObservedAt(date: string | null) {
  return date === null
    ? "観測時刻なし"
    : `${displayDate.format(new Date(date))} JST`;
}

export function formatValue(value: number | null) {
  return value === null ? "—" : displayNumber.format(value);
}

export function sortForSupport(roofs: Roof[], now: number) {
  return [...roofs].sort(
    (a, b) =>
      conditions.indexOf(getCondition(a, now)) -
      conditions.indexOf(getCondition(b, now)),
  );
}

export async function fetchSnapshot(
  baseUrl: string,
  signal: AbortSignal,
): Promise<Snapshot> {
  const response = await fetch(
    `${baseUrl.replace(/\/+$/, "")}/v1/roof-snapshots`,
    {
      signal,
      headers: { Accept: "application/json" },
      cache: "no-store",
      credentials: "same-origin",
    },
  );
  if (!response.ok)
    throw new Error(`観測データの取得に失敗しました (HTTP ${response.status})`);
  return snapshotSchema.parse(await response.json());
}
