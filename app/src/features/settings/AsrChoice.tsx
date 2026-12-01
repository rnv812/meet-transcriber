/**
 * «Распознавание»: чем распознаётся речь — устройство, а для видеокарты и для
 * процессора — свой движок (Whisper или GigaAM) и своя модель. Единственное
 * место выбора; установка движка и загрузка моделей — блок «Движок и модели»
 * ниже в том же разделе.
 *
 * Ключи настроек прежние: `asr.device`, `asr.backend` + `asr.model`
 * (видеокарта), `asr.cpu_backend` + `asr.cpu_model` (процессор),
 * `asr.gigaam_model` (одна на оба устройства), `asr.language`,
 * `asr.foreign_model` — чем распознавать записи не на русском при GigaAM
 * (Whisper или GigaAM Multilingual-v2).
 *
 * GigaAM-v4: нескачанная v4 в выборе и строка «Доступна GigaAM-v4» после
 * «Не сейчас» ведут тем же маршрутом, что плашка главного окна
 * (`POST /asr/v4-offer`): загрузка, потом резидент сам меняет модель.
 *
 * Какая строка работает сейчас — по черновику устройства и по тому, годится
 * ли видеокарта (`/engine`: `cuda_ok`, `cuda_reason` — то же правило, что у
 * `asr.resolve_device`, включая движок профиля CPU).
 */

import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  type Endpoint, type EngineState, type Model, type ModelsState, GIGAAM_PREFIX, answerV4Offer, downloadModel, isGigaam,
} from "../../lib/api";
import { errorText } from "../../lib/format";
import { downloadDetail, jobFraction } from "../../lib/progress";
import type { Job } from "../../lib/types";
import { jobActive, useTrackedJobs, type TrackedJobs } from "../../state/useTrackedJob";
import { Button } from "../../ui/Button";
import { ProgressBar } from "../../ui/ProgressBar";
import { Select, type SelectOption } from "../../ui/Select";
import { fieldClass } from "./fields";
import { Row, Segmented, type Raw, type SetFn } from "./Section";

export type AsrDevice = "cuda" | "cpu";
type Backend = "faster-whisper" | "gigaam";

/** Модели GigaAM, если каталог не загрузился (имя — без префикса «gigaam/»). */
const GIGAAM_FALLBACK = [
  { name: "v3_e2e_rnnt", title: "GigaAM v3 — русский" },
  { name: "v3_e2e_ctc", title: "GigaAM v3 CTC — русский" },
  { name: "v4_rnnt", title: "GigaAM-v4 — русский" },
  { name: "v4_ctc", title: "GigaAM-v4 CTC — русский" },
];
/** Умолчание новой установки; обновившийся до ответа на предложение остаётся на v3 (резидент). */
export const DEFAULT_GIGAAM = "v4_rnnt";
/** GigaAM Multilingual-v2 — модель для записей не на русском (`asr.foreign_model`), без префикса. */
export const MULTILINGUAL = "multilingual_v2_rnnt";
const FOREIGN_WHISPER = "whisper";
/** Сколько языков знает Multilingual-v2 (остальные — Whisper). */
const MULTILINGUAL_LANGUAGES = 21;
const isV4 = (name: string) => name.startsWith("v4_");
/** «0,47 ГБ» — размер из каталога. */
const gbText = (gb: number) => `${gb.toLocaleString("ru-RU")} ГБ`;
const OTHER = "\u0000other";
/** Ширина списка модели GigaAM в строке: под самое длинное название. */
const SELECT_WIDTH = 260;

const KEYS: Record<AsrDevice, { backend: string; model: string; fallback: Backend }> = {
  cuda: { backend: "backend", model: "model", fallback: "faster-whisper" },
  cpu: { backend: "cpu_backend", model: "cpu_model", fallback: "gigaam" },
};
const TITLE: Record<AsrDevice, string> = { cuda: "Видеокарта", cpu: "Процессор" };

