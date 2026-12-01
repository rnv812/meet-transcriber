import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { LEGACY_SECTION, SettingsPane, sectionsOf } from "./SettingsPane";
import * as api from "../../lib/api";

vi.mock("../../lib/api", async (orig) => ({
  ...(await orig<typeof import("../../lib/api")>()),
  getOwnerVoice: vi.fn(),
  getAssistant: vi.fn(),
  getSettings: vi.fn(),
  patchSettings: vi.fn(),
  getSettingsDefaults: vi.fn(),
  setAutoRecord: vi.fn(),
  getHotwords: vi.fn(),
  putHotwords: vi.fn(),
  getEngine: vi.fn(),
  getModels: vi.fn(),
  removeModel: vi.fn(),
  getJobs: vi.fn(),
  getDiagnostics: vi.fn(),
  getDevices: vi.fn(),
  getProcesses: vi.fn(),
  getHfStatus: vi.fn(),
  setHfToken: vi.fn(),
  deleteHfToken: vi.fn(),
  recheckHf: vi.fn(),
}));

const ep = { base: "/api", token: null };
const settings = {
  auto_record: { enabled: true, processes: ["zoom.exe"], grace_minutes: 10, min_call_seconds: 60 },
  hooks: { post_record: false, command: [], prompt: "", recurring_window: null },
  recording: { out_dir: null, voices_dir: null, speaker_name: "Вы", auto_transcribe: true },
  asr: { backend: "faster-whisper", model: "large-v3", cpu_model: "small", device: "auto", language: "ru", align: true, overlap: true,
    // Обновившийся пользователь: резидент всегда присылает модель GigaAM, у него — v3.
    gigaam_model: "v3_e2e_rnnt" },
  integrations: { gpu_marker: false, gpu_marker_path: null },
  ui: { notifications: "all", wizard_done: true },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.getSettings).mockResolvedValue(structuredClone(settings));
  vi.mocked(api.patchSettings).mockImplementation(async (_e, u) => ({
    settings: { ...structuredClone(settings), ...u }, restart_required: [],
  }));
  vi.mocked(api.setAutoRecord).mockResolvedValue({} as never);
  vi.mocked(api.getSettingsDefaults).mockResolvedValue({ defaults: {}, changed: [] });
  vi.mocked(api.getHotwords).mockResolvedValue({ text: "", budget: 400, used: 0 });
  vi.mocked(api.getEngine).mockRejectedValue(new Error("x"));
  vi.mocked(api.getModels).mockRejectedValue(new Error("x"));
  vi.mocked(api.getJobs).mockResolvedValue({ items: [] });
  vi.mocked(api.getDiagnostics).mockResolvedValue({ paths: { data_dir: "C:\data\meet" } });
  vi.mocked(api.getDevices).mockResolvedValue({ available: true, pinning: false, system: { name: "Динамики", rate: 48000 }, mic: { name: "Микрофон", rate: 48000 } });
  vi.mocked(api.getProcesses).mockResolvedValue({ available: true, running: ["zoom.exe", "teams.exe"] });
  vi.mocked(api.getHfStatus).mockResolvedValue({
    configured: true, source: "keyring", check: { ok: true, reason: "ok", message: "Доступ есть" },
  });
  vi.mocked(api.deleteHfToken).mockResolvedValue({ configured: false, source: null, check: null });
  vi.mocked(api.getOwnerVoice).mockResolvedValue({
    samples: [], take: null, ready: true, reason: null, recording: false, seconds: 25,
  });
  vi.mocked(api.getAssistant).mockResolvedValue({
    provider: "claude-code", setting: "auto", checking: false, knowledge_dir: null,
    available: { "claude-code": { found: true, path: "claude" } },
  });
});

test("переключатель автозаписи сразу вызывает setAutoRecord, без «Сохранить»", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir="C:\rec" />);
  await userEvent.click(await screen.findByRole("button", { name: "Автозапись" }));
  const sw = await screen.findByRole("switch", { name: /Записывать звонки автоматически/ });
  expect(sw).toBeChecked();
  await userEvent.click(sw);
  await waitFor(() => expect(api.setAutoRecord).toHaveBeenCalledWith(ep, false));
  expect(api.patchSettings).not.toHaveBeenCalled();
});

test("«Ждать повторного подключения» — ползунок 1–60 минут, сохраняется патчем секции, предупреждает о перезапуске", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Автозапись" }));
  expect(screen.getByText("Параметры ниже применяются после перезапуска приложения.")).toBeInTheDocument();
  const wait = await screen.findByRole("slider", { name: "Ждать повторного подключения" });
  expect(wait).toHaveValue("10");
  expect(wait).toHaveAttribute("min", "1");
  expect(wait).toHaveAttribute("max", "60");
  expect(wait).toHaveAttribute("aria-valuetext", "10 мин");
  fireEvent.change(wait, { target: { value: "15" } });
  expect(screen.getByText("15 мин")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  expect(vi.mocked(api.patchSettings).mock.calls[0]?.[1]).toEqual({ auto_record: { grace_minutes: 15 } });
});

test("ожидание повторного подключения: у ползунка есть «?»", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Автозапись" }));
  await screen.findByRole("slider", { name: "Ждать повторного подключения" });
  const tip = screen.getByRole("button", { name: "Что такое ожидание повторного подключения" });
  await userEvent.click(tip);
  expect(tip).toHaveAccessibleDescription(
    /Если вы вышли из звонка и вернулись в течение этого времени, запись продолжится в тот же файл/);
});

test("уведомления: радио «Только важные» сохраняется в ui.notifications", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir="C:\rec" />);
  await userEvent.click(await screen.findByRole("radio", { name: "Только важные" }));
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  const call = vi.mocked(api.patchSettings).mock.calls[0]?.[1] as { ui: { notifications: string } };
  expect(call.ui.notifications).toBe("important");
});

test("«О программе» показывает путь к данным", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "О программе" }));
  expect(await screen.findByText("C:\data\meet")).toBeInTheDocument();
  // Вне оболочки страницы выпусков нет — копируется только путь к данным.
  expect(screen.getAllByRole("button", { name: "Копировать" })).toHaveLength(1);
});

test("«Открыть» папку записей — только в оболочке: в браузере открыть нечем", async () => {
  const { unmount } = render(<SettingsPane endpoint={ep} recordingsDir="D:/rec" />);
  expect(await screen.findByText("D:/rec")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Открыть" })).toBeNull();
  unmount();
  (window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__ = {};
  try {
    render(<SettingsPane endpoint={ep} recordingsDir="D:/rec" />);
    expect(await screen.findByRole("button", { name: "Открыть" })).toBeInTheDocument();
  } finally {
    delete (window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
  }
});

test("ошибка сохранения — текстом резидента, без «Error:»", async () => {
  vi.mocked(api.patchSettings).mockRejectedValue(new api.ApiError(400, "неизвестный ключ"));
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Автозапись" }));
  fireEvent.change(await screen.findByRole("slider", { name: "Ждать повторного подключения" }), { target: { value: "45" } });
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  expect(await screen.findByText("неизвестный ключ")).toBeInTheDocument();
  expect(screen.queryByText(/Error:/)).toBeNull();
});

/** Блок «Движок и модели» — внизу «Распознавания». */
const openEngine = async (props: { onRunWizard?: () => void } = {}) => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} {...props} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
};
const openSpeakers = async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Спикеры" }));
};

test("Hugging Face: статус из /hf/status, значение токена не показывается", async () => {
  vi.mocked(api.getSettings).mockResolvedValue(
    { ...structuredClone(settings), integrations: { gpu_marker: false, gpu_marker_path: null, hf_token: "hf_secret" } });
  await openSpeakers();
  const row = await screen.findByRole("group", { name: "Токен Hugging Face" });
  expect(await within(row).findByText(/сохранён в диспетчере учётных данных Windows/)).toBeInTheDocument();
  expect(within(row).getByText("доступ есть")).toBeInTheDocument();
  expect(screen.queryByDisplayValue("hf_secret")).toBeNull();
  expect(document.body).not.toHaveTextContent("hf_secret");
  expect(within(row).queryByLabelText("Новый токен")).toBeNull();
});

test("«Изменить токен» → «Проверить и сохранить»: успех перечитывает статус", async () => {
  vi.mocked(api.setHfToken).mockResolvedValue({ ok: true, reason: "ok", message: "Доступ есть" });
  await openSpeakers();
  const row = await screen.findByRole("group", { name: "Токен Hugging Face" });
  await userEvent.click(await within(row).findByRole("button", { name: "Изменить токен" }));
  await userEvent.type(within(row).getByLabelText("Новый токен"), "hf_new");
  const status = vi.mocked(api.getHfStatus).mock.calls.length;
  await userEvent.click(within(row).getByRole("button", { name: "Проверить и сохранить" }));
  expect(api.setHfToken).toHaveBeenCalledWith(ep, "hf_new");
  await waitFor(() => expect(vi.mocked(api.getHfStatus).mock.calls.length).toBeGreaterThan(status));
  expect(within(row).queryByLabelText("Новый токен")).toBeNull();
});

test("неверный токен — «Неверный токен», поле остаётся для исправления", async () => {
  vi.mocked(api.setHfToken).mockResolvedValue({ ok: false, reason: "invalid_token", message: "Неверный токен" });
  await openSpeakers();
  const row = await screen.findByRole("group", { name: "Токен Hugging Face" });
  await userEvent.click(await within(row).findByRole("button", { name: "Изменить токен" }));
  await userEvent.type(within(row).getByLabelText("Новый токен"), "hf_bad");
  await userEvent.click(within(row).getByRole("button", { name: "Проверить и сохранить" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent("Неверный токен");
  expect(within(row).getByLabelText("Новый токен")).toBeInTheDocument();
});

test("«Удалить токен» — DELETE /hf/token, статус «не задан»", async () => {
  await openSpeakers();
  const row = await screen.findByRole("group", { name: "Токен Hugging Face" });
  await userEvent.click(await within(row).findByRole("button", { name: "Удалить токен…" }));
  const ask = screen.getByRole("alertdialog", { name: "Удалить токен Hugging Face?" });
  expect(ask).toHaveTextContent("без разделения на спикеров");
  expect(api.deleteHfToken).not.toHaveBeenCalled();
  await userEvent.click(within(ask).getByRole("button", { name: "Удалить" }));
  expect(api.deleteHfToken).toHaveBeenCalledWith(ep);
  expect(await within(row).findByText(/Не задан/)).toBeInTheDocument();
});

test("токен из переменной среды — удалить из приложения нельзя", async () => {
  vi.mocked(api.getHfStatus).mockResolvedValue({ configured: true, source: "env", check: null });
  await openSpeakers();
  const row = await screen.findByRole("group", { name: "Токен Hugging Face" });
  expect(await within(row).findByText(/из переменной среды HF_TOKEN/)).toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: "Удалить токен…" })).toBeNull();
});

