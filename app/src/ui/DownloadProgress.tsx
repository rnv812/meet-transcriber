/**
 * Ход загрузки модели полоской: «В очереди» / «Скачивается», справа — сколько
 * скачано (`downloadDetail`), пока размер неизвестен — что окно можно закрыть.
 * Между событиями резидента полоска продлевается по темпу до `cap`.
 */

import { downloadDetail, jobFraction } from "../lib/progress";
import type { Job } from "../lib/types";
import { ProgressBar } from "./ProgressBar";

export function DownloadProgress({ job, ariaLabel }: { job: Job; ariaLabel: string }) {
  return (
    <ProgressBar value={jobFraction(job)} stageKey={job.id} size="sm"
      label={job.state === "queued" ? "В очереди" : "Скачивается"}
      extrapolate={job.state === "running"} cap={job.cap ?? 0.99}
      detail={downloadDetail(job) ?? "Окно можно закрыть — загрузка продолжится"}
      ariaLabel={ariaLabel} />
  );
}