/** Движок устройства из черновика; «whisper.cpp» (задел, не реализован) — как Whisper. */
export function backendOf(asr: Raw[string] | undefined, device: AsrDevice): Backend {
  const raw = asr?.[KEYS[device].backend];
  return raw === "gigaam" ? "gigaam" : raw ? "faster-whisper" : KEYS[device].fallback;
}

/** Годится ли видеокарта: null — неизвестно (состояние движка не загрузилось). */
export type GpuState = { ok: boolean; reason: string | null; name: string | null } | null;

export function gpuState(engine: EngineState | null): GpuState {
  if (!engine) return null;
  // Старый резидент без cuda_ok: судим по тому, видна ли карта.
  const ok = engine.cuda_ok ?? engine.gpu.available;
  return { ok, reason: ok ? null : engine.cuda_reason ?? "видеокарта NVIDIA не найдена", name: engine.gpu.name };
}

/** Какая строка распознаёт при этом выборе устройства; null — не знаем («Авто» без состояния движка). */
export function deviceInEffect(device: string, gpu: GpuState): AsrDevice | null {
  if (device === "cpu") return "cpu";
  if (gpu === null) return device === "cuda" ? "cuda" : null;
  return gpu.ok ? "cuda" : "cpu";
}

function nowLine(device: string, gpu: GpuState, saved: boolean): string {
  const when = saved ? "Сейчас" : "После сохранения";
  const effect = deviceInEffect(device, gpu);
  if (effect === null) return `${when}: видеокарта, если она доступна, иначе процессор — состояние движка не загрузилось`;
  if (effect === "cuda") return `${when}: видеокарта${gpu?.name ? ` (${gpu.name})` : ""}`;
  if (device === "cpu") return `${when}: процессор`;
  return `${when}: процессор — видеокарта недоступна (${gpu?.reason})`;
}

/** Пояснение у строки, которая сейчас не распознаёт. */
function secondaryNote(row: AsrDevice, device: string, gpu: GpuState): string {
  if (row === "cuda") {
    if (gpu === null && device !== "cpu") return "Используется, если видеокарта доступна";
    return "Используется, если выбрать устройство «Видеокарта» или «Авто»";
  }
  if (device === "cuda") return "Используется, если выбрать устройство «Процессор»";
  return "Запасной вариант, если видеокарта недоступна";
}

// Модели faster-whisper: без GigaAM и без моделей MLX — faster-whisper их не
// загрузит (на Mac модель выбирают в MacModel, `MacAsr.tsx`).
const whisperModels = (models: ModelsState | null) =>
  (models?.items ?? []).filter((m) => m.kind === "asr" && !isGigaam(m) && m.backend !== "mlx-whisper");

export const modelTitle = (models: ModelsState | null, id: string) =>
  models?.items.find((m) => m.id === id)?.title ?? id;

/** Название модели GigaAM по имени без префикса: из каталога, иначе из запасного списка. */
export const gigaamTitle = (models: ModelsState | null, name: string) =>
  models?.items.find((m) => m.id === GIGAAM_PREFIX + name)?.title
    ?? GIGAAM_FALLBACK.find((m) => m.name === name)?.title ?? `GigaAM ${name}`;

/** «Скачать и перейти» на GigaAM-v4: идёт ли загрузка, почему не удалась, начать. */
type V4Switch = { job: Job | null; error: string | null; busy: boolean; start: (model?: string) => void };

/**
 * Переход на v4 из «Распознавания» — тем же маршрутом, что плашка главного окна. Модель уже
 * скачана — резидент переключает сразу; иначе — после загрузки. Черновик получает ту же
 * модель, чтобы «Сохранить» не вернуло прежнюю.
 */
