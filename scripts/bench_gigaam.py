"""Замер GigaAM v3 против v4 на своих записях: скорость и расхождение текста.

Запуск — интерпретатором движка Meet с установленным пакетом GigaAM, из корня
репозитория (PYTHONPATH=src — проверяется код из исходников):

    PYTHONPATH=src <движок>/Scripts/python scripts/bench_gigaam.py
    PYTHONPATH=src <движок>/Scripts/python scripts/bench_gigaam.py папка_записи --devices cpu

Без аргументов берутся последние `--last` записей из папки записей Meet. Каждая
дорожка (`sys.opus`, `mic.opus`) переводится в wav 16 кГц во временную папку,
участки речи находит Silero один раз на дорожку — все модели получают одни и те
же куски. Модели при необходимости скачиваются в папку моделей Meet.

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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="папки записей или звуковые файлы")
    parser.add_argument("--last", type=int, default=3, help="сколько последних записей взять")
    parser.add_argument("--models", nargs="+", default=["v3_e2e_rnnt", "v4_rnnt"],
                        help="модели GigaAM; первая — эталон для сравнения")
    parser.add_argument("--devices", nargs="+", default=["cpu", "cuda"])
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