test("«Общее»: кнопка «Запустить мастер»", async () => {
  const onRunWizard = vi.fn();
  render(<SettingsPane endpoint={ep} recordingsDir={null} onRunWizard={onRunWizard} />);
  expect(await screen.findByRole("heading", { level: 2, name: "Общее" })).toBeInTheDocument();
  await userEvent.click(await screen.findByRole("button", { name: "Запустить мастер" }));
  expect(onRunWizard).toHaveBeenCalledWith("hardware");
});

test("«Дополнительно»: «Пройти мастер заново» — мастер первого запуска с первого шага", async () => {
  const onRunWizard = vi.fn();
  render(<SettingsPane endpoint={ep} recordingsDir={null} onRunWizard={onRunWizard} initial="advanced" />);
  expect(await screen.findByRole("heading", { name: "Дополнительно" })).toBeInTheDocument();
  await userEvent.click(await screen.findByRole("button", { name: "Пройти мастер заново" }));
  expect(onRunWizard).toHaveBeenCalledWith("hardware");
});

test("движок не загрузился — сообщение без «Error:»", async () => {
  vi.mocked(api.getEngine).mockRejectedValue(new Error("нет python"));
  await openEngine();
  expect(await screen.findByText("Движок не загрузился: нет python")).toBeInTheDocument();
});

const engineState: api.EngineState = {
  installed: true, missing: [], flavor: "cuda", download_gb: 3, python: "3.12", target: "C:\meet\engine\0.1.0",
  ffmpeg: true, gpu: { available: true, name: "RTX 5070 Ti" },
  components: [{ module: "torch", title: "PyTorch", installed: true }],
};

test("движок: только сведения; переустановка — через мастер на шаге движка, без установки резидентом", async () => {
  vi.mocked(api.getEngine).mockResolvedValue(structuredClone(engineState));
  const onRunWizard = vi.fn();
  await openEngine({ onRunWizard });
  expect(await screen.findByText("установлен")).toBeInTheDocument();
  expect(screen.getByText("PyTorch")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Установить движок" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Переустановить" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Переустановить движок" }));
  expect(onRunWizard).toHaveBeenCalledWith("engine");
});

test("«Звук»: выбранный микрофон сохраняется патчем recording.mic_device", async () => {
  vi.mocked(api.getDevices).mockResolvedValue({
    available: true, pinning: true,
    inputs: [{ name: "Микрофон", default: true }, { name: "USB-микрофон", default: false }],
    outputs: [{ name: "Динамики", default: true }],
  });
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Звук" }));
  const mic = await screen.findByRole("combobox", { name: "Микрофон" });
  await waitFor(() => expect(mic).toHaveTextContent("Как в системе (сейчас: Микрофон)"));
  await userEvent.click(mic);
  await userEvent.click(screen.getByRole("option", { name: "USB-микрофон" }));
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  expect(vi.mocked(api.patchSettings).mock.calls[0]?.[1]).toEqual({ recording: { mic_device: { name: "USB-микрофон" } } });
});

test("«Автозапись»: пресет программы звонков сохраняется списком exe", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Автозапись" }));
  expect(await screen.findByRole("checkbox", { name: "Zoom" })).toBeChecked();
  expect(screen.queryByRole("checkbox", { name: "teams.exe" })).toBeNull(); // не стена процессов
  await userEvent.click(screen.getByRole("checkbox", { name: "Microsoft Teams" }));
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  expect(vi.mocked(api.patchSettings).mock.calls[0]?.[1])
    .toEqual({ auto_record: { processes: ["zoom.exe", "ms-teams.exe", "Teams.exe"] } });
});

test("«Автозапись»: браузер для звонков сохраняется отдельно от программ", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Автозапись" }));
  const group = await screen.findByRole("group", { name: "Звонки в браузере" });
  await userEvent.click(within(group).getByRole("checkbox", { name: "Google Chrome" }));
  // Строгий режим и сайты звонков — в «Тонкой настройке».
  await userEvent.click(screen.getByRole("button", { name: "Тонкая настройка" }));
  await userEvent.click(screen.getByRole("checkbox", { name: /Только если в заголовке окна сайт звонка/ }));
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  expect(vi.mocked(api.patchSettings).mock.calls[0]?.[1])
    .toEqual({ auto_record: { browsers: ["chrome.exe"], browser_require_site: true } });
});

test("«Спикеры»: порог узнавания голоса — ползунок в процентах, сохраняется в asr.voice_threshold", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir="C:\rec" />);
  await userEvent.click(await screen.findByRole("button", { name: "Спикеры" }));
  const slider = await screen.findByRole("slider", { name: /Порог узнавания голоса/ });
  expect(slider).toHaveValue("75");
  expect(screen.getByLabelText("Что такое порог узнавания голоса")).toBeInTheDocument();
  fireEvent.change(slider, { target: { value: "82" } });
  expect(screen.getByText("82%")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  const call = vi.mocked(api.patchSettings).mock.calls[0]?.[1] as { asr: { voice_threshold: number } };
  expect(call.asr.voice_threshold).toBe(0.82);
});

// --- движок распознавания и модели GigaAM -------------------------------------

const modelItem = (over: Partial<api.Model>): api.Model => ({
  id: "x", kind: "asr", title: "x", note: "", size_gb: 1, downloaded: false, size_on_disk: 0,
  selected: false, blocked: false, ...over,
});

const catalogue = (): api.ModelsState => ({
  items: [
    modelItem({ id: "large-v3", backend: "faster-whisper", downloaded: true,
      title: "Whisper large-v3 — русский fine-tune", size_gb: 3.1, recommended: true, selected: true }),
    modelItem({ id: "gigaam/v3_e2e_rnnt", backend: "gigaam", title: "GigaAM v3 — русский", size_gb: 0.45,
      note: "по умолчанию на процессоре", downloaded: true, size_on_disk: 449_000_000, selected: true, removable: true }),
    modelItem({ id: "gigaam/v3_e2e_ctc", backend: "gigaam", title: "GigaAM v3 CTC — русский", size_gb: 0.44,
      note: "быстрее, чуть менее точно" }),
    modelItem({ id: "medium", backend: "faster-whisper", title: "Whisper medium", size_gb: 1.5 }),
  ],
  cache: "C:\\hf", token: true, selected: "large-v3",
  can_download: true, can_download_gigaam: true, gigaam_cache: "C:\\data\\meet\\models\\gigaam",
});

/** Строка модели — в карточке «Модели речи на компьютере» (выше в том же разделе модели названы и в выборе). */
const modelRow = (title: string) => {
  const card = screen.getByRole("heading", { level: 3, name: "Модели речи на компьютере" }).closest("section")!;
  const label = within(card as HTMLElement).getByText(title);
  return label.closest(".srow") as HTMLElement;
};

// --- «Распознавание»: устройство, движок и модель для видеокарты и процессора ---

/** Выбор в списке Aurora (ui/Select): раскрыть и нажать пункт. */
async function choose(combo: HTMLElement, name: string | RegExp) {
  await userEvent.click(combo);
  await userEvent.click(screen.getByRole("option", { name }));
}
const openAsr = async (engine: Partial<api.EngineState> | null, asr: Record<string, unknown> = {}) => {
  if (engine) vi.mocked(api.getEngine).mockResolvedValue({ ...structuredClone(engineState), ...engine });
  vi.mocked(api.getSettings).mockResolvedValue({ ...structuredClone(settings), asr: { ...settings.asr, ...asr } });
  vi.mocked(api.getModels).mockResolvedValue(catalogue());
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
};
const deviceRow = (name: "Видеокарта" | "Процессор") => screen.getByRole("group", { name });
const savedPatch = async () => {
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  await waitFor(() => expect(api.patchSettings).toHaveBeenCalled());
  return vi.mocked(api.patchSettings).mock.calls[0]?.[1];
};

test("«Распознавание»: модели MLX (Mac) нет в выборе модели Whisper, но она есть в списке моделей", async () => {
  const withMlx = catalogue();
  withMlx.items.push(modelItem({ id: "mlx-community/whisper-large-v3-turbo", backend: "mlx-whisper",
    title: "Whisper large-v3 turbo — MLX (Mac)", size_gb: 1.6 }));
  vi.mocked(api.getEngine).mockResolvedValue({ ...structuredClone(engineState), cuda_ok: true });
  vi.mocked(api.getSettings).mockResolvedValue(structuredClone(settings));
  vi.mocked(api.getModels).mockResolvedValue(withMlx);
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
  const gpu = await screen.findByRole("group", { name: "Видеокарта" });
  await userEvent.click(await within(gpu).findByRole("combobox", { name: "Модель Whisper" }));
  expect(screen.getByRole("option", { name: /^Whisper medium/ })).toBeInTheDocument();
  expect(screen.queryByRole("option", { name: /MLX/ })).toBeNull();
  await userEvent.keyboard("{Escape}");
  expect(modelRow("Whisper large-v3 turbo — MLX (Mac)")).toBeInTheDocument();
});

