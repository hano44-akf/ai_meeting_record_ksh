import json
import sys
import wave
from types import SimpleNamespace

import pytest

from meeting_recorder import storage, stt
from meeting_recorder.keywords import matches, update_alerts
from meeting_recorder.speakers import assign, parse_rttm


def test_tracks_follow_same_clock_and_recovery(tmp_path):
    root = storage.create(tmp_path, True)
    storage.write_clip(root, "mic", 1, 8000, 1, b"\x12\x34" * 800)
    storage.write_clip(root, "output", 0.5, 16000, 2, b"\x21\x43\x22\x44" * 1600)
    with storage.connect(root) as db:
        db.execute("DELETE FROM clips WHERE track='output'")
    assets = storage.export(root, "wav")
    assert len(assets) == 2
    for path in assets:
        track = path.name.split("_")[0]
        with wave.open(str(path), "rb") as wav:
            start = round(wav.getframerate() * (1 if track == "mic" else 0.5))
            width = wav.getnchannels() * wav.getsampwidth()
            assert wav.readframes(start) == bytes(start * width)
            assert wav.readframes(1) in (b"\x12\x34", b"\x21\x43\x22\x44")
            assert wav.getnframes() == round(wav.getframerate() * 1.1)


def test_pending_and_failed_txt_keep_audio(tmp_path, monkeypatch):
    folder = storage.create(tmp_path, True)
    storage.write_clip(folder, "mic", 0, 8000, 1, bytes(1600))
    before = list((folder / "audio").glob("*.wav"))
    with pytest.raises(ValueError, match="미처리"):
        storage.export(folder, "txt")
    with storage.connect(folder) as db:
        db.execute("UPDATE clips SET done=1")

    def fail(src, dst):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(storage.os, "replace", fail)
    with pytest.raises(OSError, match="simulated"):
        storage.export(folder, "txt")
    assert before == list((folder / "audio").glob("*.wav"))
    assert not list(folder.glob("*.txt"))


def test_keyword_alias_dedup_and_correction(tmp_path):
    folder = storage.create(tmp_path, True)
    aliases = [["역기전력", "Back EMF", "BEMF"]]
    assert matches("역기 전력을 설명합니다.", aliases[0], 100)
    assert matches("Back EMF부터 봅니다.", aliases[0], 100)
    assert not matches("superBEMF2026", aliases[0], 100)
    with storage.connect(folder) as db:
        for uid, at in (("a", 0), ("b", 8), ("c", 11)):
            clip = {"id": uid, "track": "output"}
            storage.save_caption(db, uid, clip, at, at + 1, "미정", "BEMF", [], -0.5, 0)
            update_alerts(db, uid, at, "BEMF", aliases, 10, 100, True)
        update_alerts(db, "a", 0, "다른 단어", aliases, 10, 100, False)
        update_alerts(db, "a", 0, "역기전력", aliases, 10, 100, False)
        update_alerts(db, "a", 0, "오인식", aliases, 10, 100, False)
        got = db.execute(
            "SELECT caption,fired,corrected FROM alerts ORDER BY caption"
        ).fetchall()
    assert [tuple(r) for r in got] == [("a", 1, 1), ("b", 0, 0), ("c", 1, 0)]


@pytest.mark.parametrize("names", [["김", "김"], ["김", "이"]])
def test_speaker_split_or_merge_does_not_assign_real_names(tmp_path, names):
    folder = storage.create(tmp_path, False)
    clip = {"id": "clip", "track": "output"}
    other = "B" if names[0] == names[1] else "A"
    rttm = f"SPEAKER session 1 0 3 <NA> <NA> A <NA>\nSPEAKER session 1 3 3 <NA> <NA> {other} <NA>"
    with storage.connect(folder) as db:
        for uid, at, label in (
            ("first", 0, names[0]),
            ("second", 3, names[1]),
            ("unconfirmed", 4, "화자 미확정"),
        ):
            storage.save_caption(db, uid, clip, at, at + 1, label, "내용", [], -0.2, 1)
        db.execute(
            "UPDATE captions SET edited=1,speaker_confirmed=1 WHERE id!='unconfirmed'"
        )
        assign(db, "output", parse_rttm(rttm))
        result = dict(db.execute("SELECT id,speaker FROM captions"))
    assert result == {
        "first": names[0],
        "second": names[1],
        "unconfirmed": "이름 확인 필요",
    }


