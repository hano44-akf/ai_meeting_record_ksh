"""Offline Nemotron diarization and time-overlap speaker assignment."""

import os
import shutil
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

from .storage import connect, export_track, tracks
from .transcript import ensure_speaker_tables


def diarization_paths(base, settings):
    """Resolve saved paths, then the known portable layout."""
    portable = {
        "diar_exe": base / "runtime" / "nemo" / "bin" / "nemo-speech.exe",
        "diar_model": base / "models" / "nemotron" / "Nemotron-3-Diarization.q8_0.gguf",
    }
    result = {}
    for key, bundled in portable.items():
        custom = settings.get(key)
        result[key] = (
            str(Path(custom)) if custom and Path(custom).is_file() else str(bundled)
        )
    return result


def parse_rttm(text):
    turns = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[0] == "SPEAKER":
            start, length = float(parts[3]), float(parts[4])
            if length > 0:
                turns.append((start, start + length, parts[7].removeprefix("speaker_")))
    return sorted(turns)


def assign(db, track, turns):
    ensure_speaker_tables(db)
    captions = db.execute("SELECT * FROM captions WHERE track=?", (track,)).fetchall()
    labels, identities = {}, {}
    finals_to_names, names_to_finals = defaultdict(set), defaultdict(set)
    for row in captions:
        scores = defaultdict(float)
        length = row["end"] - row["start"]
        for start, end, speaker in turns:
            if start >= row["end"]:
                break
            overlap = min(row["end"], end) - max(row["start"], start)
            if overlap > 0:
                scores[speaker] += overlap
        contenders = {
            speaker
            for speaker, score in scores.items()
            if score >= max(0.12, length * 0.15)
        }
        if not contenders:
            continue
        uid = row["id"]
        best = max(scores, key=scores.__getitem__)
        identities[uid] = best
        labels[uid] = (best, len(contenders) > 1)
        if (
            row["speaker_confirmed"]
            and row["speaker"] not in ("나", "화자 미확정")
            and not row["speaker"].startswith(("최종 화자 ", "중첩", "이름 확인 필요"))
        ):
            names_to_finals[row["speaker"]].update(contenders)
            for contender in contenders:
                finals_to_names[contender].add(row["speaker"])
    db.execute(
        "UPDATE captions SET final_id=NULL,speaker=CASE WHEN speaker_confirmed=0 THEN '화자 미확정' ELSE speaker END WHERE track=?",
        (track,),
    )

    def final_name(identity):
        names = finals_to_names[identity]
        if len(names) == 1 and len(names_to_finals[next(iter(names))]) == 1:
            return next(iter(names))
        return "이름 확인 필요" if names else f"최종 화자 {identity}"

    db.execute("DELETE FROM speaker_turns WHERE track=?", (track,))
    db.execute("DELETE FROM speaker_names WHERE track=?", (track,))
    db.executemany(
        "INSERT INTO speaker_turns VALUES (?,?,?,?)", ((track, *turn) for turn in turns)
    )
    db.executemany(
        "INSERT INTO speaker_names VALUES (?,?,?)",
        (
            (track, identity, final_name(identity))
            for identity in {turn[2] for turn in turns}
        ),
    )
    for uid, (best, overlap) in labels.items():
        label = "중첩 / 복수 화자" if overlap else final_name(best)
        db.execute(
            "UPDATE captions SET final_id=?,speaker=CASE WHEN speaker_confirmed=0 THEN ? ELSE speaker END WHERE id=?",
            (identities[uid], label, uid),
        )


def run(folder, settings):
    exe, model = (
        Path(settings["diar_exe"]).resolve(),
        Path(settings["diar_model"]).resolve(),
    )
    if not exe.is_file() or not model.is_file() or model.suffix.lower() != ".gguf":
        raise ValueError("NeMo Speech 실행 파일과 로컬 GGUF 모델을 선택하세요.")
    with connect(folder) as db:
        personal = db.execute("SELECT personal FROM metadata").fetchone()[0]
    # The native Windows CLI takes narrow argv. Use relative ASCII names,
    # including when the meeting or installed model lives in a Korean path.
    with tempfile.TemporaryDirectory(prefix="meeting-diar-") as scratch:
        local_model = Path(scratch) / "speaker.gguf"
        try:
            os.link(model, local_model)
        except OSError:
            shutil.copyfile(model, local_model)
        for track in tracks(folder):
            if track == "mic" and personal:
                continue
            wav = Path(scratch) / (track + ".wav")
            paths = export_track(folder, track, wav)
            if paths != [wav]:
                raise ValueError("분할 WAV는 현재 화자 분석에서 지원하지 않습니다.")
            rttm = wav.with_suffix(".rttm")
            subprocess.run(
                [
                    str(exe),
                    "diarize",
                    wav.name,
                    "--model",
                    local_model.name,
                    "--device",
                    "cpu",
                    "--format",
                    "rttm",
                    "--output",
                    rttm.name,
                ],
                cwd=scratch,
                check=True,
                timeout=3600,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            with connect(folder) as db:
                assign(db, track, parse_rttm(rttm.read_text(encoding="utf-8")))
