import { useCallback, useEffect, useState } from "react";
import { Check, Copy, FolderOpen, RefreshCw } from "lucide-react";
import { type Endpoint, type ProcessRow, type ProcessStats, getDiagnostics, getProcessStats } from "../../lib/api";
import { plural } from "../../lib/format";
import { IS_MAC, OS_TEXT } from "../../lib/platform";
import { inTauri, openFolder, openPrivacyPane } from "../../lib/shell";
import { Button } from "../../ui/Button";
import { IconButton } from "../../ui/IconButton";
import { Loading } from "../../ui/Loading";
import { PermissionRows } from "./PermissionRows";
import { PathText, Row } from "./Section";

export type Diagnostics = {
  watch_log?: string[];
  record_log?: string[];
  folder?: string | null;
  paths?: Record<string, string>;
  dev_mode?: boolean;
};

/** Подписи путей из `/diagnostics`; неизвестный ключ показывается как есть. */
const PATH_LABELS: Record<string, string> = {
  data_dir: "Папка данных",
  recordings: "Папка записей",
  config: "Файл настроек",
  watch_log: "Журнал автозаписи",
};

/** Папки можно открыть в проводнике (в приложении); файлы — только скопировать путь. */
const FOLDERS = new Set(["data_dir", "recordings"]);

function CopyPath({ path, label }: { path: string; label: string }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(path);
      setDone(true);
      window.setTimeout(() => setDone(false), 1500);
    } catch {
      /* буфер недоступен — путь виден текстом */
    }
  };
  return <IconButton icon={done ? Check : Copy} label={done ? "Скопировано" : `Копировать путь: ${label}`}
    tooltip={done ? "Скопировано" : "Копировать путь"} onClick={() => void copy()} />;
}

/** Порядок строк таблицы процессов — по виду роли из ответа резидента; внутри вида — как прислал резидент. */
const KIND_ORDER = ["window", "resident", "assist", "jobs", "agent", "mcp", "webview"];
/** Раз в сколько опрашивать процессы, пока раздел открыт и окно видно. */
const POLL_MS = 2000;
const MB = 1024 * 1024;
const PROCESSES = "Процессы Meet";

const rank = (row: ProcessRow) => {
  const i = KIND_ORDER.indexOf(row.kind);
  return i < 0 ? KIND_ORDER.length : i;
};
const memoryText = (bytes: number) => `${Math.round(bytes / MB)} МБ`;
/** Процессор: первый замер без прошлого — прочерк. */
const cpuText = (cpu: number | null) => (cpu === null ? "—" : `${cpu.toFixed(1).replace(".", ",")} %`);

/**
 * Опрос `/diagnostics/processes` раз в 2 с, пока раздел смонтирован и окно видно;
 * свёрнутое окно опрос останавливает, показанное — возобновляет сразу. Ошибка не
 * прячет прошлую таблицу и повторяется в тот же срок.
 */
function useProcessStats(endpoint: Endpoint) {
  const [stats, setStats] = useState<ProcessStats | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    let busy = false;
    let timer: number | undefined;
    const hidden = () => document.visibilityState === "hidden";
    const run = () => {
      timer = undefined;
      if (!alive || busy || hidden()) return;
      busy = true;
      getProcessStats(endpoint)
        .then((s) => { if (alive) { setStats(s); setFailed(false); } })
        .catch(() => { if (alive) setFailed(true); })
        .finally(() => {
          busy = false;
          if (alive && !hidden()) timer = window.setTimeout(run, POLL_MS);
        });
    };
    const onVisibility = () => {
      if (hidden()) {
        window.clearTimeout(timer);
        timer = undefined;
      } else if (timer === undefined) run();
    };
    run();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      alive = false;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [endpoint]);
  return { stats, failed };
}

