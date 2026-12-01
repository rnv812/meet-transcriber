"""Голоса живого режима: эмбеддинг WeSpeaker (та же модель, что внутри pyannote
community-1 — подпапка embedding того же чекпойнта, поэтому векторы
косинус-совместимы с центроидами базы voices/ и образцом владельца), база
голосов и образец владельца. Решения об именах — по накопленным онлайн-
кластерам (meet.live_voices), а не по одному сегменту: короткий клип против
центроида встречи порог узнавания почти никогда не проходит (калибровка T0)."""

import numpy as np

from meet.voices import load_voices

# Короче секунды эмбеддинг неустойчив (и упирается в min_num_samples модели —
# та возвращает NaN, не ошибку): такие сегменты берут голос соседнего
# (meet.live_voices.EMBED_MIN_S).
MIN_SECONDS = 1.0
SAMPLE_RATE = 16000
# Потоков torch на эмбеддинг: с потоками по умолчанию время на гибридных ядрах
# скачет 170–1300 мс на сегмент, с 4 — 60–110 мс (калибровка T0).
EMBED_THREADS = 4


def _capped(call):
    """`call()` с потоками torch не больше EMBED_THREADS, потом — как было.
    Распознавание и эмбеддинги идут в одном рабочем потоке живого режима
    по очереди, так что временное урезание чужих вызовов не задевает."""
    try:
        import torch

        before = torch.get_num_threads()
    except Exception:
        return call()
    if before <= EMBED_THREADS:
        return call()
    torch.set_num_threads(EMBED_THREADS)
    try:
        return call()
    finally:
        torch.set_num_threads(before)


def _embedder_device() -> str:
    """cuda — когда torch видит видеокарту (`asr.torch_device`: не профиль
    CPU, не «Процессор» в настройках, без сбоя CUDA у torch), чем бы ни
    распознавался текст; mps — на Mac с видеоядрами; иначе cpu."""
    from meet import asr

    return asr.torch_device()


def _build_embedder(device: str):
    import torch

    from meet.diarize import load_speaker_embedding

    # Скачанная модель — с диска, без запросов к Hugging Face и токена;
    # телеметрию pyannote выключает загрузчик (живой процесс — не задача).
    model = load_speaker_embedding(torch.device(device))

    def embed(audio: np.ndarray) -> np.ndarray:
        wav = torch.from_numpy(audio).float()[None, None, :]
        out = model(wav) if device in ("cuda", "mps") else _capped(lambda: model(wav))
        return np.asarray(out[0])

    return embed


def _model_on_disk() -> bool:
    """Модель голосов (подпапка embedding чекпойнта диаризации) скачана."""
    try:
        from meet import models
        from meet.diarize import DIARIZATION_MODEL

        return models.local_snapshot(DIARIZATION_MODEL,
                                     required=("embedding/pytorch_model.bin",)) is not None
    except Exception:
        return False


def _load_embedder():
    """Реальный эмбеддер: np.float32 16 кГц -> np.ndarray (256,). Видеокарта,
    если она рабочая; не нашлись библиотеки CUDA — один повтор на процессоре.
    MPS (Mac) — так же: сбой операции на видеоядрах (`memory.mps_failed`) —
    процессор, на пробе и на живом сегменте.

    torch грузит cuDNN лениво, на первой свёртке: поэтому на видеокарте сразу
    пробный эмбеддинг секунды тишины, а если библиотека всё же отвалится на
    живом сегменте — эмбеддер один раз переезжает на процессор там же."""
    from meet import asr, memory

    device = _embedder_device()
    def to_cpu(e) -> bool:
        """Сбой видеокарты или видеоядер, после которого считаем на процессоре."""
        if device == "cuda" and asr.missing_cuda_library(e):
            asr.torch_cuda_failed(e)
            return True
        return device == "mps" and memory.mps_failed(e, "Голоса")

    try:
        embed = _build_embedder(device)
        if device != "cpu":
            embed(np.zeros(SAMPLE_RATE, dtype=np.float32))
    except Exception as e:
        if to_cpu(e):
            return _build_embedder("cpu")
        raise
    if device == "cpu":
        return embed
    current = {"embed": embed, "on_gpu": True}

    def guarded(audio: np.ndarray) -> np.ndarray:
        try:
            return current["embed"](audio)
        except Exception as e:
            if not (current["on_gpu"] and to_cpu(e)):
                raise
            current["on_gpu"] = False
            current["embed"] = _build_embedder("cpu")
            return current["embed"](audio)

    return guarded


