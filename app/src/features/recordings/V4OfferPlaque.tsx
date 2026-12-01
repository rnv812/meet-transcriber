/**
 * Разовое предложение перейти на GigaAM-v4 — плашка вверху списка записей главного окна
 * (`GET /asr/v4-offer`). Видна обновившимся, пока предложение ждёт ответа («pending»):
 * «Скачать и перейти» ставит загрузку модели, по её окончании резидент сам переключает
 * распознавание на v4; «Не сейчас» запоминается, перейти позже можно в «Распознавании».
 *
 * Состояния: предложение; загрузка (ход — прежним `useTrackedJobs`, кнопки заблокированы;
 * загрузка идёт в резиденте и переживает закрытие окна — открытое снова окно подхватывает
 * её); ошибка (текст и «Повторить»); успех — плашка исчезает, разовое уведомление
 * «Расшифровки идут на GigaAM-v4». Готовые записи не перерасшифровываются.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { answerV4Offer, getV4Offer, type Endpoint, type V4Offer } from "../../lib/api";
import { errorText } from "../../lib/format";
import { downloadDetail, jobFraction } from "../../lib/progress";
import { jobActive, useTrackedJobs } from "../../state/useTrackedJob";
import { Button } from "../../ui/Button";
import { ProgressBar } from "../../ui/ProgressBar";
import { Toast, ToastAnnouncer } from "../../ui/Toast";
import "./v4-offer.css";

export const V4_OFFER_TEXT = "Новая модель распознавания GigaAM-v4: по замерам Сбера ошибок примерно на треть меньше";
export const V4_DONE_TEXT = "Расшифровки идут на GigaAM-v4";
/** Сколько висит уведомление об успехе (пока на нём указатель или фокус — не закрывается). */
export const V4_TOAST_MS = 8000;

const MB = 1024 ** 2;
const GB = 1024 ** 3;

/** «464 МБ» / «1,5 ГБ» — размер загрузки. */
export function sizeText(bytes: number): string {
  if (bytes >= GB) return `${(bytes / GB).toLocaleString("ru-RU", { maximumFractionDigits: 1 })} ГБ`;
  return `${Math.max(1, Math.round(bytes / MB))} МБ`;
}

export function V4OfferPlaque({ endpoint }: { endpoint: Endpoint | null }) {
  return endpoint ? <Plaque endpoint={endpoint} /> : null;
}

function Plaque({ endpoint }: { endpoint: Endpoint }) {
  const [offer, setOffer] = useState<V4Offer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [hold, setHold] = useState(false);
  /** Шла загрузка из этой плашки: её конец с «accepted» — повод для уведомления. */
  const waiting = useRef(false);

  const load = useCallback(async () => {
    try {
      const got = await getV4Offer(endpoint);
      setOffer(got);
      if (got.state === "accepted" && waiting.current) setDone(true);
      if (got.job === null || !jobActive(got.job)) waiting.current = false;
      setError(got.error);
    } catch {
      // Старый резидент без предложения (404) или нет связи — плашки нет.
    }
  }, [endpoint]);

  const [jobs, track] = useTrackedJobs(endpoint, "download-model", load);

  useEffect(() => { void load(); }, [load]);
  // Загрузка уже идёт (окно открыли заново) — показать её ход.
  const running = offer?.job ?? null;
  useEffect(() => {
    if (running && jobActive(running)) { waiting.current = true; track(running); }
  }, [running, track]);

  useEffect(() => {
    if (!done || hold) return;
    const timer = setTimeout(() => setDone(false), V4_TOAST_MS);
    return () => clearTimeout(timer);
  }, [done, hold]);

  const answer = async (what: "accept" | "decline") => {
    setBusy(true);
    setError(null);
    try {
      const got = await answerV4Offer(endpoint, what);
      if (got.job && jobActive(got.job)) { waiting.current = true; track(got.job); }
      setOffer(got);
      if (what === "accept" && got.state === "accepted") setDone(true);
      setError(got.error);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  const toast = done ? (
    <>
      <ToastAnnouncer n={1} text={V4_DONE_TEXT} />
      <Toast text={V4_DONE_TEXT} onClose={() => setDone(false)} onHold={setHold} />
    </>
  ) : null;
  if (!offer || offer.state !== "pending") return toast;

  const job = jobs[`gigaam/${offer.model}`] ?? offer.job;
  const loading = Boolean(job && jobActive(job));
  return (
    <div className="v4-offer" role="region" aria-label="Предложение: новая модель распознавания">
      <span className="v4-offer__text">
        {V4_OFFER_TEXT}{" "}
        <span className="v4-offer__size">— загрузка {sizeText(offer.size)}</span>
      </span>
      <span className="v4-offer__actions">
        <Button variant="primary" size="sm" flat onClick={() => void answer("accept")} disabled={busy || loading}>
          {error && !loading ? "Повторить" : "Скачать и перейти"}
        </Button>
        <Button variant="ghost" size="sm" onClick={() => void answer("decline")} disabled={busy || loading}>
          Не сейчас
        </Button>
      </span>
      {loading && job && (
        <div className="v4-offer__progress">
          <ProgressBar value={jobFraction(job)} stageKey={job.id} size="sm"
            label={job.state === "queued" ? "В очереди" : "Скачивается"}
            extrapolate={job.state === "running"} cap={job.cap ?? 0.99}
            detail={downloadDetail(job) ?? "Окно можно закрыть — загрузка продолжится"}
            ariaLabel="Загрузка GigaAM-v4" />
        </div>
      )}
      {error && !loading && <div className="v4-offer__error" role="alert">Не удалось скачать: {error}</div>}
      {toast}
    </div>
  );
}
