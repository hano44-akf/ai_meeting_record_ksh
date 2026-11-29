"""Offline speech recognition worker. Each committed clip is retryable."""

import os
import sys
import time
import wave
from pathlib import Path

from .keywords import update_alerts
from .storage import connect, save_caption

SAMPLE_RATE = 16000
CONTEXT_SECONDS = 2
MAX_JOIN_GAP = 0.15

REQUIRED = ("model.bin", "tokenizer.json", "config.json")


def ready(model):
    return bool(model) and all(
        (Path(model) / filename).is_file() for filename in REQUIRED
    )


TURBO = "large-v3-turbo"
_DLL_HANDLES = []


def model_path(settings, root, device, mode):
    if settings["model"]:
        return Path(settings["model"])
    preferred = (
        (TURBO, "small", "tiny")
        if device in ("auto", "cuda") or mode in ("standard", "accurate")
        else ("small", TURBO, "tiny")
    )
    return next((root / name for name in preferred if ready(root / name)), None)


def enable_local_cuda(root):
    # These directories are populated by the separate NVIDIA runtime setup.
    if sys.platform != "win32":
        return
    folders = [root / name / "bin" for name in ("cublas", "cudnn")]
    existing = [str(path.resolve()) for path in folders if path.is_dir()]
    if existing:
        _DLL_HANDLES.extend(os.add_dll_directory(path) for path in existing)
        os.environ["PATH"] = os.pathsep.join([*existing, os.environ.get("PATH", "")])


def open_model(whisper, path, device):
    import numpy as np

    precision = "int8_float16" if device == "cuda" else "int8"
    model = whisper(
        str(path.resolve()),
        device=device,
        compute_type=precision,
        local_files_only=True,
        cpu_threads=min(4, os.cpu_count() or 1),
    )
    model.encode(
        np.zeros((model.feature_extractor.mel_filters.shape[0], 3000), dtype=np.float32)
    )
    return model, precision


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
    if rate == SAMPLE_RATE or not mono.size:
        return mono
    frame = av.AudioFrame.from_ndarray(
        mono.reshape(1, -1), format="fltp", layout="mono"
    )
    frame.sample_rate = rate
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
    frames = resampler.resample(frame) + resampler.resample(None)
    if not frames:
        return np.empty(0, dtype=np.float32)
    return np.concatenate([item.to_ndarray().ravel() for item in frames])


def audio_context(folder, clip, previous):
    import numpy as np

    current = read_pcm(folder / "audio" / (clip["id"] + ".wav"))
    if previous is None:
        return current, 0.0
    previous_end = previous["start"] + previous["frames"] / previous["rate"]
    if abs(clip["start"] - previous_end) > MAX_JOIN_GAP:
        return current, 0.0
    tail = read_pcm(folder / "audio" / (previous["id"] + ".wav"))[
        -CONTEXT_SECONDS * SAMPLE_RATE :
    ]
    return np.concatenate((tail, current)), len(tail) / SAMPLE_RATE


def current_caption(segments, prefix, length, clip_start):
    texts, words, scores = [], [], []
    start, end = length, 0.0
    for segment in segments:
        if prefix:
            current_words = [
                w
                for w in segment.words or []
                if prefix <= (w.start + w.end) / 2 < prefix + length
            ]
            if current_words:
                text = "".join(w.word for w in current_words).strip()
                lo, hi = current_words[0].start, current_words[-1].end
            elif not segment.words and prefix <= segment.start < prefix + length:
                text, lo, hi = segment.text.strip(), segment.start, segment.end
            else:
                continue
        else:
            current_words = segment.words or []
            text, lo, hi = segment.text.strip(), segment.start, segment.end
        if not text:
            continue
        texts.append(text)
        scores.append(segment.avg_logprob)
        start = min(start, max(0.0, lo - prefix))
        end = max(end, min(length, hi - prefix))
        for word in current_words:
            word_start = min(length, max(0.0, word.start - prefix))
            word_end = min(length, max(word_start, word.end - prefix))
            words.append([clip_start + word_start, clip_start + word_end, word.word])
    return (
        " ".join(texts),
        words,
        clip_start + start,
        clip_start + end,
        min(scores, default=0.0),
    )


def run(folder, settings, mode):
    os.environ.update(
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        DO_NOT_TRACK="1",
    )
    frozen = getattr(sys, "frozen", False)
    app = (
        Path(sys.executable).parent
        if frozen
        else Path(__file__).resolve().parent.parent
    )
    root = app / "models"
    enable_local_cuda(app / ("runtime" if frozen else ".local-runtime") / "nvidia")

    from faster_whisper import WhisperModel

    requested = settings["device"]
    device = requested
    fallback = False
    if requested == "auto":
        import ctranslate2

        try:
            device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
        except (OSError, RuntimeError):
            device = "cpu"
    path = model_path(settings, root, device, mode)
    if not ready(path):
        raise ValueError("Whisper 모델 폴더에 필요한 파일이 없습니다.")
    try:
        model, precision = open_model(WhisperModel, path, device)
    except (OSError, RuntimeError, ValueError):
        if requested != "auto" or device != "cuda":
            raise
        device, fallback = "cpu", True
        path = model_path(settings, root, device, mode)
        model, precision = open_model(WhisperModel, path, device)
    yield {
        "kind": "ready",
        "model": path.name,
        "backend": f"faster-whisper · {path.name} · {device}/{precision}"
        + (" · GPU 시작 실패로 CPU 사용" if fallback else ""),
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
            with connect(folder) as db:
                previous = db.execute(
                    "SELECT * FROM clips WHERE track=? AND start<? ORDER BY start DESC LIMIT 1",
                    (clip["track"], clip["start"]),
                ).fetchone()
            audio, prefix = audio_context(folder, clip, previous)
            length = clip["frames"] / clip["rate"]
            live = mode == "live" and state == "recording"
            review = mode in ("standard", "accurate")
            segments, _ = model.transcribe(
                audio,
                language=settings["language"] or None,
                task="transcribe",
                beam_size=4 if review else 2,
                condition_on_previous_text=False,
                word_timestamps=True,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 380},
                hotwords=", ".join(settings["terms"])[:600] or None,
            )
            uid = clip["id"]
            text, words, start, end, confidence = current_caption(
                segments, prefix, length, clip["start"]
            )
            with connect(folder) as db:
                if text:
                    speaker = (
                        "나" if clip["track"] == "mic" and personal else "화자 미확정"
                    )
                    save_caption(
                        db,
                        uid,
                        clip,
                        start,
                        end,
                        speaker,
                        text,
                        words,
                        confidence,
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