def test_local_worker_retries_and_retains_user_edit(tmp_path, monkeypatch):
    root = storage.create(tmp_path, True)
    model = tmp_path / "model"
    model.mkdir()
    for item in stt.REQUIRED:
        (model / item).touch()
    storage.write_clip(root, "mic", 0, 16000, 1, bytes(32000))
    storage.recover(root)
    settings = {
        "model": str(model),
        "device": "cpu",
        "language": "ko",
        "terms": ["BEMF"],
        "keywords": [["역기전력", "BEMF"]],
        "cooldown": 10,
        "threshold": 100,
    }

    class TestModel:
        def __init__(self, path, **kwargs):
            assert path == str(model)
            assert kwargs["local_files_only"]
            self.feature_extractor = SimpleNamespace(
                mel_filters=SimpleNamespace(shape=(80,))
            )

        def encode(self, _features):
            pass

        def transcribe(self, file, **kwargs):
            assert kwargs["word_timestamps"] and kwargs["task"] == "transcribe"
            assert kwargs["language"] == "ko"
            assert file.shape == (16000,)
            word = SimpleNamespace(start=0.1, end=0.9, word=" BEMF")
            return [
                SimpleNamespace(
                    text=" BEMF", start=0.1, end=0.9, words=[word], avg_logprob=-0.8
                )
            ], None

    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=TestModel)
    )
    assert [e["kind"] for e in stt.run(root, settings, "retry")] == [
        "ready",
        "progress",
    ]
    row = storage.list_captions(root)[0]
    assert row["speaker"] == "나"
    assert json.loads(row["words"])[0][2] == " BEMF"
    with storage.connect(root) as db:
        db.execute("UPDATE captions SET edited=1,text='사용자 수정'")
    list(stt.run(root, settings, "accurate"))
    assert storage.list_captions(root)[0]["text"] == "사용자 수정"
    (path,) = storage.export(root, "txt")
    assert "사용자 수정" in path.read_text(encoding="utf-8")
    assert not list(root.glob("*.wav"))


def test_read_pcm_resamples_a_real_stereo_recording(tmp_path):
    import numpy as np

    folder = storage.create(tmp_path, False)
    frames = 4800
    samples = np.tile(np.array([8192, 0], dtype="<i2"), (frames, 1))
    storage.write_clip(folder, "output", 0, 48000, 2, samples.tobytes())
    (clip,) = (folder / "audio").glob("*.wav")
    signal = stt.read_pcm(clip)
    assert signal.shape == (1600,)
    assert signal.dtype == np.float32
    assert np.allclose(signal[100:-100], 0.125, atol=1e-4)


def test_context_skips_pauses_and_emits_only_current_words(tmp_path):
    from types import SimpleNamespace

    import numpy as np

    folder = storage.create(tmp_path, True)
    audio = bytes(3 * stt.SAMPLE_RATE * 2)
    for at in (0, 3, 8):
        storage.write_clip(folder, "mic", at, stt.SAMPLE_RATE, 1, audio)
    with storage.connect(folder) as db:
        first, second, after_pause = db.execute(
            "SELECT * FROM clips ORDER BY start"
        ).fetchall()
    signal, prefix = stt.audio_context(folder, second, first)
    assert prefix == 2
    assert signal.shape == (5 * stt.SAMPLE_RATE,)
    signal, gap_prefix = stt.audio_context(folder, after_pause, second)
    assert gap_prefix == 0
    assert signal.shape == (3 * stt.SAMPLE_RATE,)
    just_before = SimpleNamespace(word=" before", start=1.6, end=1.9)
    crossing = SimpleNamespace(word=" cross", start=1.95, end=2.3)
    after = SimpleNamespace(word=" after", start=2.4, end=2.8)
    segment = SimpleNamespace(
        text="before cross after",
        words=[just_before, crossing, after],
        avg_logprob=-0.2,
    )
    text, words, start, end, confidence = stt.current_caption(
        [segment], prefix, 3.0, 3.0
    )
    assert text == "cross after"
    assert [word[2] for word in words] == [" cross", " after"]
    assert np.allclose([start, end, confidence], [3.0, 3.8, -0.2])


