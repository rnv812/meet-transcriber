"""Замер GigaAM v3 против v4 на своих записях: скорость и расхождение текста.

Запуск — интерпретатором движка Meet с установленным пакетом GigaAM, из корня
репозитория (PYTHONPATH=src — проверяется код из исходников):

    PYTHONPATH=src <движок>/Scripts/python scripts/bench_gigaam.py
    PYTHONPATH=src <движок>/Scripts/python scripts/bench_gigaam.py папка_записи --devices cpu

Без аргументов берутся последние `--last` записей из папки записей Meet. Каждая
дорожка (`sys.opus`, `mic.opus`) переводится в wav 16 кГц во временную папку,
участки речи находит Silero один раз на дорожку — все модели получают одни и те
же куски. Модели при необходимости скачиваются в папку моделей Meet.

`--stream` — замер живого потока: обе дорожки записи идут в потоковую модель
одновременно, пакетами по такту живого режима (0,25 с), отрезок закрывается в
паузе между участками речи (как у живого режима). Итог — сколько секунд
распознавания ушло на секунду встречи (две дорожки вместе): меньше 1 — поток
успевает за реальным временем. Код выхода 1 — на процессоре не успевает.

    PYTHONPATH=src <движок>/Scripts/python scripts/bench_gigaam.py папка_записи --stream

В вывод — только числа: длительность звука, секунд распознавания на секунду
звука, число слов, доля слов, отличающихся от первой модели списка, и
отношение скорости каждой модели к первой. Текст встреч никуда не выводится и
не сохраняется; временная папка удаляется.
"""

import argparse
import difflib
import re
import sys
import tempfile
import time
import wave
from pathlib import Path

TRACKS = ("sys.opus", "mic.opus")
# v4 на процессоре не медленнее v3 больше чем на столько.
SLOWER_LIMIT = 1.2


def _norm(text: str) -> str:
    """Слово без пунктуации и регистра: сравниваем распознанное, а не оформление."""
    return re.sub(r"[^\w]+", "", text.lower().replace("ё", "е"))


def changed_share(ref: list[str], hyp: list[str]) -> float:
    """Доля слов, отличающихся от эталона (вставки, замены, пропуски — от числа
    слов эталона)."""
    ref = [w for w in map(_norm, ref) if w]
    hyp = [w for w in map(_norm, hyp) if w]
    if not ref:
        return 0.0 if not hyp else 1.0
    sm = difflib.SequenceMatcher(None, ref, hyp, autojunk=False)
    changed = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
    return changed / len(ref)


