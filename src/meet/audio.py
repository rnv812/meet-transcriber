import shutil
import subprocess
import sys
from pathlib import Path


def ensure_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        install = {"win32": "winget install Gyan.FFmpeg", "darwin": "brew install ffmpeg"}.get(
            sys.platform, "пакетным менеджером системы")
        raise SystemExit(
            f"ffmpeg не найден. Установите: {install} "
            "и перезапустите терминал."
        )


def shift_filter(offset_s: float) -> str | None:
    """Фильтр ffmpeg, сдвигающий звук во времени (сдвиг микрофона старой
    записи, meet.track_sync): больше нуля — столько секунд тишины в начале,
    меньше нуля — начало обрезано на столько же; ноль — None. Один на
    расшифровку, плеер и объединение — сдвиг везде одинаковый."""
    if offset_s > 0:
        # all=1 — на каждом канале: дорожка может быть стерео.
        return f"adelay=delays={round(offset_s * 1000, 3)}:all=1"
    if offset_s < 0:
        return f"atrim=start={-offset_s:.6f},asetpts=PTS-STARTPTS"
    return None


def to_wav16k(src: Path, dst: Path, normalize: bool = False, offset_s: float = 0.0) -> Path:
    """Любой аудио/видеофайл → mono 16 kHz wav (вход для ASR и диаризации).

    normalize=True добавляет loudness-нормализацию (EBU R128, loudnorm) — для
    тихой дальней дорожки (звук собеседников из звонка), чтобы поднять её до
    уровня, на котором ASR работает стабильнее. Микрофон не нормализуем.

    offset_s сдвигает звук во времени (сдвиг микрофона старой записи,
    meet.track_sync): больше нуля — столько секунд тишины в начале, меньше
    нуля — начало обрезано на столько же. Меняется только `dst`, исходный
    файл ffmpeg лишь читает.
    """
    ensure_ffmpeg()
    cmd = ["ffmpeg", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000"]
    filters = []
    if normalize:
        filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    if offset_s:
        filters.append(shift_filter(offset_s))
    if filters:
        cmd += ["-af", ",".join(filters)]
    cmd.append(str(dst))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg не смог обработать {src}:\n{proc.stderr[-500:]}")
    return dst


def pcm16_to_float32_mono(data: bytes, channels: int) -> "np.ndarray":
    """Сырые int16 PCM байты (interleaved) → mono float32 в диапазоне [-1, 1]."""
    import numpy as np

    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples.astype(np.float32)


def resample_to_16k(audio: "np.ndarray", src_rate: int) -> "np.ndarray":
    """Передискретизация mono float32 в 16 кГц (вход Whisper). В памяти, без ffmpeg."""
    import numpy as np
    from scipy.signal import resample

    if src_rate == 16000:
        return audio.astype(np.float32)
    n = int(round(len(audio) * 16000 / src_rate))
    return resample(audio, n).astype(np.float32)


def compute_gain(audio: "np.ndarray", target_rms: float = 0.1) -> float:
    """Множитель, поднимающий RMS аудио к target_rms (грубая нормализация far-end,
    замена офлайновому EBU R128 на время живого режима). Тишина → 1.0."""
    import numpy as np

    rms = float(np.sqrt(np.mean(np.square(audio)))) if len(audio) else 0.0
    if rms < 1e-6:
        return 1.0
    return target_rms / rms


# Потолок пика после гейна far-end (`apply_gain`): чуть ниже полной шкалы.
PEAK_MAX = 0.99


def apply_gain(audio: "np.ndarray", gain: float) -> "np.ndarray":
    """Применить множитель без клиппинга: кусок, пик которого множитель вывел
    бы за PEAK_MAX, усиливается ровно до PEAK_MAX. Срезанные пики искажают
    тембр: распознавание текста их переносит, эмбеддинги голоса — нет
    (сходство с образцом падало с ~0.8 до ~0.5, live-имена не ставились)."""
    import numpy as np

    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak > 0.0:
        gain = min(gain, PEAK_MAX / peak)
    return (audio * gain).astype(np.float32)
