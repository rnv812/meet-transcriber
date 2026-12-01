"""Модели GigaAM в каталоге «Движок и модели»: размер, скачано, выбор,
скачивание и удаление — в папке моделей приложения, без сети в тестах."""

import json
import sys
import types
import urllib.request

import pytest

from meet import gigaam_asr, models


BLOBS = {"ckpt": b"x" * 100, "tok": b"t"}
REAL_FILES = gigaam_asr.FILES


def _blob(fname: str) -> bytes:
    return BLOBS["ckpt"] if fname.endswith(".ckpt") else BLOBS["tok"]


@pytest.fixture(autouse=True)
def _small_models_no_network(monkeypatch):
    """Модели по 101 байту и никакой сети: загрузка — только из BLOBS."""
    import hashlib

    def small(fname, algo):
        blob = _blob(fname)
        return (fname, len(blob), algo, hashlib.new(algo, blob).hexdigest())

    # Состав файлов — настоящий (у v4 RNNT два токенизатора, у v4 CTC ни
    # одного), содержимое — маленькое.
    files = {name: tuple(small(fname, algo) for fname, _size, algo, _digest in entries)
             for name, entries in REAL_FILES.items()}
    monkeypatch.setattr(gigaam_asr, "FILES", files)

    class Response:
        def __init__(self, data):
            self.data = data

        def read(self, n=-1):
            data, self.data = self.data, b""
            return data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    real = urllib.request.urlopen

    def urlopen(url, *a, **kw):
        if not isinstance(url, str):  # запросы к своему control API — как есть
            return real(url, *a, **kw)
        if "offline" in str(gigaam_asr.URL):
            raise OSError("нет связи")
        return Response(BLOBS["ckpt"] if url.endswith(".ckpt") else BLOBS["tok"])

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("MEET_DATA_DIR", str(tmp_path))
    return tmp_path


def _fake_files(name: str) -> None:
    root = gigaam_asr.cache_dir()
    root.mkdir(parents=True, exist_ok=True)
    for fname, *_ in gigaam_asr.FILES[name]:
        (root / fname).write_bytes(_blob(fname))


def _fake_gigaam(monkeypatch, load_model):
    decoding = types.SimpleNamespace(SentencePieceProcessor=type("P", (), {}))
    monkeypatch.setitem(sys.modules, "gigaam", types.SimpleNamespace(load_model=load_model,
                                                                     decoding=decoding))
    monkeypatch.setitem(sys.modules, "gigaam.decoding", decoding)


def _item(state, model_id):
    return next(m for m in state["items"] if m["id"] == model_id)


def test_catalogue_lists_gigaam_v3_and_v4_with_sizes():
    gigaam = [m for m in models.CATALOGUE if m.get("backend") == "gigaam" and m["language"] == "ru"]
    assert [m["id"] for m in gigaam] == ["gigaam/v3_e2e_rnnt", "gigaam/v3_e2e_ctc",
                                         "gigaam/v4_rnnt", "gigaam/v4_ctc"]
    assert all(m["kind"] == models.ASR and m["size_gb"] > 0 for m in gigaam)
    assert "быстрее, чуть менее точно" in gigaam[1]["note"]
    assert {models.gigaam_name(m["id"]) for m in gigaam} == set(gigaam_asr.MODELS)
    sizes = {m["id"]: m["size_gb"] for m in gigaam}
    assert sizes["gigaam/v4_rnnt"] == 0.49 and sizes["gigaam/v4_ctc"] == 0.47


def test_v4_download_total_counts_every_file():
    """Шкала загрузки — по всем файлам модели (таблица здесь маленькая)."""
    assert models.download_total("gigaam/v4_rnnt") == 100 + 1 + 1
    assert models.download_total("gigaam/v4_ctc") == 100


def test_v4_rnnt_is_downloaded_only_with_all_three_files(data):
    root = gigaam_asr.cache_dir()
    root.mkdir(parents=True)
    (root / "v4_rnnt.ckpt").write_bytes(BLOBS["ckpt"])
    (root / "v4_rnnt_e2e_tokenizer.model").write_bytes(BLOBS["tok"])
    rnnt = _item(models.state(selected_gigaam="v4_rnnt"), "gigaam/v4_rnnt")
    assert not rnnt["downloaded"] and rnnt["removable"] and rnnt["selected"]
    (root / "v4_rnnt_raw_tokenizer.model").write_bytes(BLOBS["tok"])
    assert _item(models.state(), "gigaam/v4_rnnt")["downloaded"]
    assert models.remove("gigaam/v4_rnnt")["removed"] == 3