def test_model_selection_prefers_cuda_turbo_and_keeps_turbo_for_cpu_review(tmp_path):
    for name in ("large-v3-turbo", "small"):
        model = tmp_path / name
        model.mkdir()
        for required in stt.REQUIRED:
            (model / required).touch()
    auto = {"model": ""}
    assert stt.model_path(auto, tmp_path, "cuda", "live").name == "large-v3-turbo"
    assert stt.model_path(auto, tmp_path, "cpu", "live").name == "small"
    assert stt.model_path(auto, tmp_path, "cpu", "accurate").name == "large-v3-turbo"
    small = tmp_path / "small"
    assert stt.model_path({"model": str(small)}, tmp_path, "cuda", "accurate") == small


def test_final_transcript_groups_words_across_clips_and_splits_speakers(tmp_path):
    from meeting_recorder.transcript import caption_blocks

    folder = storage.create(tmp_path, False)
    clips = {"id": "one", "track": "output"}
    with storage.connect(folder) as db:
        for uid, words in [
            ("one", [[0.0, 0.3, "오늘"], [0.4, 0.7, " 안건은"]]),
            ("two", [[0.85, 1.15, " 안전입니다."], [1.2, 1.4, " 동의합니다."]]),
        ]:
            storage.save_caption(
                db,
                uid,
                clips,
                words[0][0],
                words[-1][1],
                "미정",
                "".join(w[2] for w in words).strip(),
                words,
                0,
                1,
            )
        assign(db, "output", [(0, 1.16, "1"), (1.16, 1.42, "2")])
        assert list(caption_blocks(db)) == [
            (0.0, "최종 화자 1", "오늘 안건은 안전입니다."),
            (1.2, "최종 화자 2", "동의합니다."),
        ]
        db.execute("UPDATE captions SET text='사용자 수정.',edited=1 WHERE id='two'")
        assert list(caption_blocks(db))[-1][2] == "사용자 수정."


def test_final_transcript_splits_at_plausible_pause_without_diarization(tmp_path):
    from meeting_recorder.transcript import caption_blocks

    folder = storage.create(tmp_path, True)
    with storage.connect(folder) as db:
        storage.save_caption(
            db,
            "one",
            {"id": "one", "track": "mic"},
            0,
            2,
            "나",
            "첫 발언 다음 발언",
            [[0, 0.2, "첫 발언"], [1.5, 2, " 다음 발언"]],
            0,
            1,
        )
        assert list(caption_blocks(db)) == [
            (0, "나", "첫 발언"),
            (1.5, "나", "다음 발언"),
        ]


def test_stream_timestamps_survive_long_pauses_and_returning_speaker():
    import numpy as np

    from meeting_recorder.live_speakers import TrackStream, current_label, index_turns

    class StreamAPI:
        @staticmethod
        def push(handle, pcm):
            pass

        @staticmethod
        def segments(handle):
            return [(0.2, 0.8, 1), (2, 2.7, 2), (3.7, 4.7, 1)]

    stream = TrackStream(StreamAPI(), None)
    for start in (0, 60, 120):
        stream.append(start, np.ones(16000, dtype=np.float32))
    result = list(stream.mapped_segments())
    np.testing.assert_allclose(
        result, [(0.2, 0.8, 1), (60.2, 60.9, 2), (120.1, 121, 1)]
    )
    index = index_turns({"output": result})
    assert (
        current_label(index, "output", 60.1, 61, "화자 미확정", False) == "임시 화자 2"
    )
    assert (
        current_label(index, "output", 120, 121, "화자 미확정", False) == "임시 화자 1"
    )
    assert (
        current_label(index, "output", 120, 121, "사용자 이름", True) == "사용자 이름"
    )


def test_diarization_paths_move_with_portable_folder(tmp_path):
    from meeting_recorder.speakers import diarization_paths

    app = tmp_path / "다른 컴퓨터" / "app"
    exe = app / "runtime" / "nemo" / "bin" / "nemo-speech.exe"
    model = app / "models" / "nemotron" / "Nemotron-3-Diarization.q8_0.gguf"
    for path in (exe, model):
        path.parent.mkdir(parents=True)
        path.touch()
    stale = str(tmp_path / "previous-PC" / "old.gguf")
    found = diarization_paths(app, {"diar_exe": "", "diar_model": stale})
    assert found == {"diar_exe": str(exe), "diar_model": str(model)}
    custom = tmp_path / "custom.gguf"
    custom.touch()
    assert diarization_paths(app, {"diar_model": str(custom)})["diar_model"] == str(
        custom
    )