def _recordings(args) -> list[Path]:
    if args.paths:
        return [Path(p) for p in args.paths]
    from meet import paths

    root = paths.default_recordings_dir()
    folders = sorted((p for p in root.iterdir() if p.is_dir() and any((p / t).exists() for t in TRACKS)),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    return folders[: args.last]


def _tracks(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return [path / t for t in TRACKS if (path / t).exists()]


def _duration(wav: Path) -> float:
    with wave.open(str(wav), "rb") as wf:
        return wf.getnframes() / wf.getframerate()


def _devices(wanted: list[str]) -> list[str]:
    out = []
    for device in wanted:
        if device == "cuda":
            try:
                import torch

                if not torch.cuda.is_available():
                    print("cuda: видеокарты нет — пропуск")
                    continue
            except ImportError:
                continue
        out.append(device)
    return out


def _packet_ends(regions: list[tuple[float, float]], step_s: float) -> set[int]:
    """Номера пакетов, после которых отрезок закрывается: пакет, в котором
    кончился участок речи (дальше пауза)."""
    return {int(end / step_s) for _start, end in regions}


def bench_stream(recording: Path, name: str, devices: list[str], step_s: float,
                 seconds: float | None) -> int:
    """Две дорожки записи — в потоковую модель одновременно, по пакету каждой
    дорожки на такт (см. модуль). → 1, если на процессоре не успевает."""
    import numpy as np
    import torch

    from meet import audio, gigaam_asr, live_asr, memory

    code = 0
    with tempfile.TemporaryDirectory(prefix="meet-bench-stream-") as td:
        tracks = []
        for k, track in enumerate(_tracks(recording), 1):
            wav = audio.to_wav16k(track, Path(td) / f"t{k}.wav")
            samples, sr = gigaam_asr._read_wav(wav)
            data = samples.astype(np.float32) / 32768.0
            if seconds:
                data = data[: int(seconds * sr)]
            regions = gigaam_asr.speech_regions(data, sr)
            tracks.append((data, _packet_ends(regions, step_s)))
        if not tracks:
            print("в записи нет дорожек")
            return 2
        sr = gigaam_asr.SAMPLE_RATE
        n = int(step_s * sr)
        total_s = max(len(d) for d, _ in tracks) / sr
        for device in devices:
            model = gigaam_asr.load(name, device)
            if device == "cpu":
                torch.set_num_threads(live_asr._default_threads())
            streams = [live_asr.make_stream(model) for _ in tracks]
            noise = np.random.default_rng(0).normal(0, 0.05, sr).astype(np.float32)
            streams[0].partial(noise)  # прогрев
            streams[0].flush()
            streams[0].reset()
            times: list[float] = []
            words = 0
            started = time.perf_counter()
            packets = max((len(d) + n - 1) // n for d, _ in tracks)
            for i in range(packets):
                for stream, (data, ends) in zip(streams, tracks):
                    packet = data[i * n:(i + 1) * n]
                    if not len(packet):
                        continue
                    t0 = time.perf_counter()
                    _text, got = stream.partial(packet)
                    words += len(got)
                    if i in ends or (i + 1) * n >= len(data):
                        _text, got = stream.flush()
                        words += len(got)
                        stream.reset()
                    times.append(time.perf_counter() - t0)
            spent = time.perf_counter() - started
            rate = spent / max(total_s, 1e-9)
            times.sort()
            p90 = times[min(len(times) - 1, int(len(times) * 0.9))] if times else 0.0
            print(f"поток {device} {name}, дорожек {len(tracks)}, пакет {step_s:.2f} с, "
                  f"контекст {live_asr.STREAM_CONTEXT_MS} мс: встреча {total_s:.0f} с, "
                  f"распознавание {spent:.1f} с, {rate:.3f} с на секунду встречи, "
                  f"пакет p90 {p90 * 1000:.0f} мс, max {times[-1] * 1000 if times else 0:.0f} мс, "
                  f"слов {words} — {'успевает' if rate < 1 else 'не успевает'}")
            if device == "cpu" and rate >= 1:
                code = 1
            del streams, model
            memory.release(sys.modules.get("torch"))
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="папки записей или звуковые файлы")
    parser.add_argument("--last", type=int, default=3, help="сколько последних записей взять")
    parser.add_argument("--models", nargs="+", default=["v3_e2e_rnnt", "v4_rnnt"],
                        help="модели GigaAM; первая — эталон для сравнения")
    parser.add_argument("--devices", nargs="+", default=["cpu", "cuda"])
    parser.add_argument("--stream", action="store_true",
                        help="замер живого потока на двух дорожках первой записи")
    parser.add_argument("--step", type=float, default=0.25, help="пакет потока, секунды")
    parser.add_argument("--seconds", type=float, default=None,
                        help="поток: только первые столько секунд записи")
    args = parser.parse_args(argv)

    from meet import audio, gigaam_asr, memory

    if not gigaam_asr.installed():
        print("пакет GigaAM не установлен")
        return 2
    recordings = _recordings(args)
    if not recordings:
        print("записей нет")
        return 2
    devices = _devices(args.devices)
    if args.stream:
        name = next((m for m in args.models if m.startswith("v4")), "v4_rnnt")
        return bench_stream(recordings[0], name, devices, args.step, args.seconds)
    # (устройство, модель) → [секунд распознавания, секунд звука]
    totals: dict[tuple[str, str], list[float]] = {}
    # (дорожка, устройство) → слова первой модели списка, только в памяти
    refs: dict[tuple[str, str], list[str]] = {}
    with tempfile.TemporaryDirectory(prefix="meet-bench-gigaam-") as td:
        wavs = []
        for n, rec in enumerate(recordings, 1):
            for k, track in enumerate(_tracks(rec), 1):
                wav = audio.to_wav16k(track, Path(td) / f"r{n}t{k}.wav")
                samples, sr = gigaam_asr._read_wav(wav)
                regions = gigaam_asr.speech_regions(samples.astype("float32") / 32768.0, sr)
                wavs.append((f"{n}.{k}", wav, regions, _duration(wav)))
        for device in devices:
            for name in args.models:
                model = gigaam_asr.load(name, device)
                gigaam_asr.transcribe(wavs[0][1], model=model, regions=wavs[0][2][:1])  # прогрев
                for label, wav, regions, seconds in wavs:
                    started = time.perf_counter()
                    segments = gigaam_asr.transcribe(wav, model=model, regions=regions)
                    spent = time.perf_counter() - started
                    words = [w.text for s in segments for w in (s.words or [])]
                    acc = totals.setdefault((device, name), [0.0, 0.0])
                    acc[0] += spent
                    acc[1] += seconds
                    ref = refs.setdefault((label, device), words)  # слова первой модели
                    print(f"{device} {name} дорожка {label}: звук {seconds:.0f} с, "
                          f"{spent / max(seconds, 1e-9):.4f} с/с, слов {len(words)}, "
                          f"расхождение с {args.models[0]} {changed_share(ref, words):.3f}")
                del model
                memory.release(sys.modules.get("torch"))
    code = 0
    for device in devices:
        base = totals.get((device, args.models[0]))
        if not base:
            continue
        base_rate = base[0] / max(base[1], 1e-9)
        for name in args.models:
            spent, seconds = totals[(device, name)]
            rate = spent / max(seconds, 1e-9)
            ratio = rate / max(base_rate, 1e-9)
            print(f"итог {device} {name}: {rate:.4f} с/с, к {args.models[0]} ×{ratio:.2f}")
            if device == "cpu" and name.startswith("v4") and ratio > SLOWER_LIMIT:
                code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