function useV4Switch(endpoint: Endpoint, set: SetFn, jobs: TrackedJobs, track: (job: Job) => void,
  onModelsChanged?: () => void): V4Switch {
  const [target, setTarget] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const handled = useRef<string | null>(null);
  const done = useCallback((model: string) => {
    set("asr", "gigaam_model", model);
    onModelsChanged?.();
  }, [set, onModelsChanged]);
  const job = (target ? jobs[GIGAAM_PREFIX + target] : undefined)
    ?? Object.values(jobs).find((j) => j.folder.startsWith(`${GIGAAM_PREFIX}v4_`) && jobActive(j)) ?? null;
  useEffect(() => {
    if (!target || !job || jobActive(job) || handled.current === job.id) return;
    handled.current = job.id;
    if (job.state === "done") done(target);
    else if (job.state === "failed") setError(job.error || "загрузка не удалась");
  }, [target, job, done]);
  const start = (model?: string) => {
    setBusy(true);
    setError(null);
    answerV4Offer(endpoint, "accept", model).then((got) => {
      setTarget(got.model);
      if (got.state === "accepted") done(got.model);
      else if (got.job) track(got.job);
    }, (e) => setError(errorText(e))).finally(() => setBusy(false));
  };
  return { job, error, busy, start };
}

/** Строка о v4 под выбором модели GigaAM: нескачанная v4 или «Доступна GigaAM-v4» после отказа. */
function V4Line({ name, offer, models, v4, disabled }: {
  name: string; offer: string; models: ModelsState | null; v4: V4Switch; disabled?: boolean;
}) {
  const entry = models?.items.find((m) => m.id === GIGAAM_PREFIX + name);
  const loading = v4.job !== null && jobActive(v4.job);
  let text: string | null = null;
  let model: string | undefined;
  if (isV4(name) && entry && !entry.downloaded) {
    text = `GigaAM-v4 не скачана: ${gbText(entry.size_gb)}`;
    model = name;
  } else if (offer === "declined" && name.startsWith("v3_")) {
    text = "Доступна GigaAM-v4: по замерам Сбера ошибок примерно на треть меньше";
  }
  if (loading && v4.job) {
    return (
      <ProgressBar value={jobFraction(v4.job)} stageKey={v4.job.id} size="sm"
        label={v4.job.state === "queued" ? "В очереди" : "Скачивается"}
        extrapolate={v4.job.state === "running"} cap={v4.job.cap ?? 0.99}
        detail={downloadDetail(v4.job) ?? "Окно можно закрыть — загрузка продолжится"}
        ariaLabel="Загрузка GigaAM-v4" />
    );
  }
  if (!text) return null;
  return (
    <>
      <p className="asr-fallback">
        <span>{text}</span>{" "}
        <Button variant="link" disabled={disabled || v4.busy} onClick={() => v4.start(model)}>Скачать и перейти</Button>
      </p>
      {v4.error && <p className="asr-fallback" role="alert">Не скачалась: {v4.error}</p>}
    </>
  );
}

/** Пункт списка моделей: название и справа серым — скачана ли. */
function modelOption(m: Model): SelectOption {
  return { value: m.id, label: m.title, detail: m.downloaded ? "скачана" : `${m.size_gb} ГБ, не скачана` };
}

/**
 * Модель Whisper: список из каталога («скачана» / размер) и «Другая…» — id
 * модели Hugging Face или путь к папке. Каталог не загрузился — только поле.
 */
