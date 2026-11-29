"""Stateful streaming speaker diarization in an isolated process."""

import ctypes as C
import os
import shutil
import tempfile
import time
from bisect import bisect_right
from contextlib import ExitStack, chdir
from itertools import accumulate
from pathlib import Path

import numpy as np

from .storage import connect
from .stt import SAMPLE_RATE, read_pcm

LIVE_DLL = "nemo_speech_asr_c.dll"


class ModelConfig(C.Structure):
    _fields_ = [
        ("size", C.c_size_t),
        ("model_path", C.c_char_p),
        ("gpu", C.c_int32),
        ("preset", C.c_char_p),
        ("chunk_frames", C.c_int32),
        ("right_context_frames", C.c_int32),
        ("left_context_frames", C.c_int32),
        ("fifo_frames", C.c_int32),
        ("spkcache_frames", C.c_int32),
        ("update_period_frames", C.c_int32),
    ]


class Segment(C.Structure):
    _fields_ = [("start", C.c_double), ("end", C.c_double), ("speaker", C.c_int32)]


def dll_path(exe):
    return Path(exe).resolve().with_name(LIVE_DLL)


def ensure_live_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS live_speaker_turns(
        track TEXT, start REAL, end REAL, identity INTEGER)""")


class NativeDiarizer:
    def __init__(self, library_path, model):
        self.directory = os.add_dll_directory(str(library_path.parent))
        try:
            dll = C.CDLL(str(library_path))
            pointer = C.c_void_p
            size = C.c_size_t
            integer = C.c_int32
            self.error = self.bind(dll, "asr_last_error", C.c_char_p)
            self.destroy = self.bind(dll, "diar_destroy", None, pointer)
            self.open = self.bind(
                dll, "diar_stream_open", integer, pointer, C.POINTER(pointer)
            )
            self.close = self.bind(dll, "diar_stream_close", None, pointer)
            self.write = self.bind(
                dll,
                "diar_stream_push_f32",
                integer,
                pointer,
                C.POINTER(C.c_float),
                size,
                integer,
            )
            self.finish = self.bind(dll, "diar_stream_finish", integer, pointer)
            self.read = self.bind(
                dll,
                "diar_segments",
                integer,
                pointer,
                pointer,
                C.POINTER(Segment),
                size,
                C.POINTER(size),
            )
            limit = self.bind(dll, "diar_num_speakers", integer, pointer)
            create = self.bind(
                dll, "diar_create", integer, C.POINTER(ModelConfig), C.POINTER(pointer)
            )
            self.model = pointer()
            cfg = ModelConfig(
                size=C.sizeof(ModelConfig),
                model_path=model,
                gpu=-1,
                left_context_frames=-1,
            )
            self.check(create(C.byref(cfg), C.byref(self.model)))
            self.capacity = limit(self.model)
        except Exception:
            self.directory.close()
            raise

    @staticmethod
    def bind(dll, name, result, *args):
        fn = getattr(dll, "nemo_speech_" + name)
        fn.argtypes, fn.restype = args, result
        return fn

    def check(self, status):
        if status:
            detail = self.error()
            raise RuntimeError(
                detail.decode("utf-8", errors="replace")
                if detail
                else f"NeMo error {status}"
            )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.destroy(self.model)
        self.directory.close()

    def stream(self, stack):
        handle = C.c_void_p()
        self.check(self.open(self.model, C.byref(handle)))
        stack.callback(self.close, handle)
        return handle

    def push(self, handle, pcm):
        if pcm.size:
            pcm = np.ascontiguousarray(pcm, dtype=np.float32)
            self.check(
                self.write(
                    handle,
                    pcm.ctypes.data_as(C.POINTER(C.c_float)),
                    pcm.size,
                    SAMPLE_RATE,
                )
            )

    def segments(self, handle):
        total = C.c_size_t()
        self.check(self.read(handle, None, None, 0, C.byref(total)))
        if not total.value:
            return []
        segments = (Segment * total.value)()
        self.check(self.read(handle, None, segments, total.value, C.byref(total)))
        return [(seg.start, seg.end, seg.speaker) for seg in segments[: total.value]]


class TrackStream:
    def __init__(self, diarizer, handle):
        self.native, self.handle = diarizer, handle
        self.samples = 0
        self.last = -1.0
        self.meeting_end = None
        self.spans = []
        self.ends = []

    def append(self, when, pcm):
        gap = 0 if self.meeting_end is None else max(0, when - self.meeting_end)
        if gap > 0.04:
            # Keep the model's state across pauses without feeding minutes of silence.
            pad = np.zeros(round(min(gap, 0.8) * SAMPLE_RATE), dtype=np.float32)
            self.native.push(self.handle, pad)
            self.samples += pad.size
        start = self.samples / SAMPLE_RATE
        self.native.push(self.handle, pcm)
        self.samples += pcm.size
        end = self.samples / SAMPLE_RATE
        self.last = when
        self.meeting_end = when + pcm.size / SAMPLE_RATE
        if not pcm.size:
            return
        self.spans.append((start, end, when))
        self.ends.append(end)

    def mapped_segments(self):
        for start, end, identity in self.native.segments(self.handle):
            for i in range(bisect_right(self.ends, start), len(self.spans)):
                left, right, offset = self.spans[i]
                if left >= end:
                    break
                lo, hi = max(left, start), min(right, end)
                if hi > lo:
                    yield offset + lo - left, offset + hi - left, identity


def run(folder, settings):
    folder = folder.resolve()
    model = Path(settings["diar_model"]).resolve()
    library = dll_path(settings["diar_exe"])
    if not model.is_file() or not library.is_file():
        raise ValueError(
            "실시간 화자 구분에 필요한 로컬 모델 또는 NeMo 라이브러리가 없습니다."
        )
    track_names = settings["live_tracks"]
    with tempfile.TemporaryDirectory(prefix="meeting-live-diar-") as scratch:
        staged = Path(scratch) / "speaker.gguf"
        try:
            os.link(model, staged)
        except OSError:
            shutil.copyfile(model, staged)
        with (
            chdir(scratch),
            NativeDiarizer(library, b"speaker.gguf") as native,
            ExitStack() as stack,
        ):
            streams = {
                track: TrackStream(native, native.stream(stack))
                for track in track_names
            }
            with connect(folder) as db:
                ensure_live_table(db)
                db.execute("DELETE FROM live_speaker_turns")
            yield {
                "kind": "ready",
                "backend": f"실시간 화자 구분 · Nemotron · 최대 {native.capacity}개 번호",
            }
            while True:
                with connect(folder) as db:
                    state = db.execute("SELECT state FROM metadata").fetchone()[0]
                    pending = {
                        track: db.execute(
                            "SELECT * FROM clips WHERE track=? AND start>? ORDER BY start",
                            (track, stream.last),
                        ).fetchall()
                        for track, stream in streams.items()
                    }
                for track, clips in pending.items():
                    stream = streams[track]
                    for clip in clips:
                        pcm = read_pcm(folder / "audio" / (clip["id"] + ".wav"))
                        stream.append(clip["start"], pcm)
                    if state != "recording":
                        native.check(native.finish(stream.handle))
                    if clips or state != "recording":
                        turns = [(track, *turn) for turn in stream.mapped_segments()]
                        with connect(folder) as db:
                            db.execute(
                                "DELETE FROM live_speaker_turns WHERE track=?", (track,)
                            )
                            db.executemany(
                                "INSERT INTO live_speaker_turns VALUES (?,?,?,?)", turns
                            )
                if state != "recording":
                    return
                time.sleep(0.18)


def index_turns(turns):
    return {
        track: (list(accumulate((end for _, end, _ in rows), max)), rows)
        for track, rows in turns.items()
    }


def current_label(index, track, start, end, prior, confirmed):
    if confirmed or prior != "화자 미확정":
        return prior
    hits = {}
    ends, turns = index.get(track, ((), ()))
    for i in range(bisect_right(ends, start), len(turns)):
        left, right, identity = turns[i]
        if left >= end:
            break
        overlap = min(end, right) - max(start, left)
        if overlap > 0:
            hits[identity] = hits.get(identity, 0) + overlap
    strong = [
        identity
        for identity, amount in hits.items()
        if amount >= max(0.09, (end - start) * 0.15)
    ]
    if len(strong) > 1:
        return "임시 복수 화자"
    if not strong:
        return prior
    channel = {"output": "PC 소리", "mic": "마이크"}[track]
    return f"임시 화자 {strong[0]}" + (f" · {channel}" if len(index) > 1 else "")
