import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { V4Offer } from "../../lib/api";
import type { Job } from "../../lib/types";
import { sizeText, V4_DONE_TEXT, V4_OFFER_TEXT, V4OfferPlaque } from "./V4OfferPlaque";

const h = vi.hoisted(() => ({ getV4Offer: vi.fn(), answerV4Offer: vi.fn(), getJobs: vi.fn() }));
vi.mock("../../lib/api", () => ({ getV4Offer: h.getV4Offer, answerV4Offer: h.answerV4Offer, getJobs: h.getJobs }));

const ep = { base: "/api", token: null };
const V4_SIZE = 486368170 + 14686 + 15374;

const offer = (patch: Partial<V4Offer> = {}): V4Offer => ({
  state: "pending", model: "v4_rnnt", size: V4_SIZE, downloaded: false, job: null, error: null, ...patch,
});
const job = (state: Job["state"]): Job => ({
  id: "j1", kind: "download-model", folder: "gigaam/v4_rnnt", state, done: 100 * 1024 ** 2, total: V4_SIZE,
} as Job);

beforeEach(() => {
  h.getV4Offer.mockReset();
  h.answerV4Offer.mockReset();
  h.getJobs.mockReset();
  h.getJobs.mockResolvedValue({ items: [] });
});

test("размер загрузки — в мегабайтах или гигабайтах", () => {
  expect(sizeText(V4_SIZE)).toBe("464 МБ");
  expect(sizeText(1574887968 + 54214 + 26877)).toBe("1,5 ГБ");
});

test("предложение: текст с размером и две кнопки; «Не сейчас» убирает плашку", async () => {
  h.getV4Offer.mockResolvedValue(offer());
  h.answerV4Offer.mockResolvedValue(offer({ state: "declined" }));
  render(<V4OfferPlaque endpoint={ep} />);
  const region = await screen.findByRole("region", { name: "Предложение: новая модель распознавания" });
  expect(region).toHaveTextContent(V4_OFFER_TEXT);
  expect(region).toHaveTextContent("загрузка 464 МБ");
  await userEvent.click(screen.getByRole("button", { name: "Не сейчас" }));
  expect(h.answerV4Offer).toHaveBeenCalledWith(ep, "decline");
  await vi.waitFor(() => expect(screen.queryByRole("region")).toBeNull());
  expect(screen.queryByText(V4_DONE_TEXT)).toBeNull();
});

test("загрузка: ход полоской, кнопки заблокированы; готово — плашки нет, разовое уведомление", async () => {
  h.getV4Offer.mockResolvedValue(offer());
  h.answerV4Offer.mockResolvedValue(offer({ job: job("running") }));
  render(<V4OfferPlaque endpoint={ep} />);
  await userEvent.click(await screen.findByRole("button", { name: "Скачать и перейти" }));
  expect(h.answerV4Offer).toHaveBeenCalledWith(ep, "accept");
  expect(await screen.findByLabelText("Загрузка GigaAM-v4")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Скачать и перейти" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Не сейчас" })).toBeDisabled();

  h.getJobs.mockResolvedValue({ items: [job("done")] });
  h.getV4Offer.mockResolvedValue(offer({ state: "accepted", model: "v4_rnnt", downloaded: true }));
  await vi.waitFor(() => expect(screen.queryByRole("region")).toBeNull(), { timeout: 4000 });
  expect(screen.getByRole("group", { name: V4_DONE_TEXT })).toBeInTheDocument();
});

test("загрузка, начатая до закрытия окна, подхватывается при открытии", async () => {
  h.getV4Offer.mockResolvedValue(offer({ job: job("running") }));
  render(<V4OfferPlaque endpoint={ep} />);
  expect(await screen.findByLabelText("Загрузка GigaAM-v4")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Скачать и перейти" })).toBeDisabled();
});

test("ошибка загрузки: текст и «Повторить», которое снова ставит загрузку", async () => {
  h.getV4Offer.mockResolvedValue(offer({ error: "GigaAM: не удалось скачать v4_rnnt.ckpt (нет связи)" }));
  h.answerV4Offer.mockResolvedValue(offer({ job: job("queued") }));
  render(<V4OfferPlaque endpoint={ep} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось скачать: GigaAM: не удалось скачать v4_rnnt.ckpt (нет связи)");
  await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
  expect(h.answerV4Offer).toHaveBeenCalledWith(ep, "accept");
  expect(await screen.findByLabelText("Загрузка GigaAM-v4")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test.each([
  ["новая установка", ""],
  ["отказался", "declined"],
  ["уже перешёл", "accepted"],
] as const)("плашки нет: %s", async (_why, state) => {
  h.getV4Offer.mockResolvedValue(offer({ state }));
  const { container } = render(<V4OfferPlaque endpoint={ep} />);
  await vi.waitFor(() => expect(h.getV4Offer).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 10));
  expect(container).toBeEmptyDOMElement();
});

test("старый резидент без предложения — плашки нет", async () => {
  h.getV4Offer.mockRejectedValue(new Error("404"));
  const { container } = render(<V4OfferPlaque endpoint={ep} />);
  await vi.waitFor(() => expect(h.getV4Offer).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 10));
  expect(container).toBeEmptyDOMElement();
});
