"""Local alias matching and durable alert suppression."""

import re
import unicodedata

from rapidfuzz.fuzz import partial_ratio


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[^\w]+", "", text).replace("_", "")


def matches(text, aliases, threshold):
    folded = unicodedata.normalize("NFKC", text).casefold()
    compact = normalize(folded)
    for alias in aliases:
        needle = normalize(alias)
        if not needle:
            continue
        if needle.isascii():
            token = r"[\s_-]*".join(re.escape(c) for c in needle)
            if re.search(r"(?<![a-z0-9])" + token + r"(?![a-z0-9])", folded):
                return True
        elif needle in compact:
            return True
        if (
            threshold < 100
            and len(needle) >= 4
            and partial_ratio(needle, compact) >= threshold
        ):
            return True
    return False


def update_alerts(db, uid, at, text, keywords, cooldown, threshold, live):
    for aliases in keywords:
        name = aliases[0]
        found = matches(text, aliases, threshold)
        row = db.execute(
            "SELECT 1 FROM alerts WHERE caption=? AND keyword=?", (uid, name)
        ).fetchone()
        if row:
            db.execute(
                "UPDATE alerts SET corrected=? WHERE caption=? AND keyword=?",
                (not found, uid, name),
            )
        elif found:
            recent = db.execute(
                """
                SELECT 1 FROM alerts JOIN captions ON caption=id
                WHERE keyword=? AND fired=1 AND abs(start-?)<?
            """,
                (name, at, cooldown),
            ).fetchone()
            db.execute(
                "INSERT INTO alerts VALUES (?,?,?,0)", (uid, name, live and not recent)
            )