function WhisperPicker({ id, label, hint, value, models, disabled, onChange }: {
  id: string; label: string; hint?: string; value: string; models: ModelsState | null; disabled?: boolean;
  onChange: (v: string) => void;
}) {
  const options = whisperModels(models);
  const known = options.some((m) => m.id === value);
  const [other, setOther] = useState(false);
  const showOther = options.length === 0 || other || !known;
  return (
    <Row label={label} hint={hint} htmlFor={id} stack disabled={disabled}>
      <div className="asr-model">
        {options.length > 0 && (
          <Select id={id} size="sm" width="100%" value={showOther ? OTHER : value} disabled={disabled}
            options={[...options.map(modelOption), { value: OTHER, label: "Другая…", detail: "id или папка" }]}
            onChange={(v) => {
              if (v === OTHER) { setOther(true); return; }
              setOther(false);
              onChange(v);
            }} />
        )}
        {showOther && (
          <input type="text" className={fieldClass({ wide: true, mono: true })} spellCheck={false} disabled={disabled}
            id={options.length === 0 ? id : undefined}
            aria-label={options.length === 0 ? undefined : `${label}: id модели или папка`}
            placeholder="id модели на Hugging Face или путь к папке" value={value}
            onChange={(e) => onChange(e.target.value)} />
        )}
      </div>
    </Row>
  );
}

function DeviceRow({ device, draft, set, models, gpu, active, otherUsesGigaam, v4 }: {
  device: AsrDevice; draft: Raw; set: SetFn; models: ModelsState | null; gpu: GpuState;
  /** Эта строка распознаёт при выбранном устройстве. */
  active: boolean;
  otherUsesGigaam: boolean;
  v4: V4Switch;
}) {
  const uid = useId();
  const [showFallback, setShowFallback] = useState(false);
  const asr = draft.asr ?? {};
  const backend = backendOf(asr, device);
  const whisper = String(asr[KEYS[device].model] ?? "");
  const gigaam = String(asr.gigaam_model ?? DEFAULT_GIGAAM);
  const language = String(asr.language ?? "ru").trim().toLowerCase() || "ru";
  const unavailable = device === "cuda" && gpu !== null && !gpu.ok;
  const setWhisper = (v: string) => set("asr", KEYS[device].model, v);

  // Multilingual-v2 — не модель для русских встреч: её место — «Записи не на русском».
  const gigaamOptions = models?.items.filter((m) => isGigaam(m) && m.language !== "multi").map((m) => ({
    name: m.id.slice(GIGAAM_PREFIX.length), title: m.title,
  })) ?? [];
  const gigaamList = gigaamOptions.length > 0 ? gigaamOptions : GIGAAM_FALLBACK;
  const fallbackId = `${uid}-fallback`;
  const state = unavailable ? "disabled" : active ? "active" : "secondary";

  return (
    <section className={`asr-device asr-device--${state}`} role="group" aria-labelledby={`${uid}-title`}
      data-state={state} data-device={device}>
      <div className="asr-device__head">
        <span id={`${uid}-title`} className="asr-device__title">{TITLE[device]}</span>
        {active && !unavailable && <span className="badge badge--fresh">используется</span>}
      </div>
      {(unavailable || !active) && (
        <p className="asr-device__note">
          {unavailable ? `Недоступна: ${gpu?.reason}` : secondaryNote(device, String(asr.device ?? "auto"), gpu)}
        </p>
      )}
      <Segmented label="Движок" value={backend} disabled={unavailable}
        options={[
          { value: "faster-whisper", label: "Whisper" },
          { value: "gigaam", label: "GigaAM" },
        ]}
        onChange={(x) => set("asr", KEYS[device].backend, x)} />
      {backend === "faster-whisper" ? (
        <WhisperPicker id={`asr-model-${device}`} label="Модель Whisper" value={whisper} models={models}
          disabled={unavailable} onChange={setWhisper} />
      ) : (
        <>
          <Row label="Модель GigaAM" htmlFor={`asr-gigaam-${device}`} disabled={unavailable}
            hint={otherUsesGigaam ? "Одна модель GigaAM для видеокарты и процессора" : undefined}>
            <Select id={`asr-gigaam-${device}`} size="sm" width={SELECT_WIDTH} value={gigaam} disabled={unavailable}
              options={gigaamList.map((m) => ({ value: m.name, label: m.title }))}
              onChange={(v) => set("asr", "gigaam_model", v)} />
          </Row>
          <V4Line name={gigaam} offer={String(asr.v4_offer ?? "")} models={models} v4={v4} disabled={unavailable} />
          <p className="asr-fallback">
            {asr.foreign_model === MULTILINGUAL
              ? "Языки вне списка Multilingual-v2 распознаёт Whisper: "
              : language === "ru" || language === "auto"
                ? "Записи не на русском распознаёт Whisper: "
                : `Язык речи «${language}»: GigaAM его не понимает, распознаёт Whisper: `}
            <span className="asr-fallback__model">{modelTitle(models, whisper)}</span>{" "}
            <Button variant="link" disabled={unavailable} aria-expanded={showFallback} aria-controls={fallbackId}
              onClick={() => setShowFallback((v) => !v)}>
              {showFallback ? "скрыть" : "изменить"}
            </Button>
          </p>
          {showFallback && (
            <div id={fallbackId}>
              <WhisperPicker id={`asr-model-${device}`} label="Модель Whisper для записей не на русском"
                value={whisper} models={models} disabled={unavailable} onChange={setWhisper} />
            </div>
          )}
        </>
      )}
    </section>
  );
}