test("«Распознавание»: строки видеокарты и процессора показывают движок и модель из настроек", async () => {
  await openAsr({ cuda_ok: true });
  const gpu = await screen.findByRole("group", { name: "Видеокарта" });
  expect(within(within(gpu).getByRole("radiogroup", { name: "Движок" })).getByRole("radio", { name: "Whisper" }))
    .toBeChecked();
  const whisper = await within(gpu).findByRole("combobox", { name: "Модель Whisper" });
  expect(whisper).toHaveTextContent("Whisper large-v3 — русский fine-tune");
  // В списке — скачана ли модель (серым справа).
  await userEvent.click(whisper);
  expect(screen.getByRole("option", { name: /^Whisper large-v3 — русский fine-tune/ })).toHaveTextContent("скачана");
  expect(screen.getByRole("option", { name: /^Whisper medium/ })).toHaveTextContent("1.5 ГБ, не скачана");
  await userEvent.keyboard("{Escape}");
  const cpu = deviceRow("Процессор");
  // Нет cpu_backend в настройках — GigaAM, как у резидента по умолчанию.
  expect(within(cpu).getByRole("radio", { name: "GigaAM" })).toBeChecked();
  expect(within(cpu).getByRole("combobox", { name: "Модель GigaAM" })).toHaveTextContent("GigaAM v3 — русский");
  // Модель Whisper процессора — не отдельное поле, а запасной путь GigaAM.
  expect(within(cpu).queryByRole("combobox", { name: "Модель Whisper" })).toBeNull();
  expect(cpu).toHaveTextContent("Записи не на русском распознаёт Whisper: small");
});

test.each([
  // устройство, видеокарта годится, кто распознаёт, строка «Сейчас», пояснение у другой строки
  ["auto", true, "cuda", "Сейчас: видеокарта (RTX 5070 Ti)", "Запасной вариант, если видеокарта недоступна"],
  ["auto", false, "cpu", "Сейчас: процессор — видеокарта недоступна (установлен движок для процессора)",
    "Недоступна: установлен движок для процессора"],
  ["cpu", true, "cpu", "Сейчас: процессор", "Используется, если выбрать устройство «Видеокарта» или «Авто»"],
  ["cpu", false, "cpu", "Сейчас: процессор", "Недоступна: установлен движок для процессора"],
  ["cuda", true, "cuda", "Сейчас: видеокарта (RTX 5070 Ti)", "Используется, если выбрать устройство «Процессор»"],
  ["cuda", false, "cpu", "Сейчас: процессор — видеокарта недоступна (установлен движок для процессора)",
    "Недоступна: установлен движок для процессора"],
] as const)("«Распознавание»: устройство %s, видеокарта годится — %s: распознаёт %s", async (device, ok, active, now, note) => {
  await openAsr({ cuda_ok: ok, cuda_reason: ok ? null : "установлен движок для процессора" }, { device });
  expect(await screen.findByText(now)).toBeInTheDocument();
  const on = deviceRow(active === "cuda" ? "Видеокарта" : "Процессор");
  const off = deviceRow(active === "cuda" ? "Процессор" : "Видеокарта");
  expect(on).toHaveAttribute("data-state", "active");
  expect(within(on).getByText("используется")).toBeInTheDocument();
  expect(within(off).queryByText("используется")).toBeNull();
  expect(off).toHaveAttribute("data-state", ok ? "secondary" : "disabled");
  expect(off).toHaveTextContent(note);
});

test("«Распознавание»: состояние движка не загрузилось — при «Авто» ни одна строка не отмечена", async () => {
  await openAsr(null);
  expect(await screen.findByText(/состояние движка не загрузилось/)).toBeInTheDocument();
  expect(deviceRow("Видеокарта")).toHaveAttribute("data-state", "secondary");
  expect(deviceRow("Процессор")).toHaveAttribute("data-state", "secondary");
  expect(deviceRow("Процессор")).toHaveTextContent("Запасной вариант, если видеокарта недоступна");
});

test("«Распознавание»: другое устройство в черновике — «После сохранения», отметка переезжает сразу", async () => {
  await openAsr({ cuda_ok: true });
  await screen.findByText("Сейчас: видеокарта (RTX 5070 Ti)");
  const device = screen.getByRole("radiogroup", { name: "Устройство" });
  expect(device).toHaveClass("tabs", "tabs--sm");
  await userEvent.click(within(device).getByRole("radio", { name: "Процессор" }));
  expect(screen.getByText("После сохранения: процессор")).toBeInTheDocument();
  expect(deviceRow("Процессор")).toHaveAttribute("data-state", "active");
  expect(await savedPatch()).toEqual({ asr: { device: "cpu" } });
});

test("«Распознавание»: старый резидент без cuda_ok — видеокарта годится, если она видна", async () => {
  await openAsr({ gpu: { available: false, name: null } });
  expect(await screen.findByText("Сейчас: процессор — видеокарта недоступна (видеокарта NVIDIA не найдена)"))
    .toBeInTheDocument();
});

test("«Распознавание»: недоступная видеокарта — строка приглушена, выбор в ней недоступен, причина видна", async () => {
  await openAsr({ cuda_ok: false, cuda_reason: "не найдены библиотеки CUDA (cuBLAS, cuDNN)" });
  const gpu = await screen.findByRole("group", { name: "Видеокарта" });
  await waitFor(() => expect(gpu).toHaveAttribute("data-state", "disabled"));
  expect(gpu).toHaveTextContent("Недоступна: не найдены библиотеки CUDA (cuBLAS, cuDNN)");
  for (const radio of within(gpu).getAllByRole("radio")) expect(radio).toBeDisabled();
  expect(await within(gpu).findByRole("combobox", { name: "Модель Whisper" })).toBeDisabled();
  expect(deviceRow("Процессор")).toHaveAttribute("data-state", "active");
});

test("«Распознавание»: смена движка меняет поле модели; сохраняются прежние ключи asr", async () => {
  await openAsr({ cuda_ok: true });
  const gpu = await screen.findByRole("group", { name: "Видеокарта" });
  await within(gpu).findByRole("combobox", { name: "Модель Whisper" });
  await userEvent.click(within(gpu).getByRole("radio", { name: "GigaAM" }));
  expect(within(gpu).queryByRole("combobox", { name: "Модель Whisper" })).toBeNull();
  expect(within(gpu).getByRole("combobox", { name: "Модель GigaAM" })).toHaveTextContent("GigaAM v3 — русский");
  // Модель GigaAM одна на оба устройства — так и сказано, когда она у обоих.
  expect(gpu).toHaveTextContent("Одна модель GigaAM для видеокарты и процессора");
  expect(gpu).toHaveTextContent("Записи не на русском распознаёт Whisper: Whisper large-v3 — русский fine-tune");

  const cpu = deviceRow("Процессор");
  await userEvent.click(within(cpu).getByRole("radio", { name: "Whisper" }));
  expect(within(cpu).queryByRole("combobox", { name: "Модель GigaAM" })).toBeNull();
  // «small» нет в каталоге — «Другая…» и поле с id.
  expect(within(cpu).getByRole("combobox", { name: "Модель Whisper" })).toHaveTextContent("Другая…");
  expect(within(cpu).getByRole("textbox", { name: "Модель Whisper: id модели или папка" })).toHaveValue("small");
  expect(gpu).not.toHaveTextContent("Одна модель GigaAM");
  await choose(within(gpu).getByRole("combobox", { name: "Модель GigaAM" }), /CTC/);
  expect(await savedPatch())
    .toEqual({ asr: { backend: "gigaam", cpu_backend: "faster-whisper", gigaam_model: "v3_e2e_ctc" } });
});

test("«Распознавание»: модель Whisper для записей не на русском — по «изменить» под строкой GigaAM", async () => {
  await openAsr({ cuda_ok: true });
  const cpu = await screen.findByRole("group", { name: "Процессор" });
  expect(within(cpu).queryByRole("combobox", { name: "Модель Whisper для записей не на русском" })).toBeNull();
  const change = within(cpu).getByRole("button", { name: "изменить" });
  expect(change).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(change);
  expect(within(cpu).getByRole("button", { name: "скрыть" })).toHaveAttribute("aria-expanded", "true");
  const picker = await within(cpu).findByRole("combobox", { name: "Модель Whisper для записей не на русском" });
  await choose(picker, /^Whisper medium/);
  expect(cpu).toHaveTextContent("Записи не на русском распознаёт Whisper: Whisper medium");
  // «Другая…» — своё значение.
  await choose(picker, /^Другая…/);
  const custom = within(cpu).getByRole("textbox", { name: "Модель Whisper для записей не на русском: id модели или папка" });
  await userEvent.clear(custom);
  await userEvent.type(custom, "D:\\models\\whisper");
  expect(await savedPatch()).toEqual({ asr: { cpu_model: "D:\\models\\whisper" } });
});

test("«Распознавание»: язык не русский — под GigaAM сказано, что распознаёт Whisper", async () => {
  await openAsr({ cuda_ok: true }, { language: "en" });
  const cpu = await screen.findByRole("group", { name: "Процессор" });
  expect(cpu).toHaveTextContent("Язык речи «en»: GigaAM его не понимает, распознаёт Whisper: small");
});

test("«Распознавание»: каталог не загрузился — модель Whisper вводится полем", async () => {
  vi.mocked(api.getEngine).mockResolvedValue({ ...structuredClone(engineState), cuda_ok: true });
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
  const gpu = deviceRow("Видеокарта");
  expect(within(gpu).getByRole("textbox", { name: "Модель Whisper" })).toHaveValue("large-v3");
  await userEvent.type(within(gpu).getByRole("textbox", { name: "Модель Whisper" }), "-x");
  expect(await savedPatch()).toEqual({ asr: { model: "large-v3-x" } });
});

test("«Распознавание»: сохранённый движок «whisper.cpp» показывается как Whisper", async () => {
  await openAsr({ cuda_ok: true }, { backend: "whisper.cpp", cpu_backend: "faster-whisper" });
  const gpu = await screen.findByRole("group", { name: "Видеокарта" });
  expect(within(gpu).getByRole("radio", { name: "Whisper" })).toBeChecked();
  expect(within(deviceRow("Процессор")).getByRole("radio", { name: "Whisper" })).toBeChecked();
});

