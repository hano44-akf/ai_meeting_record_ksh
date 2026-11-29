"""Group final transcript words without rewriting the recognized text."""

import json
import re

PAUSE_SECONDS = 0.7
MAX_TURN_SECONDS = 15
UNKNOWN = "화자 미확정"


def ensure_speaker_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS speaker_turns (
        track TEXT, start REAL, end REAL, identity TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS speaker_names (
        track TEXT, identity TEXT, label TEXT, PRIMARY KEY(track, identity))""")


def _utterance_words(row):
    if row["edited"] or row["speaker_confirmed"]:
        return None
    try:
        words = json.loads(row["words"] or "[]")
        if not words or any(len(item) != 3 for item in words):
            return None
        if "".join(row["text"].split()) != "".join(
            "".join(item[2] for item in words).split()
        ):
            return None
        return words
    except (TypeError, ValueError):
        return None


def _word_speaker(start, end, turns):
    duration = max(end - start, 0.04)
    end = start + duration
    hits = []
    for left, right, identity in turns:
        if left >= end:
            break
        overlap = min(end, right) - max(start, left)
        if overlap > 0.01:
            hits.append((overlap, left, right, identity))
    if not hits:
        return None
    best, left, right, identity = max(hits)
    for _, other_left, other_right, other in hits:
        if (
            other != identity
            and min(end, right, other_right) - max(start, left, other_left)
            > duration * 0.25
        ):
            return "중첩"
    if best < duration * 0.4:
        return None
    return identity


def caption_blocks(db, capture_times=()):
    ensure_speaker_tables(db)
    turns = {}
    for track, start, end, identity in db.execute(
        "SELECT track,start,end,identity FROM speaker_turns ORDER BY start"
    ):
        turns.setdefault(track, []).append((start, end, identity))
    names = {
        (track, identity): label
        for track, identity, label in db.execute(
            "SELECT track,identity,label FROM speaker_names"
        )
    }
    pieces = []
    for row in db.execute("SELECT * FROM captions ORDER BY start,id"):
        track = row["track"]
        track_turns = turns.get(track, ())
        words = _utterance_words(row)
        if words is None:
            pieces.append(
                (
                    row["start"],
                    row["end"],
                    track,
                    row["speaker"],
                    row["id"],
                    row["text"],
                    True,
                    (row["final_id"], row["speaker"]),
                )
            )
            continue
        for start, end, word in words:
            if not word.strip():
                continue
            if track_turns:
                who = _word_speaker(start, end, track_turns)
                label = names.get((track, who), who if who == "중첩" else UNKNOWN)
            else:
                label, who = row["speaker"], row["final_id"]
            pieces.append(
                (start, end, track, label, row["id"], word, False, (who, label))
            )
    pieces.sort(key=lambda p: p[0])
    current = None

    def emit(line):
        return line[0], line[3], line[5].strip()

    for part in pieces:
        if current is None:
            current = part
            continue
        t0, end, track, label, uid, text, fixed, key = current
        start, end2, track2, label2, uid2, token, fixed2, key2 = part
        complete = bool(re.search(r"(?<!\.)[.!?。！？][”’\"’)]?$", text.rstrip()))
        boundary = (
            fixed
            or fixed2
            or track != track2
            or key != key2
            or start - end >= PAUSE_SECONDS
            or end2 - t0 > MAX_TURN_SECONDS
            or complete
            or any(end <= at <= start for at in capture_times)
        )
        if boundary:
            yield emit(current)
            current = part
        else:
            space = " " if uid != uid2 and not token[0].isspace() else ""
            current = (
                t0,
                max(end, end2),
                track,
                label,
                uid2,
                text + space + token,
                False,
                key,
            )
    if current is not None:
        yield emit(current)