/** Память и процессор процессов Meet по ролям, с итоговой строкой. */
function ProcessTable({ endpoint }: { endpoint: Endpoint }) {
  const { stats, failed } = useProcessStats(endpoint);
  // sort стабилен: внутри одного вида (нейросети) порядок — как у резидента.
  const rows = stats ? [...stats.items].sort((a, b) => rank(a) - rank(b)) : [];
  return (
    <Row label={PROCESSES} hint="Память и нагрузка на процессор, обновляется каждые 2 секунды" stack>
      <div className="scroll-x mtable-wrap">
        {failed && <p className="error" role="status">Не удалось получить данные</p>}
        {stats ? (
          <table className="tbl mtable" aria-label={PROCESSES}>
            <thead>
              <tr>
                <th scope="col">Процесс</th>
                <th scope="col" className="mtable__c">Память</th>
                <th scope="col" className="mtable__c">Процессор</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={`${r.kind}:${r.role}`} aria-label={r.role}>
                  <td className="mtable__model">
                    <span className="mtable__name">{r.role}</span>
                    {r.count > 1 && (
                      <span className="mtable__sub">{r.count} {plural(r.count, "процесс", "процесса", "процессов")}</span>
                    )}
                  </td>
                  <td className="mtable__c">{memoryText(r.memory)}</td>
                  <td className="mtable__c">{cpuText(r.cpu)}</td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr aria-label="Всего">
                <td className="mtable__model"><span className="mtable__name">Всего</span></td>
                <td className="mtable__c">{memoryText(stats.total.memory)}</td>
                <td className="mtable__c">{cpuText(stats.total.cpu)}</td>
              </tr>
            </tfoot>
          </table>
        ) : !failed && <Loading label="Считаю процессы…" />}
        {IS_MAC && (
          <span className="mtable__foot muted">
            Встроенный браузер окна (WebKit) на macOS работает отдельными системными процессами, поэтому его в таблице нет
          </span>
        )}
      </div>
    </Row>
  );
}

export function DiagnosticsPane({ endpoint }: { endpoint: Endpoint }) {
  const [data, setData] = useState<Diagnostics | null>(null);
  const [tried, setTried] = useState(false);
  const load = useCallback(
    () => getDiagnostics(endpoint, 200).then((d) => setData(d as Diagnostics)).catch(() => setData(null))
      .finally(() => setTried(true)),
    [endpoint],
  );
  useEffect(() => { void load(); }, [load]);
  if (!data) return tried ? <p className="muted">Нет данных.</p> : <Loading label="Загружаю сведения…" />;
  return (
    <>
      {Object.entries(data.paths ?? {}).map(([name, path]) => {
        const label = PATH_LABELS[name] ?? name;
        return (
          <div className="srow" key={name}>
            <div className="srow__text"><span className="srow__label">{label}</span></div>
            <div className="srow__control">
              <span className="folder">
                <PathText path={path} />
                <CopyPath path={path} label={label} />
                {inTauri() && FOLDERS.has(name) && (
                  <IconButton icon={FolderOpen} label={`Открыть: ${label}`} tooltip={`Открыть в ${OS_TEXT.fileManager}`}
                    onClick={() => openFolder(path)} />
                )}
              </span>
            </div>
          </div>
        );
      })}
      <div className="srow">
        <div className="srow__text"><span className="srow__label">Режим</span></div>
        <div className="srow__control">
          <span className="badge badge--plain">{data.dev_mode ? "Запуск из репозитория" : "Установленное приложение"}</span>
        </div>
      </div>
      <ProcessTable endpoint={endpoint} />
      {/* macOS: те же строки, что в шаге мастера «Разрешения». */}
      {IS_MAC && <PermissionRows endpoint={endpoint} />}
      {IS_MAC && inTauri() && (
        // Разрешены ли уведомления, оболочка не знает: плагин уведомлений на
        // компьютере всегда отвечает «разрешены». Ведём туда, где это видно.
        <div className="srow">
          <div className="srow__text">
            <span className="srow__label">Уведомления</span>
            <span className="srow__hint">Начало и конец записи, готовая расшифровка; разрешены ли они, видно в «Системных настройках»</span>
          </div>
          <div className="srow__control">
            <Button onClick={() => void openPrivacyPane("notifications")}>Открыть настройки уведомлений</Button>
          </div>
        </div>
      )}
      <div className="diag__logs-head">
        <h3 className="shead">Журнал автозаписи</h3>
        <Button variant="ghost" icon={RefreshCw} onClick={load}>Обновить журналы</Button>
      </div>
      <pre className="log">{(data.watch_log ?? []).slice(-120).join("\n") || "Журнал пуст"}</pre>
      <h3 className="shead">Журнал записи{data.folder ? ` — ${data.folder}` : ""}</h3>
      <pre className="log">{(data.record_log ?? []).join("\n") || "Журнал пуст"}</pre>
    </>
  );
}
