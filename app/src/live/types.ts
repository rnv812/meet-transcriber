/**
 * Что ещё догружается, когда ассистент уже готов (`loading`): панель открыта
 * и принимает сообщения сразу, а распознавание, голоса и агент догоняют
 * (ассистент — `AssistState.loading_view`, резидент — `status().loading`).
 * У каждой части — «грузится», «готово» или «ошибка» с причиной; части,
 * которых в этом сеансе нет (голоса выключены), не приходят.
 */

import type { FeedItem } from "./chatModel";

/**
 * Текст дорожки, который ещё произносится (`event: line_partial`, поток
 * GigaAM-v4): по строке на дорожку (`sys`, `mic`), подписан так же, как
 * итоговая строка; пустой `text` — убрать. В ленту строк не входит.
 */
export type LinePartial = { track: string; speaker: string; text: string; t: number | null };

/** Частичные строки после события: дорожка с новым текстом — в конец (свежая — последней). */
export function nextPartial(cur: LinePartial[], p: LinePartial): LinePartial[] {
  const rest = cur.filter((x) => x.track !== p.track);
  return p.text ? [...rest, p] : rest.length === cur.length ? cur : rest;
}

export type LoadingState = "loading" | "ready" | "error";
export type LoadingPart = { state: LoadingState; error?: string };
export type Loading = { asr?: LoadingPart; voices?: LoadingPart; agent?: LoadingPart };
/** Поле `loading` у состояния ассистента и статуса резидента (старые его не присылают). */
export type WithLoading = { loading?: Loading | null };

const PARTS = ["asr", "voices", "agent"] as const;
type PartName = (typeof PARTS)[number];
const STATES: readonly string[] = ["loading", "ready", "error"];

/** Что грузится — словами, в порядке частей. */
const LOADING_WORDS: Record<PartName, string> = { asr: "распознавание", voices: "голоса", agent: "агент" };
/** Часть не загрузилась — строка с причиной. */
const FAILED_WORDS: Record<PartName, string> = {
  asr: "Распознавание не загрузилось", voices: "Голоса не загрузились", agent: "Агент не подключился",
};

/** Пустая лента расшифровки, пока модель распознавания грузится. */
export const ASR_LOADING = "Распознавание загружается, текст появится, когда модель будет готова";
/** Подсказка у строки ввода, пока агент подключается. */
export const AGENT_CONNECTING = "Агент подключается — сообщение уйдёт, как только он будет готов";
/** Пометка отправленного сообщения, которое ещё не ушло агенту. */
export const WAITING_MARK = "ждёт агента";

/** `loading` из ответа — только понятные части; нет ни одной — null. */
export function loadingOf(raw: unknown): Loading | null {
  if (!raw || typeof raw !== "object") return null;
  const out: Loading = {};
  for (const name of PARTS) {
    const part = (raw as Record<string, unknown>)[name];
    if (!part || typeof part !== "object") continue;
    const { state, error } = part as { state?: unknown; error?: unknown };
    if (typeof state !== "string" || !STATES.includes(state)) continue;
    out[name] = { state: state as LoadingState, ...(typeof error === "string" && error ? { error } : {}) };
  }
  return Object.keys(out).length ? out : null;
}

export const partLoading = (part: LoadingPart | undefined) => part?.state === "loading";
export const partFailed = (part: LoadingPart | undefined) => part?.state === "error";

/**
 * Строки состояния старта: «Загружается: распознавание, агент» и по строке
 * на каждую часть с ошибкой («Голоса не загрузились: причина»). Всё готово
 * (или полей нет) — пусто.
 */
export function loadingLines(loading: Loading | null | undefined): { text: string; error: boolean }[] {
  if (!loading) return [];
  const busy = PARTS.filter((name) => partLoading(loading[name])).map((name) => LOADING_WORDS[name]);
  const out: { text: string; error: boolean }[] = [];
  if (busy.length) out.push({ text: `Загружается: ${busy.join(", ")}`, error: false });
  for (const name of PARTS) {
    const part = loading[name];
    if (partFailed(part)) out.push({ text: part?.error ? `${FAILED_WORDS[name]}: ${part.error}` : FAILED_WORDS[name], error: true });
  }
  return out;
}

/**
 * Сообщения человека, которые ещё не ушли агенту: после последнего сообщения
 * агента в ленте (ход по ним не начался). Отправляемые (`outgoing`) — тоже.
 */
export function waitingForAgent(items: FeedItem[]): string[] {
  const out: string[] = [];
  for (const it of items) {
    if (it.type === "outgoing") {
      out.push(`out:${it.out.client_id}`);
    } else if (it.message.kind === "agent") {
      out.length = 0;
    } else if (it.message.kind === "user" && it.message.via !== "command") {
      out.push(it.message.id);
    }
  }
  return out;
}