def test_v4_ctc_is_downloaded_with_one_checkpoint(data):
    _fake_files("v4_ctc")
    assert [p.name for p in gigaam_asr.model_files("v4_ctc")] == ["v4_ctc.ckpt"]
    assert _item(models.state(), "gigaam/v4_ctc")["downloaded"]


def test_state_marks_downloaded_selected_and_removable(data):
    _fake_files("v3_e2e_ctc")
    state = models.state(selected="bzikst/faster-whisper-large-v3-russian",
                         selected_gigaam="v3_e2e_ctc")
    ctc, rnnt = _item(state, "gigaam/v3_e2e_ctc"), _item(state, "gigaam/v3_e2e_rnnt")
    assert ctc["downloaded"] and ctc["size_on_disk"] == 101 and ctc["removable"]
    assert ctc["selected"] and not rnnt["selected"]
    assert not rnnt["downloaded"] and not rnnt["removable"]
    whisper = _item(state, "bzikst/faster-whisper-large-v3-russian")
    assert whisper["selected"] and not whisper["removable"]  # общий кэш HF не трогаем
    assert state["gigaam_cache"] == str(data / "models" / "gigaam")
    assert "can_download_gigaam" in state
    assert state["gigaam_install_error"] is None


def test_stale_install_error_is_hidden_once_gigaam_is_installed(data, monkeypatch):
    from meet import engine

    monkeypatch.setattr(engine, "gigaam_install_error", lambda: "GigaAM не установилась: сбой — используется Whisper")
    monkeypatch.setattr(gigaam_asr, "installed", lambda: False)
    assert models.state()["gigaam_install_error"].startswith("GigaAM не установилась")
    monkeypatch.setattr(gigaam_asr, "installed", lambda: True)
    assert models.state()["gigaam_install_error"] is None


def test_broken_download_is_removable_but_not_downloaded(data):
    root = gigaam_asr.cache_dir()
    root.mkdir(parents=True)
    (root / "v3_e2e_rnnt.ckpt.part").write_bytes(b"x" * 40)  # оборванная загрузка
    rnnt = _item(models.state(selected_gigaam="v3_e2e_rnnt"), "gigaam/v3_e2e_rnnt")
    assert not rnnt["downloaded"] and rnnt["removable"] and rnnt["size_on_disk"] == 40
    assert models.remove("gigaam/v3_e2e_rnnt")["ok"]
    assert not gigaam_asr.present("v3_e2e_rnnt")


def test_remove_deletes_only_gigaam_files(data):
    _fake_files("v3_e2e_rnnt")
    assert models.remove("gigaam/v3_e2e_rnnt") == {"ok": True, "id": "gigaam/v3_e2e_rnnt", "removed": 2}
    assert not models.downloaded("gigaam/v3_e2e_rnnt")
    assert models.remove("Systran/faster-whisper-medium")["ok"] is False
    assert models.remove("gigaam/../../evil")["ok"] is False


def test_download_uses_public_load_model_into_app_folder(data, monkeypatch):
    seen = {}

    def load_model(name, device=None, download_root=None, **kw):
        seen.update(name=name, device=device, root=download_root)
        return object()

    _fake_gigaam(monkeypatch, load_model)
    monkeypatch.setattr(gigaam_asr, "installed", lambda: True)
    lines = []
    assert models.download("gigaam/v3_e2e_rnnt", on_line=lines.append) == 0
    assert models.downloaded("gigaam/v3_e2e_rnnt")
    assert seen == {"name": "v3_e2e_rnnt", "device": "cpu", "root": str(data / "models" / "gigaam")}
    assert lines[-1].startswith("скачано:")


def test_download_without_engine_says_so(data, monkeypatch):
    monkeypatch.setattr(gigaam_asr, "installed", lambda: False)
    lines = []
    assert models.download("gigaam/v3_e2e_ctc", on_line=lines.append) == 3
    assert "движок" in lines[0]


def test_download_error_is_explained(data, monkeypatch):
    def load_model(*a, **kw):
        raise OSError("connection reset")

    _fake_gigaam(monkeypatch, load_model)
    monkeypatch.setattr(gigaam_asr, "installed", lambda: True)
    lines = []
    assert models.download("gigaam/v3_e2e_rnnt", on_line=lines.append) == 1
    assert "не загрузилась" in lines[-1]
    monkeypatch.setattr(gigaam_asr, "URL", "https://offline.invalid/GigaAM")
    gigaam_asr.remove("v3_e2e_rnnt")
    lines.clear()
    assert models.download("gigaam/v3_e2e_rnnt", on_line=lines.append) == 1
    assert "не удалось скачать" in lines[-1]


