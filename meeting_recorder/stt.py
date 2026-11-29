"""Offline speech recognition worker. Each committed clip is retryable."""

import os
import time
import wave
from pathlib import Path

from .keywords import update_alerts
from .storage import connect, save_caption

REQUIRED = ("model.bin", "tokenizer.json", "config.json")


def ready(model):
    return bool(model) and all(
        (Path(model) / filename).is_file() for filename in REQUIRED
    )


def read_pcm(path):
    """Decode our PCM WAVs without the faster-whisper/PyAV file-opening adapter."""
    import av
    import numpy as np

    with wave.open(str(path), "rb") as wav:
        if wav.getsampwidth() != 2:
            raise ValueError("Expected 16-bit PCM recorded by this app.")
        channels, rate = wav.getnchannels(), wav.getframerate()
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    mono = pcm.reshape(-1, channels).mean(axis=1, dtype=np.float32) / 32768
    if rate == 16000 or not mono.size:
        return mono
    frame = av.AudioFrame.from_ndarray(
        mono.reshape(1, -1), format="fltp", layout="mono"
    )
    frame.sample_rate = rate
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
    frames = resampler.resample(frame) + resampler.resample(None)
    if not frames:
        return np.empty(0, dtype=np.float32)
    return np.concatenate([item.to_ndarray().ravel() for item in frames])


def run(folder, settings, mode):
    os.environ.update(
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        DO_NOT_TRACK="1",
    )
    from faster_whisper import WhisperModel

    path = Path(settings["model"]).resolve()
    if not ready(path):
        raise ValueError("Whisper 모델 폴더에 필요한 파일이 없습니다.")
    device = settings["device"]
    precision = "int8_float16" if device == "cuda" else "int8"
    model = WhisperModel(
        str(path),
        device=device,
        compute_type=precision,
        local_files_only=True,
        cpu_threads=min(4, os.cpu_count() or 1),
    )
    # Preflight any lazily loaded CUDA dependencies before announcing readiness.
    import numpy as np

    model.encode(
        np.zeros((model.feature_extractor.mel_filters.shape[0], 3000), dtype=np.float32)
    )
    yield {
        "kind": "ready",
        "backend": f"faster-whisper · {path.name} · {device}/{precision}",
    }
    while True:
        with connect(folder) as db:
            personal, state, _ = db.execute("SELECT * FROM metadata").fetchone()
            where = {
                "live": "c.done=0",
                "retry": "c.done=0",
                "standard": "c.done<2 AND (c.done=0 OR EXISTS (SELECT 1 FROM captions u WHERE u.clip=c.id AND u.confidence < -0.75))",
                "accurate": "c.done<2",
            }[mode]
            if mode in ("standard", "accurate"):
                db.execute("UPDATE clips SET done=1 WHERE done=2")
            batch = db.execute(
                f"SELECT c.* FROM clips c WHERE {where} ORDER BY c.start,c.id"
            ).fetchall()
        for clip in batch:
            audio = folder / "audio" / (clip["id"] + ".wav")
            live = mode == "live" and state == "recording"
            review = mode in ("standard", "accurate")
            segments, _ = model.transcribe(
                read_pcm(audio),
                language=settings["language"] or None,
                task="transcribe",
                beam_size=4 if review else 1,
                condition_on_previous_text=False,
                word_timestamps=True,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 380},
                hotwords=", ".join(settings["terms"])[:600] or None,
            )
            length = clip["frames"] / clip["rate"]
            words = []
            texts, likelihood = [], []
            start, end = length, 0
            for segment in segments:
                if segment.text.strip():
                    texts.append(segment.text.strip())
                    likelihood.append(segment.avg_logprob)
                    start = min(start, segment.start)
                    end = max(end, segment.end)
                    for word in segment.words or []:
                        words.append(
                            [
                                clip["start"] + word.start,
                                clip["start"] + word.end,
                                word.word,
                            ]
                        )
            uid = clip["id"]
            text = " ".join(texts)
            with connect(folder) as db:
                if text:
                    speaker = (
                        "나" if clip["track"] == "mic" and personal else "화자 미확정"
                    )
                    save_caption(
                        db,
                        uid,
                        clip,
                        clip["start"] + max(0, start),
                        clip["start"] + min(length, end),
                        speaker,
                        text,
                        words,
                        min(likelihood),
                        int(review or not live),
                    )
                    row = db.execute(
                        "SELECT start,text FROM captions WHERE id=?", (uid,)
                    ).fetchone()
                    update_alerts(
                        db,
                        uid,
                        row["start"],
                        row["text"],
                        settings["keywords"],
                        settings["cooldown"],
                        settings["threshold"],
                        live,
                    )
                # If a review loses the whole utterance, preserve its earlier wording for review.
                if review:
                    db.execute(
                        "UPDATE captions SET reviewed=1 WHERE id=? AND edited=0", (uid,)
                    )
                db.execute(
                    "UPDATE clips SET done=? WHERE id=?", (2 if review else 1, uid)
                )
            yield {"kind": "progress", "start": clip["start"]}
        if mode != "live" or (state != "recording" and not batch):
            if mode == "live":
                with connect(folder) as db:
                    db.execute("UPDATE captions SET reviewed=1 WHERE edited=0")
            return
        time.sleep(0.15)
