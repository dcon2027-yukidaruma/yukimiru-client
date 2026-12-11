import { useEffect, useState } from "react";
import type { Condition, Roof, Snapshot, SupportStatus } from "./model";
import { demoScenarios, demoSnapshot, isDemoScenario } from "./demo";
import {
  conditionLabels,
  fetchSnapshot,
  formatObservedAt,
  formatValue,
  getCondition,
  sortForSupport,
  supportLabels,
  supportStatuses,
} from "./model";

type LiveData =
  { status: "loading" | "error" } | { status: "ready"; snapshot: Snapshot };
type View = "resident" | "municipality";

const guidance: Record<Condition, { title: string; text: string }> = {
  consult: {
    title: "早めに相談しましょう",
    text: "ご家族や自治体、除雪の専門家に相談を始める時期の目安です。",
  },
  monitor: {
    title: "引き続き経過を確認してください",
    text: "観測や予測は変化します。最新の情報をご確認ください。",
  },
  unavailable: {
    title: "現在の状況を判定できません",
    text: "必要な観測や予測がそろっていないか、観測時刻が古くなっています。",
  },
};

const metricFields = [
  { field: "loadKg", label: "現在の屋根雪重量", unit: "kg" },
  { field: "depthCm", label: "積雪深", unit: "cm" },
  { field: "temperatureC", label: "気温", unit: "°C" },
  { field: "humidityPercent", label: "湿度", unit: "%" },
] as const;