def test_remove_route_over_http(monkeypatch, tmp_path):
    from meet import control, tray, tray_control

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("MEET_DATA_DIR", raising=False)
    (tmp_path / "meet").mkdir()
    _fake_files("v3_e2e_ctc")

    class Queue:
        def submit(self, *a, **kw):
            raise AssertionError("удаление — не задача")

    state = tray_control.TrayControl(tray.TrayApp(), queue=Queue())
    srv = control.ControlServer(state)
    srv.start(publish=False)
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.port}/models/remove",
            data=json.dumps({"id": "gigaam/v3_e2e_ctc"}).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {srv.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read().decode("utf-8"))["ok"] is True
        listing = state.models()
        assert not _item(listing, "gigaam/v3_e2e_ctc")["downloaded"]
        assert _item(listing, "gigaam/v4_rnnt")["selected"]  # дефолт новой установки
    finally:
        srv.stop()


# --- Multilingual-v2 -----------------------------------------------------------


MULTI_ID = "gigaam/" + gigaam_asr.MULTILINGUAL_MODEL


def test_multilingual_is_in_the_catalogue_for_foreign_records_only():
    entry = next(m for m in models.CATALOGUE if m["id"] == MULTI_ID)
    assert entry["backend"] == "gigaam" and entry["kind"] == models.ASR
    assert entry["language"] == "multi" and entry["size_gb"] == 1.47
    # Не модель для русских встреч: выбрать её как модель GigaAM нельзя.
    assert gigaam_asr.MULTILINGUAL_MODEL not in gigaam_asr.MODELS


def test_multilingual_files_are_listed_explicitly():
    files = REAL_FILES[gigaam_asr.MULTILINGUAL_MODEL]
    assert [(f, size, algo) for f, size, algo, _ in files] == [
        ("multilingual_v2_rnnt.ckpt", 1574887968, "md5"),
        ("multilingual_v2_rnnt_e2e_tokenizer.model", 54214, "sha256"),
        ("multilingual_v2_rnnt_raw_tokenizer.model", 26877, "sha256"),
    ]
    assert files[0][3] == "4c24acddcf2f81d512563067b40ca36d"
    assert models.download_total(MULTI_ID) == 100 + 1 + 1


def test_multilingual_is_not_offered_on_mac(monkeypatch):
    from meet import plat

    monkeypatch.setattr(plat, "is_macos", lambda: True)
    assert MULTI_ID not in {m["id"] for m in models.catalogue()}
    monkeypatch.setattr(plat, "is_macos", lambda: False)
    assert MULTI_ID in {m["id"] for m in models.catalogue()}


def _wav(path, seconds, sr=16000):
    import wave

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x10\x00" * int(seconds * sr))
    return path


def test_language_reaches_the_model_chunk_by_chunk(tmp_path):
    calls = []

    class Multi:
        def transcribe(self, path, word_timestamps=False, *, language=None):
            calls.append(language)
            head = types.SimpleNamespace(text="Hello.", words=[types.SimpleNamespace(text="Hello.", start=0.1, end=0.4)])
            return {"e2e": head, "raw": head}

    segs = gigaam_asr.transcribe(_wav(tmp_path / "a.wav", 12.0), regions=[(0.0, 10.0)], model=Multi(),
                                 language="en")
    assert calls == ["en"] and segs[0].text == "Hello."


def test_language_reaches_the_model_in_batches(tmp_path, monkeypatch):
    import contextlib

    import numpy as np

    monkeypatch.setattr(gigaam_asr, "_tensors",
                        lambda model, wav, lengths: (wav, np.array(lengths), contextlib.nullcontext()))
    seen = []

    class MultiBatch:
        _device = "cpu"
        _dtype = None
        heads = {"e2e": "голова e2e", "raw": "голова raw"}
        decodings = {"e2e": "декодер e2e", "raw": "декодер raw"}

        def forward(self, wav, lengths, language=None):
            seen.append(language)
            return wav, lengths

        def _decode(self, *a, **kw):
            raise AssertionError("пачка — только голова e2e")

        def _decode_head(self, head, decoding, encoded, encoded_len, wav_lens, word_timestamps):
            return [("x", [types.SimpleNamespace(text="x", start=0.1, end=0.2)]) for _ in wav_lens]

    regions = [(i * 25.0, i * 25.0 + 5.0) for i in range(3)]
    gigaam_asr.transcribe(_wav(tmp_path / "a.wav", 80.0), regions=regions, model=MultiBatch(), language="kk")
    assert seen == ["kk"]