/**
 * «Записи не на русском» при GigaAM: Whisper или GigaAM Multilingual-v2 (21 язык). Нескачанную
 * модель выбрать нельзя — выбор остаётся Whisper, рядом размер и «Скачать»; скачалась —
 * становится выбранной. На Mac и у прежнего резидента модели в каталоге нет — строки нет.
 */
function ForeignModel({ draft, set, models, endpoint, jobs, track, onModelsChanged }: {
  draft: Raw; set: SetFn; models: ModelsState | null; endpoint: Endpoint;
  jobs: TrackedJobs; track: (job: Job) => void; onModelsChanged?: () => void;
}) {
  const uid = useId();
  const entry = models?.items.find((m) => m.id === GIGAAM_PREFIX + MULTILINGUAL) ?? null;
  const [want, setWant] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const handled = useRef<string | null>(null);
  const job = entry ? jobs[entry.id] ?? null : null;
  const loading = job !== null && jobActive(job);
  useEffect(() => {
    if (!job || jobActive(job) || handled.current === job.id) return;
    handled.current = job.id;
    if (job.state === "done") {
      onModelsChanged?.();
      if (want) { set("asr", "foreign_model", MULTILINGUAL); setWant(false); }
    } else if (job.state === "failed") {
      setError(job.error || "загрузка не удалась");
    }
  }, [job, want, set, onModelsChanged]);
  if (!entry) return null;

  const value = draft.asr?.foreign_model === MULTILINGUAL ? MULTILINGUAL : FOREIGN_WHISPER;
  const download = () => {
    setError(null);
    downloadModel(endpoint, entry.id).then(track, (e) => setError(errorText(e)));
  };
  const missing = !entry.downloaded && (want || value === MULTILINGUAL);
  return (
    <Row label="Записи не на русском" htmlFor={`${uid}-foreign`}
      hint={`GigaAM Multilingual-v2 знает ${MULTILINGUAL_LANGUAGES} язык, в том числе английский; другие языки распознаёт Whisper`}>
      <div className="asr-model">
        <Select id={`${uid}-foreign`} size="sm" width={SELECT_WIDTH} value={value}
          options={[
            { value: FOREIGN_WHISPER, label: "Whisper" },
            { value: MULTILINGUAL, label: entry.title, detail: entry.downloaded ? "скачана" : `${gbText(entry.size_gb)}, не скачана` },
          ]}
          onChange={(v) => {
            if (v === MULTILINGUAL && !entry.downloaded) { setWant(true); return; }
            setWant(false);
            set("asr", "foreign_model", v);
          }} />
        {loading && job && (
          <ProgressBar value={jobFraction(job)} stageKey={job.id} size="sm"
            label={job.state === "queued" ? "В очереди" : "Скачивается"}
            extrapolate={job.state === "running"} cap={job.cap ?? 0.99}
            detail={downloadDetail(job) ?? "Окно можно закрыть — загрузка продолжится"}
            ariaLabel={`Загрузка ${entry.title}`} />
        )}
        {!loading && error && (
          <p className="asr-fallback" role="alert">
            <span>Не скачалась: {error}</span>{" "}
            <Button variant="link" onClick={download}>Повторить</Button>
          </p>
        )}
        {!loading && !error && missing && (
          <p className="asr-fallback">
            <span>{entry.title} не скачана: {gbText(entry.size_gb)}. Пока что записи не на русском распознаёт Whisper.</span>{" "}
            <Button variant="link" onClick={download}>Скачать</Button>
          </p>
        )}
        {value === MULTILINGUAL && entry.downloaded && (
          <p className="asr-fallback">Используется для {MULTILINGUAL_LANGUAGES} языка, остальные идут через Whisper</p>
        )}
      </div>
    </Row>
  );
}