function Forecast({ roof, available }: { roof: Roof; available: boolean }) {
  const forecast = [...roof.forecast].sort((a, b) => a.hours - b.hours);
  const peak = Math.max(1, ...forecast.map(({ loadKg }) => loadKg));

  return (
    <section
      className="panel forecast-panel"
      aria-labelledby="forecast-heading"
    >
      <h2 id="forecast-heading">屋根雪重量の予測</h2>
      {available ? (
        <ul className="forecast-values" aria-label="時間別の推定重量">
          {forecast.map(({ hours, loadKg }) => (
            <li key={hours}>
              <span className="bar-track" aria-hidden="true">
                <span
                  className="chart-bar"
                  style={{ height: `${(loadKg / peak) * 100}%` }}
                />
              </span>
              <span className="forecast-weight">
                {formatValue(loadKg)} <small>kg</small>
              </span>
              <span className="forecast-hour">{hours}時間後</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty-forecast">表示できる予測がありません。</p>
      )}
    </section>
  );
}

function ResidentView({ roof, now }: { roof: Roof; now: number }) {
  const condition = getCondition(roof, now);
  const deadline = condition === "consult" ? roof.consultBy : null;
  const available = condition !== "unavailable";
  const action = guidance[condition];

  return (
    <>
      <section
        className={`advisory ${condition}`}
        aria-live="polite"
        aria-labelledby="advisory-heading"
      >
        <div>
          <span className={`status-label ${condition}`}>
            {conditionLabels[condition]}
          </span>
          <h2 id="advisory-heading">{action.title}</h2>
          <p>{action.text}</p>
        </div>
        {deadline !== null && (
          <div className="deadline">
            <span>相談開始の目安</span>
            <time dateTime={deadline}>{formatObservedAt(deadline)}</time>
            {Date.parse(deadline) <= now && (
              <span>目安の時刻を過ぎています</span>
            )}
          </div>
        )}
      </section>

      <dl className="metric-grid" aria-label="観測値">
        {metricFields.map(({ field, label, unit }) => (
          <div className="panel metric" key={field}>
            <dt>{label}</dt>
            <dd>
              {formatValue(available ? roof.measurements[field] : null)}
              <small>{unit}</small>
            </dd>
          </div>
        ))}
      </dl>

      <Forecast roof={roof} available={available} />
    </>
  );
}

function MunicipalityView({
  roofs,
  now,
  demoMode,
  supportUpdates,
  onSupportChange,
  onOpenRoof,
}: {
  roofs: Roof[];
  now: number;
  demoMode: boolean;
  supportUpdates: Partial<Record<string, SupportStatus>>;
  onSupportChange: (id: string, status: SupportStatus) => void;
  onOpenRoof: (id: string) => void;
}) {
  const [needsReviewOnly, setNeedsReviewOnly] = useState(false);
  const rows = sortForSupport(roofs, now)
    .map((roof) => ({ roof, condition: getCondition(roof, now) }))
    .filter(({ condition }) => !needsReviewOnly || condition !== "monitor");

  return (
    <section className="panel support-panel" aria-labelledby="support-heading">
      <div className="support-top">
        <h2 id="support-heading">住宅一覧</h2>
        <label className="toggle">
          <input
            type="checkbox"
            checked={needsReviewOnly}
            onChange={(event) =>
              setNeedsReviewOnly(event.currentTarget.checked)
            }
          />
          要確認のみ
        </label>
      </div>
      {rows.length === 0 ? (
        <p className="empty-state">該当する住宅はありません。</p>
      ) : (
        <ul className="support-list" aria-label="住宅一覧">
          {rows.map(({ roof, condition }) => {
            const status = supportUpdates[roof.id] ?? roof.supportStatus;
            return (
              <li key={roof.id}>
                <div className="support-name">
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => onOpenRoof(roof.id)}
                  >
                    {roof.name}
                  </button>
                  <span>{roof.area}</span>
                </div>
                <span className={`status-label ${condition}`}>
                  {conditionLabels[condition]}
                </span>
                <span className="support-observed">
                  {formatObservedAt(roof.observedAt)}
                </span>
                {demoMode ? (
                  <select
                    aria-label={`${roof.name}の対応状況`}
                    value={status}
                    onChange={(event) => {
                      const value = event.currentTarget.value;
                      const nextStatus = supportStatuses.find(
                        (item) => item === value,
                      );
                      if (nextStatus) onSupportChange(roof.id, nextStatus);
                    }}
                  >
                    {supportStatuses.map((value) => (
                      <option key={value} value={value}>
                        {supportLabels[value]}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span>{supportLabels[status]}</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export function App({
  apiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim(),
}: {
  apiBaseUrl?: string;
}) {
  const [now, setNow] = useState(Date.now);
  const [view, setView] = useState<View>("resident");
  const [scenario, setScenario] = useState<Condition>("consult");
  const [localSnapshot, setLocalSnapshot] = useState(() =>
    demoSnapshot("consult", now),
  );
  const [live, setLive] = useState<LiveData>({ status: "loading" });
  const [request, setRequest] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [supportUpdates, setSupportUpdates] = useState<
    Partial<Record<string, SupportStatus>>
  >({});
  const demoMode = !apiBaseUrl;

  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(interval);
  }, []);

  useEffect(() => {
    if (!apiBaseUrl) return;
    const controller = new AbortController();
    void fetchSnapshot(apiBaseUrl, controller.signal)
      .then((snapshot) => {
        if (!controller.signal.aborted) {
          setNow(Date.now());
          setLive({ status: "ready", snapshot });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setLive({ status: "error" });
      });
    return () => controller.abort();
  }, [apiBaseUrl, request]);

  const snapshot = demoMode
    ? localSnapshot
    : live.status === "ready"
      ? live.snapshot
      : undefined;
  const roof =
    snapshot?.roofs.find(({ id }) => id === selectedId) ?? snapshot?.roofs[0];

  function resetDemo(nextScenario: Condition) {
    const time = Date.now();
    setNow(time);
    setScenario(nextScenario);
    setLocalSnapshot(demoSnapshot(nextScenario, time));
    setSelectedId("");
    setSupportUpdates({});
  }

  function refresh() {
    setLive({ status: "loading" });
    setRequest((attempt) => attempt + 1);
  }

  return (
    <>
      <a className="skip-link" href="#content">
        本文へ移動
      </a>
      <header className="topbar">
        <div className="shell topbar-inner">
          <div className="brand">
            <span className="brand-mark" aria-hidden="true" />
            ユキミル
          </div>
          <nav aria-label="表示の切り替え">
            <button
              type="button"
              aria-pressed={view === "resident"}
              onClick={() => setView("resident")}
            >
              住民・家族
            </button>
            <button
              type="button"
              aria-pressed={view === "municipality"}
              onClick={() => setView("municipality")}
            >
              自治体
            </button>
          </nav>
          <div className="data-controls">
            {demoMode ? (
              <label className="demo-control">
                <span>デモ</span>
                <select
                  aria-label="デモシナリオ"
                  value={scenario}
                  onChange={(event) => {
                    const value = event.currentTarget.value;
                    if (isDemoScenario(value)) resetDemo(value);
                  }}
                >
                  {Object.entries(demoScenarios).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <button
                type="button"
                className="secondary-button"
                onClick={refresh}
                disabled={live.status === "loading"}
              >
                更新
              </button>
            )}
          </div>
        </div>
      </header>

      <main className="shell content" id="content">
        <div className="heading">
          <div>
            <div className="view-label">屋根雪モニター</div>
            <h1>{view === "resident" ? "屋根雪の状況" : "支援状況"}</h1>
          </div>
          {view === "resident" && snapshot && roof && (
            <div className="roof-controls">
              <label>
                <span className="sr-only">対象の屋根</span>
                <select
                  value={roof.id}
                  onChange={(event) => setSelectedId(event.currentTarget.value)}
                >
                  {snapshot.roofs.map(({ id, name }) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              <p>
                {roof.area} · {formatObservedAt(roof.observedAt)}
              </p>
            </div>
          )}
        </div>

        {!snapshot ? (
          live.status === "loading" ? (
            <p className="panel empty-state" role="status">
              観測データを取得中…
            </p>
          ) : (
            <div className="panel empty-state" role="alert">
              <h2>判定不能</h2>
              <p>
                観測データを確認できませんでした。時間をおいて更新してください。
              </p>
            </div>
          )
        ) : view === "municipality" ? (
          <MunicipalityView
            roofs={snapshot.roofs}
            now={now}
            demoMode={demoMode}
            supportUpdates={supportUpdates}
            onSupportChange={(id, status) =>
              setSupportUpdates((previous) => ({ ...previous, [id]: status }))
            }
            onOpenRoof={(id) => {
              setSelectedId(id);
              setView("resident");
            }}
          />
        ) : roof ? (
          <ResidentView roof={roof} now={now} />
        ) : (
          <p className="panel empty-state">表示できる住宅がありません。</p>
        )}

        <footer className="footer">
          <p>
            ご家族や専門家への相談時期を検討するための参考情報です。作業の可否は専門家にご相談ください。
          </p>
          <span>DCON 2027 · チームゆきだるま</span>
        </footer>
      </main>
    </>
  );
}