test("«Распознавание»: вопрос при уходе знает о правке движка и сохраняет её", async () => {
  const guard = { current: null } as { current: import("./SettingsPane").SettingsGuard | null };
  vi.mocked(api.getEngine).mockResolvedValue({ ...structuredClone(engineState), cuda_ok: true });
  render(<SettingsPane endpoint={ep} recordingsDir={null} guardRef={guard} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
  await userEvent.click(within(deviceRow("Процессор")).getByRole("radio", { name: "Whisper" }));
  expect(guard.current?.dirty).toEqual(["Распознавание"]);
  expect(await guard.current!.save()).toBe(true);
  expect(api.patchSettings).toHaveBeenCalledWith(ep, { asr: { cpu_backend: "faster-whisper" } });
  await waitFor(() => expect(guard.current?.dirty).toEqual([]));
});

test("«Распознавание»: ссылка «Модели речи на компьютере» прокручивает к блоку движка и моделей того же раздела", async () => {
  const scrolled = watchScrolls();
  await openEngine();
  await userEvent.click(await screen.findByRole("button", { name: "«Модели речи на компьютере»" }));
  expect(screen.getByRole("heading", { level: 2, name: "Распознавание" })).toBeInTheDocument();
  await waitFor(() => expect(scrolled.at(-1)).toHaveAttribute("data-block", "engine"));
  expect(scrolled.at(-1)).toContainElement(screen.getByRole("heading", { level: 3, name: "Движок расшифровки" }));
});

test("«Движок и модели»: модели GigaAM — размер, где выбрана, удаление", async () => {
  vi.mocked(api.getModels).mockResolvedValue(catalogue());
  vi.mocked(api.removeModel).mockResolvedValue({ ok: true });
  await openEngine();
  await waitFor(() => modelRow("GigaAM v3 — русский"));
  const rnnt = modelRow("GigaAM v3 — русский");
  const ctc = modelRow("GigaAM v3 CTC — русский");
  expect(rnnt).toHaveTextContent("0.45 ГБ");
  expect(ctc).toHaveTextContent("быстрее, чуть менее точно");
  // Выбирают в «Распознавании»; здесь видно только, где модель выбрана.
  expect(within(rnnt).getByText("Выбрана")).toBeInTheDocument();
  expect(rnnt).toHaveTextContent("Выбрана в «Распознавании»: процессор");
  expect(modelRow("Whisper large-v3 — русский fine-tune")).toHaveTextContent("Выбрана в «Распознавании»: видеокарта");
  expect(within(ctc).queryByText("Выбрана")).toBeNull();
  expect(screen.queryByRole("button", { name: "Выбрать" })).toBeNull();
  expect(within(ctc).queryByRole("button", { name: /Удалить/ })).toBeNull();
  expect(screen.getByText("C:\\data\\meet\\models\\gigaam")).toBeInTheDocument();

  // Отметка следует черновику того же раздела: процессор на Whisper — GigaAM больше нигде не выбрана.
  await userEvent.click(within(screen.getByRole("group", { name: "Процессор" })).getByRole("radio", { name: "Whisper" }));
  const unused = modelRow("GigaAM v3 — русский");
  expect(within(unused).queryByText("Выбрана")).toBeNull();
  const loads = vi.mocked(api.getModels).mock.calls.length;
  await userEvent.click(within(unused).getByRole("button", { name: "Удалить модель GigaAM v3 — русский" }));
  // И невыбранную модель — только после подтверждения в её строке: это гигабайты повторной загрузки.
  expect(api.removeModel).not.toHaveBeenCalled();
  const ask = within(unused).getByRole("alertdialog");
  expect(ask).toHaveTextContent("будут удалены с диска");
  await userEvent.click(within(ask).getByRole("button", { name: "Удалить" }));
  expect(api.removeModel).toHaveBeenCalledWith(ep, "gigaam/v3_e2e_rnnt");
  await waitFor(() => expect(vi.mocked(api.getModels).mock.calls.length).toBeGreaterThan(loads));
});

test("«Движок и модели»: без пакета GigaAM его модели не скачать", async () => {
  vi.mocked(api.getModels).mockResolvedValue({ ...catalogue(), can_download_gigaam: false });
  await openEngine();
  await waitFor(() => modelRow("GigaAM v3 CTC — русский"));
  expect(within(modelRow("GigaAM v3 CTC — русский")).getByRole("button", { name: "Скачать" })).toBeDisabled();
  expect(within(modelRow("Whisper large-v3 — русский fine-tune")).getByRole("button", { name: "Обновить" }))
    .toBeEnabled();
});

test("«Движок и модели»: скачанная GigaAM — «Скачана», без «Обновить»; недокачанную можно удалить", async () => {
  const state = catalogue();
  state.items[2] = { ...state.items[2]!, downloaded: false, removable: true, size_on_disk: 1000 };
  vi.mocked(api.getModels).mockResolvedValue(state);
  await openEngine();
  await waitFor(() => modelRow("GigaAM v3 — русский"));
  const rnnt = modelRow("GigaAM v3 — русский");
  expect(within(rnnt).getByText("Скачана")).toBeInTheDocument();
  expect(within(rnnt).queryByRole("button", { name: "Обновить" })).toBeNull();
  const ctc = modelRow("GigaAM v3 CTC — русский");
  expect(ctc).toHaveTextContent("загрузка не завершена");
  expect(within(ctc).getByRole("button", { name: "Скачать" })).toBeEnabled();
  expect(within(ctc).getByRole("button", { name: "Удалить модель GigaAM v3 CTC — русский" })).toBeEnabled();
});

test("«Движок и модели»: удаление выбранной GigaAM — только после подтверждения", async () => {
  vi.mocked(api.getModels).mockResolvedValue(catalogue());
  vi.mocked(api.removeModel).mockResolvedValue({ ok: true });
  await openEngine();
  await waitFor(() => modelRow("GigaAM v3 — русский"));
  const rnnt = modelRow("GigaAM v3 — русский");
  await userEvent.click(within(rnnt).getByRole("button", { name: "Удалить модель GigaAM v3 — русский" }));
  const ask = within(rnnt).getByRole("alertdialog", { name: "Удалить модель «GigaAM v3 — русский»?" });
  expect(ask).toHaveTextContent("выбрана для распознавания — она скачается снова");
  expect(api.removeModel).not.toHaveBeenCalled();
  await userEvent.click(within(ask).getByRole("button", { name: "Отмена" }));
  expect(screen.queryByRole("alertdialog")).toBeNull();
  await userEvent.click(within(rnnt).getByRole("button", { name: "Удалить модель GigaAM v3 — русский" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Удалить" }));
  expect(api.removeModel).toHaveBeenCalledWith(ep, "gigaam/v3_e2e_rnnt");
});

test("«Движок и модели»: движок без GigaAM — установлен, у GigaAM пометка", async () => {
  vi.mocked(api.getEngine).mockResolvedValue({
    ...structuredClone(engineState),
    components: [
      { module: "torch", title: "PyTorch", installed: true },
      { module: "gigaam", title: "распознавание речи (GigaAM)", installed: false, optional: true,
        note: "не установлена — будет установлена при обновлении движка" },
    ],
  });
  await openEngine();
  expect(await screen.findByText("установлен")).toBeInTheDocument();
  // Компоненты — бейджами, почему нет — строкой под ними.
  expect(screen.getByText("распознавание речи (GigaAM)")).toHaveClass("badge", "badge--stale");
  expect(screen.getByText("PyTorch")).toHaveClass("badge", "badge--plain");
  expect(screen.getByText("распознавание речи (GigaAM): не установлена — будет установлена при обновлении движка"))
    .toBeInTheDocument();
});

// --- раскладка, несохранённое, ширины полей -----------------------------------

test("колонка по центру: шапка с «Сохранить» — внутри той же колонки, и в «О программе» тоже", async () => {
  const { container } = render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await screen.findByRole("radiogroup", { name: "Уведомления" });
  const column = container.querySelector(".settings__column")!;
  expect(column.querySelector(".settings__head")).toContainElement(screen.getByRole("button", { name: "Сохранить" }));
  expect(column.querySelector(".settings__content")).not.toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "О программе" }));
  // Без черновика кнопок нет, но место под них то же: заголовок не сдвигается.
  expect(container.querySelector(".settings__head .settings__actions")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Сохранить" })).toBeNull();
});

test("правка — точка у своего раздела в меню и строка «Есть несохранённые изменения»; в другом разделе — где именно", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="speakers" />);
  const name = await screen.findByLabelText("Ваше имя в расшифровке");
  const menuItem = (title: string) => screen.getByRole("button", { name: title });
  expect(menuItem("Спикеры").querySelector("[data-dirty]")).toBeNull();
  expect(screen.getByRole("button", { name: "Сбросить…" })).toBeDisabled();
  await userEvent.type(name, "а");
  expect(menuItem("Спикеры").querySelector("[data-dirty]")).not.toBeNull();
  // Подсказка — облачком Aurora (ui/Tip), не системным title.
  expect(menuItem("Спикеры")).not.toHaveAttribute("title");
  // Экранному диктору — описанием кнопки, имя раздела то же.
  expect(menuItem("Спикеры")).toHaveAccessibleDescription("Есть несохранённые изменения");
  expect(menuItem("Распознавание").querySelector("[data-dirty]")).toBeNull();
  expect(document.querySelector(".settings__state")).toHaveTextContent("Есть несохранённые изменения");
  await userEvent.click(menuItem("Распознавание"));
  expect(screen.getByText("Не сохранено: Спикеры")).toBeInTheDocument();
  // Движок и модель выбираются только в «Распознавании» — и точка только там.
  await userEvent.click(within(screen.getByRole("group", { name: "Видеокарта" })).getByRole("radio", { name: "GigaAM" }));
  expect(menuItem("Распознавание").querySelector("[data-dirty]")).not.toBeNull();
});

test("«Сбросить…» спрашивает и только потом отменяет правки всех разделов", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="speakers" />);
  const name = await screen.findByLabelText("Ваше имя в расшифровке");
  await userEvent.type(name, "а");
  const loads = vi.mocked(api.getSettings).mock.calls.length;
  await userEvent.click(screen.getByRole("button", { name: "Сбросить…" }));
  const ask = screen.getByRole("alertdialog", { name: "Отменить несохранённые изменения?" });
  expect(ask).toHaveTextContent("«Спикеры»");
  expect(within(ask).getByRole("button", { name: "Оставить правки" })).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(name).toHaveValue("Выа");
  await userEvent.click(screen.getByRole("button", { name: "Сбросить…" }));
  await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Сбросить" }));
  await waitFor(() => expect(vi.mocked(api.getSettings).mock.calls.length).toBe(loads + 1));
  await waitFor(() => expect(screen.getByLabelText("Ваше имя в расшифровке")).toHaveValue("Вы"));
});