const settledNothing = () => {};

/**
 * Устройство, строки видеокарты и процессора. Состояние движка и каталог
 * моделей загружает раздел (AsrSection): они нужны и строке «Как сейчас», и
 * подбору под компьютер.
 */
export function AsrChoice({ draft, saved, set, engine, engineTried, models, help, onOpenEngine, endpoint, onModelsChanged }: {
  draft: Raw; saved: Raw; set: SetFn; help?: ReactNode;
  /** Состояние движка (`/engine`); null — не загрузилось или ещё грузится (`engineTried`). */
  engine: EngineState | null; engineTried: boolean;
  models: ModelsState | null;
  /** Прокрутить к блоку «Движок и модели» (скачать модели). */
  onOpenEngine?: () => void;
  endpoint: Endpoint;
  /** Модель скачалась или сменилась — перечитать каталог. */
  onModelsChanged?: () => void;
}) {
  const [jobs, track] = useTrackedJobs(endpoint, "download-model", settledNothing);
  const v4 = useV4Switch(endpoint, set, jobs, track, onModelsChanged);
  const asr = draft.asr ?? {};
  const device = String(asr.device ?? "auto");
  const gpu = gpuState(engine);
  const effect = deviceInEffect(device, gpu);
  const isSaved = device === String(saved.asr?.device ?? "auto");
  return (
    <>
      <Segmented label="Устройство" help={help} value={device}
        hint={<>
          Авто — видеокарта, если она доступна, иначе процессор
          {(engineTried || device !== "auto") && <span className="asr-now" role="status">{nowLine(device, gpu, isSaved)}</span>}
        </>}
        options={[
          { value: "auto", label: "Авто" },
          { value: "cuda", label: "Видеокарта" },
          { value: "cpu", label: "Процессор" },
        ]}
        onChange={(v) => set("asr", "device", v)} />
      <p className="muted sdesc asr-intro">
        GigaAM понимает только русский, зато распознаёт в несколько раз быстрее. Whisper понимает и другие языки,
        точнее пишет английские термины и учитывает список терминов распознавания.
        {onOpenEngine && <>{" "}Скачать и удалить модели можно ниже, в блоке{" "}
          <Button variant="link" onClick={onOpenEngine}>«Модели речи на компьютере»</Button>.</>}
      </p>
      {(["cuda", "cpu"] as const).map((d) => (
        <DeviceRow key={d} device={d} draft={draft} set={set} models={models} gpu={gpu} active={effect === d}
          otherUsesGigaam={backendOf(asr, d === "cuda" ? "cpu" : "cuda") === "gigaam"} v4={v4} />
      ))}
      {(backendOf(asr, "cuda") === "gigaam" || backendOf(asr, "cpu") === "gigaam") && (
        <ForeignModel draft={draft} set={set} models={models} endpoint={endpoint} jobs={jobs} track={track}
          onModelsChanged={onModelsChanged} />
      )}
    </>
  );
}
