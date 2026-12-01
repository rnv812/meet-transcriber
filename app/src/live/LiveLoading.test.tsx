/**
 * Что ещё грузится после готовности ассистента (`loading`): панель открыта
 * сразу, поле ввода доступно, отправленное до готовности агента ждёт его,
 * пустая расшифровка говорит, что модель грузится, ошибки частей — строкой.
 */
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("../lib/api", async (orig) => ({
  ...(await orig<typeof import("../lib/api")>()),
  postChat: vi.fn(async () => ({ id: "u2", queued: false, attachments: [] })),
  newChatClientId: vi.fn(() => "c1"),
}));
import type { ChatSnapshot } from "../lib/types";
import { agentInfo, agentMsg, userMsg } from "../test/chatFixtures";
import { LiveWorkspace, useLiveView } from "./LiveWorkspace";
import { SessionBar } from "./SessionBar";
import { EMPTY_SUMMARY } from "./liveModel";
import { AGENT_CONNECTING, ASR_LOADING, type Loading, WAITING_MARK, loadingLines, loadingOf } from "./types";
import { type Chat, useChat } from "./useChat";
import type { Live } from "./useLive";

const ep = { base: "http://h", token: "t" };

function makeLive(o: Partial<Live> = {}): Live {
  return {
    status: null, lines: [], digest: "", summary: EMPTY_SUMMARY, hints: [], hintsEnabled: true,
    quietDefault: false, catchup: null, qa: [], loaded: true, error: null, asking: false, askError: null, hintError: null,
    agent: agentInfo(), ask: vi.fn(async () => {}), hint: vi.fn(async () => {}), setTask: vi.fn(async () => {}), ...o,
  };
}

let chat: Chat;
function Host({ live }: { live: Live }) {
  chat = useChat(ep);
  const view = useLiveView(live, { open: true, wide: true, quiet: false });
  return <LiveWorkspace live={live} view={view} onAsk={() => {}} chat={chat} />;
}
const load = (messages = [agentMsg("m1", { text: "Слушаю" })]) => act(() => chat.sink.onChatSnapshot({
  messages, seq: 3, agent: agentInfo(),
} as ChatSnapshot));

const LOADING: Loading = { asr: { state: "loading" }, agent: { state: "loading" } };
const READY: Loading = { asr: { state: "ready" }, voices: { state: "ready" }, agent: { state: "ready" } };

afterEach(() => vi.restoreAllMocks());

test("агент подключается: поле ввода активно, подсказка видна, сообщение ждёт агента", async () => {
  const { rerender } = render(<Host live={makeLive({ loading: LOADING })} />);
  load();
  const field = screen.getByRole("combobox", { name: "Сообщение ассистенту" });
  expect(field).toBeEnabled();
  expect(screen.getByText(AGENT_CONNECTING)).toBeInTheDocument();
  await userEvent.type(field, "что было на прошлой встрече?{Enter}");
  expect(screen.getByText("что было на прошлой встрече?")).toBeInTheDocument();
  expect(screen.getAllByText(new RegExp(WAITING_MARK)).length).toBeGreaterThan(0);
  // Сообщение пришло из потока, агент подключился и ответил — пометки нет.
  act(() => chat.sink.onChat({ seq: 4, op: "add", message: userMsg("u2", { text: "что было на прошлой встрече?" }) }));
  rerender(<Host live={makeLive({ loading: READY })} />);
  act(() => chat.sink.onChat({ seq: 5, op: "add", message: agentMsg("m2", { mode: "reply", re: "u2", text: "Обсуждали сроки" }) }));
  expect(screen.queryByText(new RegExp(WAITING_MARK))).toBeNull();
  expect(screen.queryByText(AGENT_CONNECTING)).toBeNull();
});

test("агент не подключился: причина у строки ввода, писать можно", () => {
  render(<Host live={makeLive({
    loading: { agent: { state: "error", error: "вход в Claude Code не выполнен (claude auth login)" } },
  })} />);
  load();
  expect(screen.getAllByText(/Агент не подключился: вход в Claude Code не выполнен \(claude auth login\)/).length)
    .toBeGreaterThan(0);
  expect(screen.getByRole("combobox", { name: "Сообщение ассистенту" })).toBeEnabled();
});

test("распознавание грузится, строк нет: в ленте расшифровки строка о загрузке", () => {
  // Колонка расшифровки видна в широкой области (в jsdom ширина — 0).
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue({ width: 900, height: 600, top: 0, left: 0, right: 900, bottom: 600, x: 0, y: 0, toJSON: () => ({}) });
  const { rerender } = render(<Host live={makeLive({ loading: LOADING })} />);
  load();
  expect(screen.getByText(ASR_LOADING)).toBeInTheDocument();
  rerender(<Host live={makeLive({ loading: READY })} />);
  expect(screen.queryByText(ASR_LOADING)).toBeNull();
});

test("строка сессии: что грузится и что не загрузилось; всё готово — строки нет", () => {
  const props = { agent: agentInfo(), summary: EMPTY_SUMMARY, onFrequency: () => {} };
  const { rerender } = render(<SessionBar {...props} loading={LOADING} />);
  expect(screen.getByText("Загружается: распознавание, агент")).toBeInTheDocument();
  rerender(<SessionBar {...props} loading={{ ...READY, voices: { state: "error", error: "модель голосов не скачана" } }} />);
  expect(screen.getByText("Голоса не загрузились: модель голосов не скачана")).toBeInTheDocument();
  expect(screen.queryByText(/Загружается/)).toBeNull();
  rerender(<SessionBar {...props} loading={READY} />);
  expect(screen.queryByText(/Загружается|не загрузил|не подключился/)).toBeNull();
});

test("loading: понятные части, строки состояния", () => {
  expect(loadingOf(null)).toBeNull();
  expect(loadingOf({ asr: { state: "странное" }, voices: "да" })).toBeNull();
  expect(loadingOf({ asr: { state: "error", error: "нет модели" }, x: { state: "ready" } }))
    .toEqual({ asr: { state: "error", error: "нет модели" } });
  expect(loadingLines(READY)).toEqual([]);
  expect(loadingLines({ asr: { state: "loading" }, voices: { state: "loading" }, agent: { state: "error" } })).toEqual([
    { text: "Загружается: распознавание, голоса", error: false },
    { text: "Агент не подключился", error: true },
  ]);
});

test("сообщение, которое ждёт агента, помечено у себя в ленте", () => {
  render(<Host live={makeLive({ loading: LOADING })} />);
  load([agentMsg("m1", { text: "Слушаю" }), userMsg("u1", { text: "сколько стоит лицензия?" })]);
  const bubble = screen.getByText("сколько стоит лицензия?").closest("li");
  expect(bubble).toHaveTextContent(WAITING_MARK);
});

test("агент готов: у сообщений нет пометки ожидания", () => {
  render(<Host live={makeLive({ loading: READY })} />);
  load([agentMsg("m1", { text: "Слушаю" }), userMsg("u1", { text: "сколько стоит лицензия?" })]);
  expect(screen.getByText("сколько стоит лицензия?").closest("li")).not.toHaveTextContent(WAITING_MARK);
});
