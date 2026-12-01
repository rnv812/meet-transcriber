import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { Model, ModelsState } from "../../lib/api";
import type { Job } from "../../lib/types";
import { AsrChoice, DEFAULT_GIGAAM } from "./AsrChoice";
import type { Raw } from "./Section";

const h = vi.hoisted(() => ({ answerV4Offer: vi.fn(), downloadModel: vi.fn(), getJobs: vi.fn() }));
vi.mock("../../lib/api", async (orig) => ({
  ...(await orig<typeof import("../../lib/api")>()),
  answerV4Offer: h.answerV4Offer, downloadModel: h.downloadModel, getJobs: h.getJobs,
}));

const ep = { base: "/api", token: null };
const MULTI = "gigaam/multilingual_v2_rnnt";

const item = (over: Partial<Model>): Model => ({
  id: "x", kind: "asr", title: "x", note: "", size_gb: 1, downloaded: false, size_on_disk: 0,
  selected: false, blocked: false, ...over,
});

function catalogue(over: { v4?: boolean; multi?: boolean } = {}): ModelsState {
  return {
    items: [
      item({ id: "large-v3", backend: "faster-whisper", title: "Whisper large-v3 — русский fine-tune", downloaded: true, language: "ru" }),
      item({ id: "gigaam/v3_e2e_rnnt", backend: "gigaam", title: "GigaAM v3 — русский", size_gb: 0.45, downloaded: true, language: "ru" }),
      item({ id: "gigaam/v3_e2e_ctc", backend: "gigaam", title: "GigaAM v3 CTC — русский", size_gb: 0.44, language: "ru" }),
      item({ id: "gigaam/v4_rnnt", backend: "gigaam", title: "GigaAM-v4 — русский", size_gb: 0.49, downloaded: Boolean(over.v4), language: "ru" }),
      item({ id: "gigaam/v4_ctc", backend: "gigaam", title: "GigaAM-v4 CTC — русский", size_gb: 0.47, language: "ru" }),
      item({ id: MULTI, backend: "gigaam", title: "GigaAM Multilingual-v2", size_gb: 1.47, downloaded: Boolean(over.multi), language: "multi" }),
    ],
    cache: "C:\\hf", token: true, selected: "large-v3", can_download: true, can_download_gigaam: true,
    gigaam_cache: "C:\\gigaam",
  };
}

const job = (folder: string, state: Job["state"], error?: string): Job =>
  ({ id: `j-${folder}`, kind: "download-model", folder, state, error } as Job);

/** Окно настроек в миниатюре: черновик в состоянии, `set` его меняет. */
function Harness({ asr, models, onSet, onModelsChanged }: {
  asr: Record<string, unknown>; models: ModelsState; onSet?: (k: string, v: unknown) => void; onModelsChanged?: () => void;
}) {
  const [draft, setDraft] = useState<Raw>({ asr: { device: "cpu", cpu_backend: "gigaam", cpu_model: "large-v3", language: "ru", ...asr } });
  return (
    <AsrChoice draft={draft} saved={draft} engine={null} engineTried models={models} endpoint={ep}
      onModelsChanged={onModelsChanged}
      set={(group, key, value) => {
        onSet?.(key, value);
        setDraft((cur) => ({ ...cur, [group]: { ...(cur[group] ?? {}), [key]: value } }));
      }} />
  );
}

const cpuRow = () => screen.getByRole("group", { name: "Процессор" });

async function choose(combo: HTMLElement, name: string | RegExp) {
  await userEvent.click(combo);
  await userEvent.click(screen.getByRole("option", { name }));
}

beforeEach(() => {
  h.answerV4Offer.mockReset();
  h.downloadModel.mockReset();
  h.getJobs.mockReset();
  h.getJobs.mockResolvedValue({ items: [] });
});

// --- GigaAM-v4 ----------------------------------------------------------------

test("новая установка: модель GigaAM по умолчанию — v4", () => {
  expect(DEFAULT_GIGAAM).toBe("v4_rnnt");
  render(<Harness asr={{}} models={catalogue({ v4: true })} />);
  expect(within(cpuRow()).getByRole("combobox", { name: "Модель GigaAM" })).toHaveTextContent("GigaAM-v4 — русский");
});

test("выбрана нескачанная v4: размер и «Скачать и перейти» тем же маршрутом, что плашка", async () => {
  h.answerV4Offer.mockResolvedValue({ state: "pending", model: "v4_ctc", size: 1, downloaded: false,
    job: job("gigaam/v4_ctc", "running"), error: null });
  render(<Harness asr={{ gigaam_model: "v3_e2e_rnnt", v4_offer: "pending" }} models={catalogue()} />);
  await choose(within(cpuRow()).getByRole("combobox", { name: "Модель GigaAM" }), /^GigaAM-v4 CTC/);
  const row = cpuRow();
  expect(row).toHaveTextContent("GigaAM-v4 не скачана: 0,47 ГБ");
  await userEvent.click(within(row).getByRole("button", { name: "Скачать и перейти" }));
  expect(h.answerV4Offer).toHaveBeenCalledWith(ep, "accept", "v4_ctc");
  expect(await within(cpuRow()).findByLabelText("Загрузка GigaAM-v4")).toBeInTheDocument();
});