# Почему микрофон не делится на голоса — одна формулировка во всех строках журнала.
NO_OWNER_SAMPLE = "нет образца вашего голоса"


class VoiceMatcher:
    """База голосов, образец владельца и эмбеддер для живого режима.

    `load()` грузит эмбеддер всегда: собеседники делятся по голосам и без
    базы («Собеседник 1», «Собеседник 2»), база даёт им имена, образец
    владельца — людей рядом в микрофоне. `live_voices()` — онлайн-кластеры
    дорожек (meet.live_voices).
    Порог имени — T_live из настроек (`mic_split.live_threshold(
    asr.voice_threshold)`), микрофон делится по голосам при
    `asr.mic_speakers`. `embed_fn` инжектируется в тестах."""

    def __init__(self, base=None, embed_fn=None, threshold: float | None = None,
                 owner=None, mic: bool | None = None, log=print) -> None:
        self.base = base
        self.owner = owner
        self._embed = embed_fn
        self.threshold = threshold
        self.mic = mic
        self._log = log

    @property
    def enabled(self) -> bool:
        return self._embed is not None

    def _settings(self) -> None:
        """Порог имени и «делить микрофон» — из настроек, если не заданы."""
        if self.threshold is not None and self.mic is not None:
            return
        from meet import mic_split

        try:
            from meet import settings

            asr = settings.load().asr
            voice_threshold, mic = asr.voice_threshold, asr.mic_speakers
        except Exception:
            from meet.settings import VOICE_THRESHOLD

            voice_threshold, mic = VOICE_THRESHOLD, True
        if self.threshold is None:
            self.threshold = mic_split.live_threshold(voice_threshold)
        if self.mic is None:
            self.mic = bool(mic)

    def load(self) -> None:
        if self.base is None:
            self.base = load_voices()
        if self.owner is None:
            try:
                from meet import owner_voice

                self.owner = owner_voice.load()
            except Exception as e:
                self._log(f"голоса: образец владельца не прочитан ({type(e).__name__}: {e})")
                self.owner = []
        self._settings()
        if self._embed is None and not self.base and not (self.owner and self.mic)                 and not _model_on_disk():
            # Называть некого и микрофон не делится: модель нужна только для
            # собеседников звонка — качать её посреди встречи не будем (как и
            # Whisper, `live_asr`). Скачается с моделью диаризации.
            self._log("голоса: модель голосов не скачана — собеседники не делятся по голосам "
                      "(скачайте модель диаризации в «Распознавание» → «Модели речи на компьютере»)")
            return
        if self._embed is None:
            try:
                self._embed = _load_embedder()
            except Exception as e:
                self._log(f"голоса: опознание в живом режиме недоступно ({type(e).__name__}: {e})"
                          " — имена появятся после расшифровки")
                return
        # Собеседники делятся по голосам и без базы — эмбеддер нужен всегда.
        parts = [f"{len(self.base)} чел. в базе" if self.base else "база пуста: собеседники без имён"]
        if self.owner:
            parts.append("микрофон по голосам" if self.mic else "образец владельца есть, "
                         "микрофон не делится (настройки)")
        elif self.mic:
            # Без образца микрофон весь владельца: люди рядом (встреча за одним
            # ноутбуком) подписываются «Вы» — причина должна быть видна в журнале.
            parts.append(f"микрофон не делится: {NO_OWNER_SAMPLE}")
        self._log(f"голоса: live-имена включены ({', '.join(parts)}, порог {self.threshold:.2f})")

    def live_voices(self, defaults: dict | None = None, log=None):
        """Онлайн-кластеры дорожек (meet.live_voices.LiveVoices) или None —
        эмбеддера нет."""
        if not self.enabled:
            return None
        from meet.live_voices import LiveVoices

        self._settings()
        return LiveVoices(self._embed, self.base, self.owner, name_threshold=self.threshold,
                          defaults=defaults, mic=self.mic, log=log or self._log)