test("после сохранения — «Сохранено.» в той же строке, точки в меню нет", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="speakers" />);
  await userEvent.type(await screen.findByLabelText("Ваше имя в расшифровке"), "а");
  await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
  expect(await screen.findByText("Сохранено.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Спикеры" }).querySelector("[data-dirty]")).toBeNull();
});

test("guardRef: список разделов с правками и save для вопроса при уходе", async () => {
  const guard = { current: null } as { current: import("./SettingsPane").SettingsGuard | null };
  render(<SettingsPane endpoint={ep} recordingsDir={null} guardRef={guard} initial="speakers" />);
  await userEvent.type(await screen.findByLabelText("Ваше имя в расшифровке"), "а");
  expect(guard.current?.dirty).toEqual(["Спикеры"]);
  expect(guard.current?.canSave).toBe(true);
  expect(await guard.current!.save()).toBe(true);
  expect(api.patchSettings).toHaveBeenCalledWith(ep, { recording: { speaker_name: "Выа" } });
  await waitFor(() => expect(guard.current?.dirty).toEqual([]));
});

test("пути, команды и id моделей — во всю ширину; зависимые поля недоступны при выключенном переключателе", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
  // Каталог моделей не загрузился — id модели вводится полем во всю ширину.
  const model = screen.getByLabelText("Модель Whisper");
  expect(model).toHaveClass("input--wide");
  expect(model.closest(".srow")).toHaveClass("srow--stack");
  expect(screen.getByLabelText("Язык речи")).toHaveClass("input--short");
  await userEvent.click(screen.getByRole("button", { name: "Дополнительно" }));
  const command = screen.getByLabelText("Команда");
  expect(command).toBeDisabled();
  expect(command).toHaveClass("input--wide");
  expect(screen.getByText("Включите «Запускать команду после записи», чтобы задать команду")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("switch", { name: "Запускать команду после записи" }));
  expect(screen.getByLabelText("Команда")).toBeEnabled();
});

test("команда после записи: сказано, что ассистент дописывает ленту и сводку уже после неё", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await userEvent.click(await screen.findByRole("button", { name: "Распознавание" }));
  await userEvent.click(screen.getByRole("button", { name: "Дополнительно" }));
  expect(screen.getByText(/ассистент дописывает ленту и сводку после неё/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Как задать команду" }));
  const tip = (await screen.findByText("live_transcript.md")).parentElement;
  expect(tip).toHaveTextContent("live_state.json");
  expect(tip).toHaveTextContent("дописывает");
});

test("«Общее» — первый раздел: сначала оформление, затем приложение; подписано, что применяется сразу, а что — по «Сохранить»", async () => {
  const { container } = render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  const nav = await screen.findByRole("navigation", { name: "Разделы настроек" });
  expect(within(nav).getAllByRole("button")[0]).toHaveTextContent("Общее");
  expect(await screen.findByRole("radiogroup", { name: "Тема" })).toBeInTheDocument();
  expect(screen.getByRole("radiogroup", { name: "Уведомления" })).toBeInTheDocument();
  const cards = [...container.querySelectorAll(".settings__content .scard__title")].map((h) => h.textContent);
  expect(cards.slice(0, 2)).toEqual(["Оформление", "Запуск и уведомления"]);
  expect(screen.getByText("Оформление применяется сразу. Остальное в этом разделе — по кнопке «Сохранить»."))
    .toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Сохранить" })).toBeInTheDocument();
});

test("ключи оформления не попадают в черновик других разделов", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="appearance" />);
  await userEvent.click(await screen.findByRole("radio", { name: "Светлая" }));
  const nav = screen.getByRole("navigation", { name: "Разделы настроек" });
  expect(within(nav).queryByTitle("Есть несохранённые изменения")).not.toBeInTheDocument();
});

// --- 0.4: группы меню, узкие разделы, перенос строк ---------------------------

const GROUPS: [string, string[]][] = [
  ["Общее", ["Общее"]],
  ["Запись", ["Звук", "Автозапись"]],
  ["Расшифровка", ["Распознавание", "Спикеры", "Словарь"]],
  ["ИИ", ["Нейросеть", "После встречи", "Ассистент"]],
  ["Встречи", ["Категории", "Экспорт и Jira"]],
  ["Система", ["Дополнительно", "Диагностика", "О программе"]],
];

test("меню — группы с подписями обычным регистром, в каждой свои разделы по порядку", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  const nav = await screen.findByRole("navigation", { name: "Разделы настроек" });
  expect(within(nav).getAllByRole("button").map((b) => b.textContent)).toEqual(GROUPS.flatMap(([, items]) => items));
  for (const [title, items] of GROUPS) {
    const group = within(nav).getByRole("group", { name: title });
    expect(within(group).getByText(title, { selector: ".settings__group-title" })).toBeVisible();
    expect(within(group).getAllByRole("button").map((b) => b.textContent)).toEqual(items);
  }
});

test("без initial открывается «Общее»; заголовок раздела — второго уровня, плотность обычная (кнопки и поля — 32 px)", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  const head = await screen.findByRole("heading", { level: 2, name: "Общее" });
  expect(screen.getByRole("button", { name: "Общее" })).toHaveAttribute("aria-current", "page");
  // Плотность compact (28 px кнопки) — только в таблицах; на теле настроек её нет (доводка 0.4, C1).
  expect(head.closest("[data-density='compact']")).toBeNull();
  expect(screen.getByRole("button", { name: "Сохранить" })).toHaveClass("btn--sm");
  // Над поиском — заголовок «Настройки», как в макете.
  expect(within(screen.getByRole("navigation", { name: "Разделы настроек" })).getByText("Настройки")).toHaveClass("type-h3");
});

test.each([
  ["sound", "Звук"], ["auto", "Автозапись"], ["asr", "Распознавание"], ["export", "Экспорт и Jira"],
  ["assistant", "Ассистент"], ["categories", "Категории"], ["diagnostics", "Диагностика"],
  ["about", "О программе"], ["advanced", "Дополнительно"],
  ["speakers", "Спикеры"], ["dictionary", "Словарь"], ["ai", "Нейросеть"], ["after", "После встречи"],
  // Прежний id раздела «Модели и анализ» (0.6.2) ведёт в «Нейросеть».
  ["models", "Нейросеть"],
])("id «%s» открывает раздел «%s»", async (id, title) => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial={id} />);
  expect(await screen.findByRole("heading", { level: 2, name: title })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: title })).toHaveAttribute("aria-current", "page");
});

/** Куда прокручивали: элементы, у которых вызван scrollIntoView. */
function watchScrolls(): Element[] {
  const seen: Element[] = [];
  Element.prototype.scrollIntoView = function (this: Element) { seen.push(this); };
  return seen;
}
afterEach(() => { delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView; });

test.each([
  // прежний id, новый раздел, блок, заголовок первой карточки блока
  ["engine", "Распознавание", "engine", "Движок расшифровки"],
  ["asr#engine", "Распознавание", "engine", "Движок расшифровки"],
  ["analysis", "После встречи", "analysis", "Анализ после расшифровки"],
  ["markup", "После встречи", "analysis", "Анализ после расшифровки"],
  ["models#analysis", "После встречи", "analysis", "Анализ после расшифровки"],
  ["jira", "Экспорт и Jira", "jira", "Jira"],
  ["appearance", "Общее", "appearance", "Оформление"],
  ["app", "Общее", "app", "Запуск и уведомления"],
  ["recording", "Общее", "app", "Запуск и уведомления"],
])("прежний id «%s» открывает «%s» и прокручивает к блоку «%s»", async (id, title, block, card) => {
  const scrolled = watchScrolls();
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial={id} />);
  expect(await screen.findByRole("heading", { level: 2, name: title })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: title })).toHaveAttribute("aria-current", "page");
  await waitFor(() => expect(scrolled.at(-1)).toHaveAttribute("data-block", block));
  expect(scrolled.at(-1)).toContainElement(screen.getByRole("heading", { level: 3, name: card }));
});

test("раздел по своему id открывается сверху: прокрутки к блоку нет", async () => {
  const scrolled = watchScrolls();
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="asr" />);
  await screen.findByRole("heading", { level: 3, name: "Движок расшифровки" });
  expect(scrolled).toEqual([]);
});

test("LEGACY_SECTION: прежние id 0.3.7, 0.4 и 0.6.2 ведут в раздел и блок; разделов 14", () => {
  expect(Object.keys(LEGACY_SECTION).sort()).toEqual([
    "about", "advanced", "analysis", "app", "appearance", "asr", "assistant", "auto", "categories", "diagnostics",
    "engine", "export", "jira", "markup", "models", "models#analysis", "recording", "sound",
  ]);
  expect(LEGACY_SECTION).toMatchObject({
    engine: "asr#engine", analysis: "after#analysis", markup: "after#analysis", jira: "export#jira",
    models: "ai", "models#analysis": "after#analysis",
    appearance: "app#appearance", app: "app#app", recording: "app#app",
  });
  expect(GROUPS.flatMap(([, items]) => items)).toHaveLength(14);
});

