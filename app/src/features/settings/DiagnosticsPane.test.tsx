/** «Настройки → Диагностика» на Windows: строк macOS (разрешения, уведомления) нет, резидент о разрешениях не спрашивается. */

import { act, render, screen, within } from "@testing-library/react";
import * as api from "../../lib/api";
import { DiagnosticsPane } from "./DiagnosticsPane";

const flags = vi.hoisted(() => ({ mac: false }));

vi.mock("../../lib/platform", async (orig) => {
  const real = await orig<typeof import("../../lib/platform")>();
  return { ...real, get IS_MAC() { return flags.mac; } };
});

vi.mock("../../lib/shell", async (orig) => ({
  ...(await orig<typeof import("../../lib/shell")>()),
  inTauri: () => true,
}));

vi.mock("../../lib/api", async (orig) => ({
  ...(await orig<typeof import("../../lib/api")>()),
  getDiagnostics: vi.fn(),
  getPermissions: vi.fn(),
  getProcessStats: vi.fn(),
}));

const ep = { base: "/api", token: null };
const MB = 1024 * 1024;

const row = (kind: string, role: string, memoryMb: number, cpu: number | null, count = 1) =>
  ({ kind, role, count, memory: memoryMb * MB, cpu });

/** Ответ резидента в «перемешанном» порядке: окно обязано расставить строки само. */
const first = {
  items: [
    row("jobs", "Задачи", 900, null),
    row("agent", "Нейросеть: Codex", 150, null),
    row("webview", "Встроенный браузер окна", 120.4, null, 3),
    row("window", "Окно", 80, null),
    row("resident", "Служба Meet", 200.6, null),
    row("assist", "Ассистент", 300, null),
  ],
  total: { count: 8, memory: 1751 * MB, cpu: null },
};

beforeEach(() => {
  vi.clearAllMocks();
  flags.mac = false;
  vi.mocked(api.getDiagnostics).mockResolvedValue({ watch_log: [], record_log: [], paths: {}, dev_mode: false });
  vi.mocked(api.getProcessStats).mockResolvedValue({ items: [], total: { count: 0, memory: 0, cpu: null } });
});

afterEach(() => {
  vi.useRealTimers();
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
});

/** Дождаться ответов и отрисовки при поддельных часах. */
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await vi.advanceTimersByTimeAsync(0); });
const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

const rowNames = () => within(screen.getByRole("table", { name: "Процессы Meet" }))
  .getAllByRole("row").map((r) => r.getAttribute("aria-label")).filter(Boolean);

const cells = (name: string) => within(screen.getByRole("row", { name })).getAllByRole("cell")
  .slice(1).map((c) => c.textContent);

test("на Windows разрешений macOS нет", async () => {
  render(<DiagnosticsPane endpoint={ep} />);
  expect(await screen.findByText("Установленное приложение")).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "Микрофон" })).toBeNull();
  expect(api.getPermissions).not.toHaveBeenCalled();
});

test("Windows: строки об уведомлениях macOS нет", async () => {
  render(<DiagnosticsPane endpoint={ep} />);
  expect(await screen.findByText("Установленное приложение")).toBeInTheDocument();
  expect(screen.queryByText("Уведомления")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Открыть настройки уведомлений" })).not.toBeInTheDocument();
});

test("процессы: постоянный порядок ролей, целые МБ, первый ответ — прочерк в процессоре, итог", async () => {
  vi.useFakeTimers();
  vi.mocked(api.getProcessStats).mockResolvedValue(first);
  render(<DiagnosticsPane endpoint={ep} />);
  await settle();
  expect(rowNames()).toEqual([
    "Окно", "Служба Meet", "Ассистент", "Задачи", "Нейросеть: Codex", "Встроенный браузер окна", "Всего",
  ]);
  expect(cells("Служба Meet")).toEqual(["201 МБ", "—"]);
  expect(cells("Всего")).toEqual(["1751 МБ", "—"]);
  expect(within(screen.getByRole("row", { name: "Встроенный браузер окна" })).getByText("3 процесса")).toBeInTheDocument();
  // Второй замер через 2 с — уже с процессором.
  vi.mocked(api.getProcessStats).mockResolvedValue({
    items: first.items.map((i) => ({ ...i, cpu: i.kind === "resident" ? 2.5 : 0 })),
    total: { ...first.total, cpu: 2.5 },
  });
  await tick(2000);
  expect(api.getProcessStats).toHaveBeenCalledTimes(2);
  expect(cells("Служба Meet")).toEqual(["201 МБ", "2,5 %"]);
  expect(cells("Всего")).toEqual(["1751 МБ", "2,5 %"]);
});

test("ошибка маршрута — строка над таблицей и повтор через 2 с", async () => {
  vi.useFakeTimers();
  vi.mocked(api.getProcessStats).mockRejectedValueOnce(new Error("500"));
  vi.mocked(api.getProcessStats).mockResolvedValue(first);
  render(<DiagnosticsPane endpoint={ep} />);
  await settle();
  expect(screen.getByText("Не удалось получить данные")).toBeInTheDocument();
  await tick(2000);
  expect(api.getProcessStats).toHaveBeenCalledTimes(2);
  expect(screen.queryByText("Не удалось получить данные")).toBeNull();
  expect(rowNames()[0]).toBe("Окно");
});

test("раздел закрыт или окно скрыто — запросов нет", async () => {
  vi.useFakeTimers();
  vi.mocked(api.getProcessStats).mockResolvedValue(first);
  const view = render(<DiagnosticsPane endpoint={ep} />);
  await settle();
  expect(api.getProcessStats).toHaveBeenCalledTimes(1);
  // Окно свёрнуто: опрос стоит, пока его снова не видно.
  Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
  await tick(6000);
  expect(api.getProcessStats).toHaveBeenCalledTimes(1);
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
  await settle();
  expect(api.getProcessStats).toHaveBeenCalledTimes(2);
  // Раздел закрыт: после размонтирования — ни одного запроса.
  view.unmount();
  await tick(6000);
  expect(api.getProcessStats).toHaveBeenCalledTimes(2);
});

test("Windows: пояснения про WebKit нет", async () => {
  render(<DiagnosticsPane endpoint={ep} />);
  expect(await screen.findByText("Установленное приложение")).toBeInTheDocument();
  expect(screen.queryByText(/WebKit/)).toBeNull();
});

test("macOS: под таблицей сказано, что процессов WebKit в ней нет", async () => {
  flags.mac = true;
  vi.mocked(api.getPermissions).mockResolvedValue({ supported: true, microphone: "granted", screen: "granted" });
  render(<DiagnosticsPane endpoint={ep} />);
  expect(await screen.findByText(/WebKit/)).toBeInTheDocument();
});
