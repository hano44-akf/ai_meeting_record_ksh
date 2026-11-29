"""Persist audio independently of transcription and export."""

import json
import os
import sqlite3
import uuid
import wave
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .transcript import caption_blocks


def stamp(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"


@contextmanager
def atomic_file(path, mode, **kwargs):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open(mode, **kwargs) as out:
            yield out
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def connect(folder):
    db = sqlite3.connect(Path(folder) / "meeting.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def create(root, personal):
    folder = Path(root) / (
        datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    )
    (folder / "audio").mkdir(parents=True)
    (folder / "captures").mkdir()
    with connect(folder) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE metadata (personal INTEGER, state TEXT, elapsed REAL);
            CREATE TABLE clips (id TEXT PRIMARY KEY, track TEXT, start REAL,
                rate INTEGER, channels INTEGER, frames INTEGER, done INTEGER DEFAULT 0);
            CREATE TABLE captions (id TEXT PRIMARY KEY, clip TEXT, track TEXT, start REAL,
                end REAL, speaker TEXT, text TEXT, edited INTEGER DEFAULT 0,
                final_id TEXT, speaker_confirmed INTEGER DEFAULT 0, words TEXT, confidence REAL, reviewed INTEGER DEFAULT 0);
            CREATE TABLE alerts (caption TEXT, keyword TEXT, fired INTEGER, corrected INTEGER DEFAULT 0,
                PRIMARY KEY(caption, keyword));
            CREATE TABLE captures (filename TEXT PRIMARY KEY, at REAL);
        """)
        db.execute("INSERT INTO metadata VALUES (?,'recording',0)", (personal,))
    return folder


def write_clip(folder, track, start, rate, channels, pcm):
    frames = len(pcm) // (2 * channels)
    clip = f"{track}_{start:.6f}_{uuid.uuid4().hex[:10]}"
    with atomic_file(folder / "audio" / (clip + ".wav"), "wb") as raw:
        with wave.open(raw, "wb") as wav:
            wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
    with connect(folder) as db:
        db.execute(
            "INSERT INTO clips VALUES (?,?,?,?,?,?,0)",
            (clip, track, start, rate, channels, frames),
        )


def recover(folder):
    with connect(folder) as db:
        fields = {row["name"] for row in db.execute("PRAGMA table_info(captions)")}
        if "speaker_confirmed" not in fields:
            db.execute(
                "ALTER TABLE captions ADD COLUMN speaker_confirmed INTEGER DEFAULT 0"
            )
        for path in (folder / "audio").glob("*.wav"):
            if db.execute("SELECT 1 FROM clips WHERE id=?", (path.stem,)).fetchone():
                continue
            track, start, _ = path.stem.split("_", 2)
            with wave.open(str(path), "rb") as wav:
                db.execute(
                    "INSERT INTO clips VALUES (?,?,?,?,?,?,0)",
                    (
                        path.stem,
                        track,
                        float(start),
                        wav.getframerate(),
                        wav.getnchannels(),
                        wav.getnframes(),
                    ),
                )
        db.execute(
            "UPDATE metadata SET state='stopped', elapsed=max(elapsed, "
            "coalesce((SELECT max(start+1.0*frames/rate) FROM clips),0)) WHERE state='recording'"
        )


def list_captions(folder):
    with connect(folder) as db:
        return db.execute("SELECT * FROM captions ORDER BY start,id").fetchall()


def save_caption(db, uid, clip, start, end, speaker, text, words, confidence, reviewed):
    db.execute(
        """
        INSERT INTO captions(id,clip,track,start,end,speaker,text,words,confidence,reviewed)
        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        text=excluded.text,end=excluded.end,words=excluded.words,confidence=excluded.confidence,
        reviewed=excluded.reviewed WHERE captions.edited=0
    """,
        (
            uid,
            clip["id"],
            clip["track"],
            start,
            end,
            speaker,
            text,
            json.dumps(words),
            confidence,
            reviewed,
        ),
    )


def tracks(folder):
    with connect(folder) as db:
        return [row[0] for row in db.execute("SELECT DISTINCT track FROM clips")]


def export_track(folder, track, path):
    with connect(folder) as db:
        clips = db.execute(
            "SELECT * FROM clips WHERE track=? ORDER BY start,id", (track,)
        ).fetchall()
        elapsed = db.execute("SELECT elapsed FROM metadata").fetchone()[0]
    rate, channels = clips[0]["rate"], clips[0]["channels"]
    same_format = all((c["rate"], c["channels"]) == (rate, channels) for c in clips)
    if (
        not same_format
        or max(elapsed, max(c["start"] + c["frames"] / rate for c in clips))
        * rate
        * channels
        * 2
        >= 4_000_000_000
    ):
        return [folder / "audio" / (c["id"] + ".wav") for c in clips]
    frame = 0
    with atomic_file(path, "wb") as raw, wave.open(raw, "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))

        def insert_silence(target):
            nonlocal frame
            while frame < target:
                take = min(rate, target - frame)
                wav.writeframesraw(bytes(take * channels * 2))
                frame += take

        for clip in clips:
            target = round(clip["start"] * rate)
            insert_silence(target)
            with wave.open(str(folder / "audio" / (clip["id"] + ".wav")), "rb") as src:
                src.setpos(min(src.getnframes(), frame - target))
                while pcm := src.readframes(rate):
                    wav.writeframesraw(pcm)
                    frame += len(pcm) // (channels * 2)
        insert_silence(round(elapsed * rate))
    return [path]


def transcript_text(folder):
    with connect(folder) as db:
        captures = db.execute("SELECT * FROM captures").fetchall()
        blocks = list(caption_blocks(db, tuple(row["at"] for row in captures)))
    lines = [(at, f"[{stamp(at)}] {speaker}\n{text}") for at, speaker, text in blocks]
    lines.extend(
        (r["at"], f"[{stamp(r['at'])}] 화면 캡처: captures/{r['filename']}")
        for r in captures
    )
    return "\n\n".join(text for _, text in sorted(lines)) + ("\n" if lines else "")


def export(folder, mode):
    recover(folder)
    suffix = datetime.now().strftime("%H%M%S") + "_" + uuid.uuid4().hex[:4]
    paths = []
    if mode in ("both", "txt"):
        with connect(folder) as db:
            if db.execute("SELECT 1 FROM clips WHERE done=0 LIMIT 1").fetchone():
                raise ValueError(
                    "미처리 음성이 있습니다. 모델을 선택해 자막 재처리를 실행하세요."
                )
        path = folder / f"회의록_{suffix}.txt"
        with atomic_file(path, "w", encoding="utf-8", newline="\n") as out:
            out.write(transcript_text(folder))
        paths.append(path)
    if mode in ("both", "wav"):
        for track in tracks(folder):
            paths.extend(export_track(folder, track, folder / f"{track}_{suffix}.wav"))
    return paths