test("повторная просьба открыть прежний раздел (новый initialTick) возвращает в его новый раздел", async () => {
  const { rerender } = render(<SettingsPane endpoint={ep} recordingsDir={null} initial="markup" initialTick={1} />);
  expect(await screen.findByRole("heading", { level: 2, name: "После встречи" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Звук" }));
  rerender(<SettingsPane endpoint={ep} recordingsDir={null} initial="markup" initialTick={2} />);
  expect(await screen.findByRole("heading", { level: 2, name: "После встречи" })).toBeInTheDocument();
});

test("«Спикеры»: токен Hugging Face, «Мой голос», порог узнавания и одновременная речь — подгруппы-карточки", async () => {
  await openSpeakers();
  expect(await screen.findByRole("group", { name: "Токен Hugging Face" })).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Мой голос" })).toBeInTheDocument();
  expect(screen.getByRole("slider", { name: /Порог узнавания голоса/ })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Отмечать одновременную речь" })).toBeChecked();
  expect(screen.getAllByRole("heading", { level: 3 }).length).toBeGreaterThanOrEqual(2);
});

test("«Звук» и блок движка и моделей — без голоса, токена и мастера: там ссылки на «Спикеры»", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="sound" onRunWizard={vi.fn()} />);
  expect(await screen.findByRole("combobox", { name: "Микрофон" })).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "Мой голос" })).toBeNull();
  // «См. также» всего раздела — в шапке под заголовком (доводка 0.4, C10).
  await waitFor(() => expect(document.querySelector(".settings__head .settings__see"))
    .toContainElement(screen.getByRole("button", { name: "«Спикеры»" })));
  await userEvent.click(screen.getByRole("button", { name: "Распознавание" }));
  expect(await screen.findByText(/Движок не загрузился/)).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "Токен Hugging Face" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Запустить мастер" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "«Спикеры»" }));
  expect(screen.getByRole("heading", { level: 2, name: "Спикеры" })).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Токен Hugging Face" })).toBeInTheDocument();
});

test("«Распознавание» — устройство, движок, язык и время слов; без порога, одновременной речи и словаря", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="asr" />);
  expect(await screen.findByLabelText("Язык речи")).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Видеокарта" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Тонкая настройка" }));
  expect(screen.getByRole("switch", { name: "Уточнять время каждого слова" })).toBeInTheDocument();
  expect(screen.queryByRole("slider")).toBeNull();
  expect(screen.queryByRole("switch", { name: "Отмечать одновременную речь" })).toBeNull();
  expect(screen.queryByRole("textbox", { name: "Термины распознавания" })).toBeNull();
});

test("«Словарь»: термины и исправления для будущих расшифровок; исправление — в asr.replacements, точка у «Словаря»", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="dictionary" />);
  expect(await screen.findByRole("textbox", { name: "Термины распознавания" })).toBeInTheDocument();
  await userEvent.type(screen.getByRole("textbox", { name: "Как распознаётся" }), "кафка");
  await userEvent.type(screen.getByRole("textbox", { name: "Как правильно" }), "Kafka");
  await userEvent.click(screen.getByRole("button", { name: "Добавить" }));
  expect(screen.getByRole("button", { name: "Словарь" }).querySelector("[data-dirty]")).not.toBeNull();
  expect(screen.getByRole("button", { name: "Распознавание" }).querySelector("[data-dirty]")).toBeNull();
  expect(await savedPatch()).toEqual({ asr: { replacements: [{ from: "кафка", to: "Kafka" }] } });
});

test("«Приложение»: уведомления, папка записей и мастер первого запуска; имя — в «Спикерах», расшифровка сразу — в «Распознавании» (0.5)", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir="D:/rec" onRunWizard={vi.fn()} />);
  expect(await screen.findByRole("radiogroup", { name: "Уведомления" })).toBeInTheDocument();
  expect(screen.queryByLabelText("Ваше имя в расшифровке")).toBeNull();
  expect(screen.queryByRole("switch", { name: "Расшифровывать сразу после записи" })).toBeNull();
  expect(screen.getByText("D:/rec")).toBeInTheDocument();
  expect(screen.getByText("Мастер первого запуска")).toBeInTheDocument();
});

test("«Нейросеть» — нейросети и прокси; «Ассистент» — участник и база знаний, без нейросетей и запуска агента", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="ai" />);
  expect(await screen.findByRole("table", { name: "Нейросети" })).toBeInTheDocument();
  expect(screen.getByRole("radiogroup", { name: "Прокси для подключения к нейросетям" })).toBeInTheDocument();
  expect(screen.queryByRole("switch", { name: "Ассистент — участник встречи" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Ассистент" }));
  expect(await screen.findByRole("switch", { name: "Ассистент — участник встречи" })).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "База знаний для ассистента" })).toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "Нейросети" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Запуск Claude Code" })).toBeNull();
  // Нейросеть, которая ведёт ассистента, выбирается в «Нейросети» — туда ссылка.
  await userEvent.click(screen.getByRole("button", { name: "«Нейросеть»" }));
  expect(screen.getByRole("heading", { level: 2, name: "Нейросеть" })).toBeInTheDocument();
});

test("«Дополнительно»: команда после записи, маркер видеокарты и запуск агента (вкладка «Агент»)", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="advanced" />);
  expect(await screen.findByRole("switch", { name: "Запускать команду после записи" })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Сообщать другим программам о занятости видеокарты" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Запуск агента (вкладка «Агент»)" })).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Запуск Claude Code" })).toBeInTheDocument();
});