test("после отказа у модели — «Доступна GigaAM-v4»; согласие оттуда переключает модель", async () => {
  h.answerV4Offer.mockResolvedValue({ state: "accepted", model: "v4_rnnt", size: 1, downloaded: true, job: null, error: null });
  const set = vi.fn();
  const changed = vi.fn();
  render(<Harness asr={{ gigaam_model: "v3_e2e_rnnt", v4_offer: "declined" }} models={catalogue()} onSet={set}
    onModelsChanged={changed} />);
  const row = cpuRow();
  expect(row).toHaveTextContent("Доступна GigaAM-v4");
  await userEvent.click(within(row).getByRole("button", { name: "Скачать и перейти" }));
  expect(h.answerV4Offer).toHaveBeenCalledWith(ep, "accept", undefined);
  await vi.waitFor(() => expect(set).toHaveBeenCalledWith("gigaam_model", "v4_rnnt"));
  expect(changed).toHaveBeenCalled();
});

test("за время загрузки v4 выбрали другую модель — по её окончании выбор не меняется", async () => {
  h.answerV4Offer.mockResolvedValue({ state: "pending", model: "v4_ctc", size: 1, downloaded: false,
    job: job("gigaam/v4_ctc", "running"), error: null });
  const set = vi.fn();
  const changed = vi.fn();
  render(<Harness asr={{ gigaam_model: "v3_e2e_rnnt", v4_offer: "pending" }} models={catalogue()} onSet={set}
    onModelsChanged={changed} />);
  const combo = within(cpuRow()).getByRole("combobox", { name: "Модель GigaAM" });
  await choose(combo, /^GigaAM-v4 CTC/);
  await userEvent.click(within(cpuRow()).getByRole("button", { name: "Скачать и перейти" }));
  expect(await within(cpuRow()).findByLabelText("Загрузка GigaAM-v4")).toBeInTheDocument();
  await choose(combo, /^GigaAM v3 CTC/);
  set.mockClear();
  h.getJobs.mockResolvedValue({ items: [job("gigaam/v4_ctc", "done")] });
  await vi.waitFor(() => expect(changed).toHaveBeenCalled(), { timeout: 4000 });
  expect(set).not.toHaveBeenCalledWith("gigaam_model", "v4_ctc");
  expect(combo).toHaveTextContent("GigaAM v3 CTC");
});

test("пока предложение ждёт ответа или принято — строки «Доступна» нет", () => {
  render(<Harness asr={{ gigaam_model: "v3_e2e_rnnt", v4_offer: "pending" }} models={catalogue()} />);
  expect(cpuRow()).not.toHaveTextContent("Доступна GigaAM-v4");
});

// --- Multilingual-v2 ------------------------------------------------------------

test("Multilingual-v2 — в списке для записей не на русском, но не в списке русской модели", async () => {
  render(<Harness asr={{ gigaam_model: "v4_rnnt" }} models={catalogue({ v4: true })} />);
  await userEvent.click(within(cpuRow()).getByRole("combobox", { name: "Модель GigaAM" }));
  expect(screen.queryByRole("option", { name: /Multilingual/ })).toBeNull();
  await userEvent.keyboard("{Escape}");
  await userEvent.click(screen.getByRole("combobox", { name: "Записи не на русском" }));
  expect(screen.getByRole("option", { name: /^Whisper/ })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: /^GigaAM Multilingual-v2/ })).toHaveTextContent("1,47 ГБ, не скачана");
});

test("нескачанная Multilingual-v2: выбор остаётся Whisper, «Скачать», ход, потом выбрана", async () => {
  const set = vi.fn();
  h.downloadModel.mockResolvedValue(job(MULTI, "running"));
  const { rerender } = render(<Harness asr={{}} models={catalogue()} onSet={set} />);
  const combo = screen.getByRole("combobox", { name: "Записи не на русском" });
  await choose(combo, /^GigaAM Multilingual-v2/);
  expect(set).not.toHaveBeenCalledWith("foreign_model", expect.anything());
  expect(combo).toHaveTextContent("Whisper");
  expect(screen.getByText(/Multilingual-v2 не скачана: 1,47 ГБ/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Скачать" }));
  expect(h.downloadModel).toHaveBeenCalledWith(ep, MULTI);
  expect(await screen.findByLabelText("Загрузка GigaAM Multilingual-v2")).toBeInTheDocument();

  h.getJobs.mockResolvedValue({ items: [job(MULTI, "done")] });
  rerender(<Harness asr={{}} models={catalogue({ multi: true })} onSet={set} />);
  await vi.waitFor(() => expect(set).toHaveBeenCalledWith("foreign_model", "multilingual_v2_rnnt"), { timeout: 4000 });
});

test("ошибка загрузки Multilingual-v2 — текст и «Повторить»", async () => {
  h.downloadModel.mockResolvedValue(job(MULTI, "running"));
  render(<Harness asr={{}} models={catalogue()} />);
  await choose(screen.getByRole("combobox", { name: "Записи не на русском" }), /^GigaAM Multilingual-v2/);
  await userEvent.click(screen.getByRole("button", { name: "Скачать" }));
  h.getJobs.mockResolvedValue({ items: [{ ...job(MULTI, "failed"), error: "нет связи" }] });
  expect(await screen.findByText("Не скачалась: нет связи", {}, { timeout: 4000 })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Повторить" })).toBeInTheDocument();
});

test("готовая и выбранная Multilingual-v2 — подпись о 21 языке", () => {
  render(<Harness asr={{ foreign_model: "multilingual_v2_rnnt" }} models={catalogue({ multi: true })} />);
  expect(screen.getByRole("combobox", { name: "Записи не на русском" })).toHaveTextContent("GigaAM Multilingual-v2");
  expect(screen.getByText("Используется для 21 языка, остальные идут через Whisper")).toBeInTheDocument();
});

test("без Multilingual-v2 в каталоге (Mac, прежний резидент) строки нет", () => {
  const models = catalogue();
  models.items = models.items.filter((m) => m.id !== MULTI);
  render(<Harness asr={{}} models={models} />);
  expect(screen.queryByRole("combobox", { name: "Записи не на русском" })).toBeNull();
});