test("«После встречи» — анализ, разметка, плеер, название (без нейросетей и Jira); «Нейросеть» — без анализа", async () => {
  render(<SettingsPane endpoint={ep} recordingsDir={null} initial="after" />);
  expect(await screen.findByRole("switch", { name: "Анализировать встречу после расшифровки" })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Улучшать расшифровку автоматически после распознавания" })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Определять категорию автоматически" })).toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "Нейросети" })).toBeNull();
  expect(screen.queryByRole("radiogroup", { name: "Прокси для подключения к нейросетям" })).toBeNull();
  expect(screen.getByRole("switch", { name: "Типы реплик: показывать" })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Подписи глав на полосе плеера" })).toBeInTheDocument();
  expect(screen.queryByRole("switch", { name: "Ссылки на задачи Jira" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Нейросеть" }));
  expect(await screen.findByRole("table", { name: "Нейросети" })).toBeInTheDocument();
  expect(screen.queryByRole("switch", { name: "Анализировать встречу после расшифровки" })).toBeNull();
  expect(screen.queryByRole("switch", { name: "Типы реплик: показывать" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Экспорт и Jira" }));
  expect(await screen.findByRole("switch", { name: "Ссылки на задачи Jira" })).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Адрес Jira" })).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "Папка для встреч" })).toBeInTheDocument();
});

test("«Тонкая настройка» объединённого раздела — одна, внизу, после всех блоков", async () => {
  const { container } = render(<SettingsPane endpoint={ep} recordingsDir={null} initial="asr" />);
  await screen.findByRole("heading", { level: 3, name: "Модели речи на компьютере" });
  expect(screen.getAllByRole("button", { name: "Тонкая настройка" })).toHaveLength(1);
  expect(container.querySelector(".settings__content > :last-child")).toHaveClass("sfine");
});

test("подзаголовки — обычным регистром: стили настроек не делают текст прописным", () => {
  for (const name of ["settings.css", "jira-settings.css"]) {
    const css = readFileSync(join(process.cwd(), "src", "features", "settings", name), "utf8");
    expect(css).not.toMatch(/text-transform:\s*uppercase/);
  }
});

test("меню: подписи групп жирные и контрастные, группы разделены чертой (просьба пользователя)", () => {
  const css = readFileSync(join(process.cwd(), "src", "features", "settings", "settings.css"), "utf8");
  const rule = (sel: string) => new RegExp(`${sel.replace(/[.+]/g, "\\$&")} \\{([^}]*)\\}`).exec(css)?.[1] ?? "";
  expect(rule(".settings__group-title")).toMatch(/font-weight: 700/);
  expect(rule(".settings__group-title")).toMatch(/color: var\(--ink\)/);
  expect(rule(".settings__group + .settings__group")).toMatch(/border-top: 1px solid var\(--hairline\)/);
});

test("меню: наведение тише выбранного (--surface-2 против --surface-3 с контуром); Jira — без старых переменных", () => {
  const css = readFileSync(join(process.cwd(), "src", "features", "settings", "settings.css"), "utf8");
  const rule = (sel: string) => new RegExp(`${sel.replace(/[.[\]"=]/g, "\\$&")} \\{([^}]*)\\}`).exec(css)?.[1] ?? "";
  expect(rule('.settings__item:hover')).toMatch(/background: var\(--surface-2\)/);
  expect(rule('.settings__item[aria-current="page"]')).toMatch(/background: var\(--surface-3\)/);
  const jira = readFileSync(join(process.cwd(), "src", "features", "settings", "jira-settings.css"), "utf8");
  expect(jira).not.toMatch(/var\(--(text|text-2|text-3|line|surface|surface-hover)\)/);
});

test("меню помещается в окно: пункты по 32 px; у каждой группы — подпись-заголовок (доводка 0.4, C4)", async () => {
  const css = readFileSync(join(process.cwd(), "src", "features", "settings", "settings.css"), "utf8");
  const rule = (sel: string) => new RegExp(`(?:^|\\n)${sel.replace(/[.+[\]"=]/g, "\\$&")} \\{([^}]*)\\}`).exec(css)?.[1] ?? "";
  expect(rule(".settings__item")).toMatch(/height: var\(--control-sm\)/);
  expect(rule(".settings__item")).toMatch(/var\(--text-ui\)/);
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  const nav = await screen.findByRole("navigation", { name: "Разделы настроек" });
  for (const title of within(nav).getAllByRole("group").map((g) => g.getAttribute("aria-labelledby")!)) {
    expect(document.getElementById(title)).toHaveClass("settings__group-title");
  }
});

test.each([
  ["recording", "speaker_name", ["speakers"]], ["recording", "auto_transcribe", ["asr"]], ["recording", "mic_device", ["sound"]],
  ["ui", "notifications", ["app"]], ["ui", "theme", []], ["auto_record", "grace_minutes", ["auto"]],
  ["asr", "device", ["asr"]], ["asr", "align", ["asr"]], ["asr", "language", ["asr"]],
  ["asr", "voice_threshold", ["speakers"]], ["asr", "overlap", ["speakers"]], ["asr", "fast_diarization", ["speakers"]], ["asr", "mic_speakers", ["speakers"]], ["asr", "mic_dedupe", ["speakers"]], ["asr", "replacements", ["dictionary"]],
  ["llm", "provider", ["ai"]], ["llm", "proxy", ["ai"]], ["llm", "model", ["ai"]], ["assist", "participant", ["assistant"]],
  ["assist", "window_seconds", ["assistant"]], ["assistant", "knowledge_dir", ["assistant"]],
  ["assistant", "auto_title", ["after"]], ["agent", "launch", ["advanced"]], ["analysis", "auto", ["after"]],
  ["analysis", "improve_auto", ["after"]],
  ["transcript_view", "types", ["after"]], ["transcript_view", "curve", ["after"]], ["transcript_view", "jira", ["after", "export"]],
  ["integrations", "jira_base_url", ["export"]], ["integrations", "gpu_marker", ["advanced"]], ["hooks", "command", ["advanced"]],
  ["export", "folder_template", ["export"]],
] as const)("sectionsOf(%s, %s) — %j", (group, key, sections) => {
  expect(sectionsOf(group, key)).toEqual(sections);
});

test("правка порога узнавания — точка у «Спикеров», в вопросе при уходе — «Спикеры»", async () => {
  const guard = { current: null } as { current: import("./SettingsPane").SettingsGuard | null };
  render(<SettingsPane endpoint={ep} recordingsDir={null} guardRef={guard} initial="speakers" />);
  fireEvent.change(await screen.findByRole("slider", { name: /Порог узнавания голоса/ }), { target: { value: "80" } });
  expect(screen.getByRole("button", { name: "Спикеры" }).querySelector("[data-dirty]")).not.toBeNull();
  expect(screen.getByRole("button", { name: "Распознавание" }).querySelector("[data-dirty]")).toBeNull();
  expect(guard.current?.dirty).toEqual(["Спикеры"]);
  expect(await guard.current!.save()).toBe(true);
  expect(api.patchSettings).toHaveBeenCalledWith(ep, { asr: { voice_threshold: 0.8 } });
});

test("поиск ждёт данных раздела: строка блока движка находится, даже если движок ответил позже 2 с", async () => {
  watchScrolls();
  // Состояние движка спрашивают и раздел, и блок «Движок и модели»: ответ — всем сразу.
  const waiting: ((s: api.EngineState) => void)[] = [];
  const answer = (s: api.EngineState) => { for (const ok of waiting.splice(0)) ok(structuredClone(s)); };
  vi.mocked(api.getEngine).mockImplementation(() => new Promise((ok) => { waiting.push(ok); }));
  render(<SettingsPane endpoint={ep} recordingsDir={null} />);
  await screen.findByRole("radiogroup", { name: "Уведомления" });
  await userEvent.type(screen.getByRole("combobox", { name: "Поиск по настройкам" }), "расположение");
  await userEvent.click(screen.getByRole("option", { name: "Распознавание › Расположение" }));
  expect(await screen.findByRole("heading", { level: 2, name: "Распознавание" })).toBeInTheDocument();
  // Прежде поиск сдавался через 20 попыток по 100 мс.
  await new Promise((r) => setTimeout(r, 2300));
  answer(structuredClone(engineState));
  const label = await screen.findByText("Расположение", { selector: ".srow__label" });
  await waitFor(() => expect(label.closest(".srow")).toHaveClass("setting-found"));
}, 10_000);

describe("«изменено» и «Сбросить раздел»", () => {
  const autoDefaults = {
    defaults: { auto_record: { processes: ["zoom.exe"], grace_minutes: 10, min_call_seconds: 120 } },
    changed: ["auto_record.min_call_seconds"],
  };
  const rowOf = (label: string) => screen.getByText(label, { selector: ".srow__label" }).closest<HTMLElement>(".srow")!;

  test("слово «изменено» — у опции, отличной от умолчания; равная умолчанию без метки", async () => {
    vi.mocked(api.getSettingsDefaults).mockResolvedValue(structuredClone(autoDefaults));
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="auto" />);
    const mark = await within(await waitFor(() => rowOf("Минимальная длительность звонка"))).findByText("изменено");
    // Текст, а не только цвет: диктор его читает.
    expect(mark).not.toHaveAttribute("aria-hidden");
    expect(within(rowOf("Ждать повторного подключения")).queryByText("изменено")).toBeNull();
    const keys = vi.mocked(api.getSettingsDefaults).mock.calls.at(-1)![1];
    expect(keys).toContain("auto_record.min_call_seconds");
    expect(keys).not.toContain("auto_record.enabled"); // переключатель живёт вне черновика
  });

  test("«Сбросить раздел»: список возвращаемых опций, значения — в черновик, пишет только «Сохранить»", async () => {
    vi.mocked(api.getSettingsDefaults).mockResolvedValue(structuredClone(autoDefaults));
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="auto" />);
    await waitFor(() => within(rowOf("Минимальная длительность звонка")).getByText("изменено"));
    await userEvent.click(screen.getByRole("button", { name: "Сбросить раздел" }));
    const dialog = screen.getByRole("alertdialog", { name: "Вернуть умолчания в разделе «Автозапись»?" });
    expect(within(dialog).getByRole("listitem")).toHaveTextContent("Минимальная длительность звонка");
    expect(within(dialog).queryByText("Ждать повторного подключения")).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Вернуть" }));
    expect(screen.getByRole("spinbutton")).toHaveValue(120);
    expect(within(rowOf("Минимальная длительность звонка")).queryByText("изменено")).toBeNull();
    expect(api.patchSettings).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.patchSettings).toHaveBeenCalledWith(ep, { auto_record: { min_call_seconds: 120 } }));
  });

  test("диалог закрыт без «Вернуть» — черновик и настройки прежние", async () => {
    vi.mocked(api.getSettingsDefaults).mockResolvedValue(structuredClone(autoDefaults));
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="auto" />);
    await waitFor(() => within(rowOf("Минимальная длительность звонка")).getByText("изменено"));
    await userEvent.click(screen.getByRole("button", { name: "Сбросить раздел" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Отмена" }));
    expect(screen.getByRole("spinbutton")).toHaveValue(60);
    expect(screen.getByRole("button", { name: "Сохранить" })).toBeDisabled();
    expect(api.patchSettings).not.toHaveBeenCalled();
  });

  test("«Сбросить раздел» в «После встречи» возвращает разметку и не трогает llm.*", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({
      ...structuredClone(settings), analysis: { chapters: false }, llm: { provider: "codex", model: "opus" },
    });
    vi.mocked(api.getSettingsDefaults).mockResolvedValue({
      defaults: { analysis: { chapters: true }, llm: { model: "" } }, changed: ["analysis.chapters", "llm.model"],
    });
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="after" />);
    await waitFor(() => expect(api.getSettingsDefaults).toHaveBeenCalled());
    const keys = vi.mocked(api.getSettingsDefaults).mock.calls.at(-1)![1];
    expect(keys).toContain("analysis.chapters");
    expect(keys.filter((k: string) => k.startsWith("llm."))).toEqual([]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Сбросить раздел" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Сбросить раздел" }));
    const dialog = screen.getByRole("alertdialog", { name: "Вернуть умолчания в разделе «После встречи»?" });
    expect(within(dialog).getByRole("listitem")).toHaveTextContent("Главы");
    await userEvent.click(within(dialog).getByRole("button", { name: "Вернуть" }));
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.patchSettings).toHaveBeenCalledWith(ep, { analysis: { chapters: true } }));
  });

  test("«Сбросить раздел» в «После встречи» возвращает разметку и не трогает llm.*", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({
      ...structuredClone(settings), analysis: { chapters: false }, llm: { provider: "codex", model: "opus" },
    });
    vi.mocked(api.getSettingsDefaults).mockResolvedValue({
      defaults: { analysis: { chapters: true }, llm: { model: "" } }, changed: ["analysis.chapters", "llm.model"],
    });
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="after" />);
    await waitFor(() => expect(api.getSettingsDefaults).toHaveBeenCalled());
    const keys = vi.mocked(api.getSettingsDefaults).mock.calls.at(-1)![1];
    expect(keys).toContain("analysis.chapters");
    expect(keys.filter((k: string) => k.startsWith("llm."))).toEqual([]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Сбросить раздел" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Сбросить раздел" }));
    const dialog = screen.getByRole("alertdialog", { name: "Вернуть умолчания в разделе «После встречи»?" });
    expect(within(dialog).getByRole("listitem")).toHaveTextContent("Главы");
    await userEvent.click(within(dialog).getByRole("button", { name: "Вернуть" }));
    await userEvent.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(api.patchSettings).toHaveBeenCalledWith(ep, { analysis: { chapters: true } }));
  });

  test("нечего возвращать — «Сбросить раздел» недоступна; раздел без опций по умолчанию — кнопки нет", async () => {
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="auto" />);
    expect(await screen.findByRole("button", { name: "Сбросить раздел" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Категории" }));
    expect(screen.queryByRole("button", { name: "Сбросить раздел" })).toBeNull();
  });
});

describe("«Подобрать под этот компьютер» и «Как сейчас настроено»", () => {
  const STOCK = "Systran/faster-whisper-large-v3";
  const MLX = "mlx-community/whisper-large-v3-turbo";
  /** Каталог с языками моделей (как у резидента) и стоковой large-v3. */
  const fullCatalogue = (over: { gigaam?: boolean; mlx?: boolean } = {}): api.ModelsState => {
    const c = catalogue();
    c.items = c.items.map((m) => ({
      ...m,
      language: m.id === "large-v3" || m.backend === "gigaam" ? "ru" : "multi",
      ...(m.id === "gigaam/v3_e2e_rnnt" && over.gigaam === false ? { downloaded: false, size_on_disk: 0 } : {}),
    }));
    c.items.push(modelItem({ id: STOCK, backend: "faster-whisper", title: "Whisper large-v3 — стоковая", size_gb: 3.1, language: "multi" }));
    if (over.mlx) {
      c.items.push(modelItem({ id: MLX, backend: "mlx-whisper", title: "Whisper large-v3 turbo — MLX (Mac)", size_gb: 1.6, language: "multi" }));
    }
    return c;
  };
  const open = async (engine: Partial<api.EngineState> | null, asr: Record<string, unknown>, models = fullCatalogue()) => {
    if (engine) vi.mocked(api.getEngine).mockResolvedValue({ ...structuredClone(engineState), ...engine });
    vi.mocked(api.getSettings).mockResolvedValue({ ...structuredClone(settings), asr: { ...settings.asr, ...asr } });
    vi.mocked(api.getModels).mockResolvedValue(models);
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="asr" />);
  };
  const fitButton = () => screen.findByRole("button", { name: /Подобрать под этот компьютер|Уже подобрано/ });
  const nowLine = () => screen.findByRole("group", { name: "Как сейчас настроено" });
  const NO_GPU = { flavor: "cpu" as const, gpu: { available: false, name: null }, cuda_ok: false, cuda_reason: "видеокарта NVIDIA не найдена" };

  test("машина без NVIDIA: в черновик — GigaAM на процессоре, список изменений и скачивания; без «Сохранить» ничего не пишется", async () => {
    await open(NO_GPU, { device: "cuda", cpu_backend: "faster-whisper", cpu_model: "large-v3" }, fullCatalogue({ gigaam: false }));
    const button = await fitButton();
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    const changes = screen.getByRole("list", { name: "Что изменится" });
    expect(changes).toHaveTextContent("Устройство: Видеокарта → Авто");
    expect(changes).toHaveTextContent("Движок на процессоре: Whisper → GigaAM");
    // Whisper процессора — только для записей не на русском: русский fine-tune меняется на лёгкую многоязычную.
    expect(changes).toHaveTextContent(
      "Whisper на процессоре для записей не на русском: Whisper large-v3 — русский fine-tune → Whisper medium");
    const downloads = screen.getByRole("list", { name: "Что скачать" });
    expect(downloads).toHaveTextContent("GigaAM v3 — русский — 0,45 ГБ");
    expect(downloads).toHaveTextContent("Whisper medium — 1,5 ГБ");
    expect(screen.getByText(/Всего 1,95 ГБ/)).toBeInTheDocument();
    expect(screen.getByText(/без видеокарты NVIDIA/, { selector: ".fit__title" })).toBeInTheDocument();
    // Значения — в черновике: строка процессора уже с GigaAM, кнопка — «Уже подобрано».
    expect(within(deviceRow("Процессор")).getByRole("radio", { name: "GigaAM" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Уже подобрано" })).toBeDisabled();
    expect(api.patchSettings).not.toHaveBeenCalled();
    expect(await savedPatch()).toEqual({ asr: { device: "auto", cpu_backend: "gigaam", cpu_model: "medium" } });
  });

  test("Mac (движок для Apple Silicon): одна модель на все встречи — GigaAM на видеоядрах, без строк видеокарты", async () => {
    await open({ flavor: "mac", gpu: { available: false, name: null }, cuda_ok: false, cuda_reason: "видеокарта NVIDIA не найдена" },
      { device: "auto", cpu_backend: "faster-whisper", cpu_model: "medium" }, fullCatalogue({ mlx: true, gigaam: false }));
    const button = await fitButton();
    await waitFor(() => expect(button).toBeEnabled());
    // Устройство и строки видеокарты и процессора — только на Windows.
    expect(screen.queryByRole("radiogroup", { name: "Устройство" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Видеокарта" })).toBeNull();
    await userEvent.click(button);
    expect(screen.getByText(/Mac/, { selector: ".fit__title" })).toHaveTextContent("GigaAM на видеоядрах (MPS)");
    const changes = screen.getByRole("list", { name: "Что изменится" });
    expect(changes).toHaveTextContent("Модель распознавания: Whisper medium → GigaAM v3 — русский");
    expect(changes).not.toHaveTextContent("Устройство");
    const downloads = screen.getByRole("list", { name: "Что скачать" });
    expect(downloads).toHaveTextContent("GigaAM v3 — русский — 0,45 ГБ");
    expect(downloads).not.toHaveTextContent("MLX");
    expect(api.patchSettings).not.toHaveBeenCalled();
    expect(await savedPatch()).toEqual({ asr: { cpu_backend: "gigaam" } });
  });

  test("NVIDIA с CUDA: GigaAM для русского, многоязычный Whisper на видеокарте для остальных", async () => {
    await open({ cuda_ok: true }, { device: "cpu", backend: "faster-whisper", model: "large-v3" });
    const button = await fitButton();
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    const changes = screen.getByRole("list", { name: "Что изменится" });
    expect(changes).toHaveTextContent("Устройство: Процессор → Авто");
    expect(changes).toHaveTextContent("Движок на видеокарте: Whisper → GigaAM");
    expect(changes).toHaveTextContent(
      "Whisper на видеокарте для записей не на русском: Whisper large-v3 — русский fine-tune → Whisper large-v3 — стоковая");
    expect(screen.getByRole("list", { name: "Что скачать" })).toHaveTextContent("Whisper large-v3 — стоковая — 3,1 ГБ");
    expect(screen.getByText(/RTX 5070 Ti/, { selector: ".fit__title" })).toBeInTheDocument();
    expect(await savedPatch()).toEqual({ asr: { device: "auto", backend: "gigaam", model: STOCK } });
  });

  test("значения уже подходят — «Уже подобрано», кнопка недоступна", async () => {
    await open({ cuda_ok: true }, { device: "auto", backend: "gigaam", model: STOCK, gigaam_model: "v3_e2e_rnnt" });
    await waitFor(async () => expect(await fitButton()).toHaveAccessibleName("Уже подобрано"));
    expect(await fitButton()).toBeDisabled();
  });

  test("сведения о машине ещё загружаются — кнопка недоступна", async () => {
    vi.mocked(api.getEngine).mockImplementation(() => new Promise(() => {}));
    await open(null, {});
    const button = await fitButton();
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleName("Подобрать под этот компьютер");
    expect(screen.getByText("Узнаю, что это за компьютер…")).toBeInTheDocument();
  });

  test("«Распознавание»: строка «Как сейчас» — по сохранённым настройкам; часть — ссылка к опции", async () => {
    await open(NO_GPU, { device: "auto", cpu_backend: "gigaam", cpu_model: "medium" });
    const line = await nowLine();
    await waitFor(() => expect(line).toHaveTextContent(
      "процессор · GigaAM v3 — русский · не на русском — Whisper medium · речь на русском"));
    // Несохранённый черновик строку не меняет.
    await userEvent.click(within(deviceRow("Процессор")).getByRole("radio", { name: "Whisper" }));
    expect(line).toHaveTextContent("GigaAM v3 — русский");
    await userEvent.click(within(line).getByRole("button", { name: "речь на русском" }));
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Язык речи" })).toHaveFocus());
    // Движок — в строке того устройства, что распознаёт (процессор), а не в первой строке «Движок».
    await userEvent.click(within(line).getByRole("button", { name: "GigaAM v3 — русский" }));
    await waitFor(() => expect(within(deviceRow("Процессор")).getByRole("radio", { name: "Whisper" })).toHaveFocus());
  });

  test("«Спикеры», «Нейросеть», «После встречи», «Ассистент»: строки «Как сейчас» по сохранённым настройкам", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({
      ...structuredClone(settings),
      asr: { ...settings.asr, overlap: true, fast_diarization: false, voice_threshold: 0.75, mic_speakers: true, mic_dedupe: false },
      llm: { provider: "codex", enabled: ["claude-code", "codex"] },
      analysis: { auto: false },
      assist: { participant: true, profile: "work", frequency: "normal" },
      assistant: { knowledge_dir: "C:\\kb\\Work" },
    });
    vi.mocked(api.getAssistant).mockResolvedValue({
      provider: "codex", setting: "codex", checking: false, knowledge_dir: null,
      available: { "claude-code": { found: true, path: "claude" }, codex: { found: true, path: "codex" } },
    });
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="speakers" />);
    expect(await nowLine()).toHaveTextContent(
      "pyannote · порог узнавания 75% · нахлёст отмечается · голоса в микрофоне различаются · повторы не убираются");
    await userEvent.click(screen.getByRole("button", { name: "Нейросеть" }));
    expect(await nowLine()).toHaveTextContent(/: по умолчанию — Codex · включены: Claude Code, Codex$/);
    await userEvent.click(screen.getByRole("button", { name: "После встречи" }));
    expect(await nowLine()).toHaveTextContent(/: без анализа после расшифровки · /);
    await userEvent.click(screen.getByRole("button", { name: "Ассистент" }));
    const line = await nowLine();
    expect(line).toHaveTextContent("участник встречи · ведёт Codex · профиль «Рабочая встреча» · пишет обычно · база знаний — Work");
    // Ссылка на нейросеть ведёт в «Нейросеть», к таблице нейросетей.
    await userEvent.click(within(line).getByRole("button", { name: "ведёт Codex" }));
    expect(await screen.findByRole("heading", { level: 2, name: "Нейросеть" })).toBeInTheDocument();
  });

  test("«Нейросеть»: подбор выключает не найденные на машине нейросети и ничего не включает", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({
      ...structuredClone(settings),
      llm: { provider: "auto", enabled: ["claude-code", "codex", "opencode"] },
      analysis: { auto: false },
    });
    vi.mocked(api.getAssistant).mockResolvedValue({
      provider: "claude-code", setting: "auto", checking: false, knowledge_dir: null,
      available: { "claude-code": { found: true, path: "claude" }, codex: { found: false }, opencode: { found: false } },
    });
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="models" />);
    const button = await fitButton();
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    const changes = screen.getByRole("list", { name: "Что изменится" });
    expect(changes).toHaveTextContent("Выключить Codex — не найден на этом компьютере");
    expect(changes).toHaveTextContent("Выключить OpenCode — не найден на этом компьютере");
    expect(screen.getByText("Скачивать ничего не нужно.")).toBeInTheDocument();
    expect(api.patchSettings).not.toHaveBeenCalled();
    expect(await savedPatch()).toEqual({ llm: { enabled: ["claude-code"] } });
  });

  test("«Нейросеть»: пока сведения о нейросетях на машине не пришли — кнопка недоступна", async () => {
    vi.mocked(api.getAssistant).mockImplementation(() => new Promise(() => {}));
    render(<SettingsPane endpoint={ep} recordingsDir={null} initial="models" />);
    expect(await fitButton()).toBeDisabled();
  });
});
