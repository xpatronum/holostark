"""Small, opt-in progress markers and duration samples for the board overview."""

import re
from statistics import median

_FENCE = re.compile(r"`{3,}|~{3,}")
_STATUS = re.compile(
    r"(?:STATUS|СТАТУС)\s*:\s*(\d{1,3})\s*%\s*(?:[|–—-]\s*(.*))?", re.IGNORECASE
)
_IDEA = re.compile(
    r"(?:SUGGESTION|ПРЕДЛОЖЕНИЕ|VORSCHLAG)(?:\s*\d+)?\s*:\s*(.+)", re.IGNORECASE
)


def markers(event: dict) -> dict:
    """Only explicit lines in public events can enter the overview. Ignore code examples."""
    data = {}
    fence = ""
    for line in (event.get("text") or "").splitlines():
        # A tab in the first four columns also indents code, even inside a fence.
        if line.startswith("    ") or line.lstrip(" ").startswith("\t"):
            continue
        line = line.strip()
        if fence:
            if line.startswith(fence) and not line.rstrip(fence[0]):
                fence = ""
            continue
        if opening := _FENCE.match(line):
            if line[0] == "~" or "`" not in line[opening.end() :]:
                fence = opening[0]
            continue
        if event["kind"] != "final" and (match := _STATUS.fullmatch(line)):
            percent = int(match[1])
            if percent <= 100:
                data["progress"] = {
                    "percent": min(99, percent),
                    "ts": event["ts"],
                    "doing": (match[2] or "").strip()[:140],
                }
        if event["kind"] == "final" and (match := _IDEA.fullmatch(line)):
            idea = match[1].strip()
            ideas = data.setdefault("suggestions", [])
            if 0 < len(idea) <= 360 and idea not in ideas:
                ideas.append(idea)
                if len(ideas) >= 3:
                    break
    return data


class Durations:
    """A bounded sample per channel and agent. Initial changefeed rows can arrive out of order."""

    def __init__(self):
        self.samples = {}

    def observe(self, row):
        if row.get("kind") != "final" or row["state"] != "done":
            return
        elapsed = row["ts"] - row.get("started_ms", row["ts"])
        if elapsed <= 0:
            return
        rows = self.samples.setdefault((row["run"], row["agent"]), {})
        rows[row["id"]] = (row["ts"], row.get("title"), row.get("model"), elapsed)
        if len(rows) > 12:
            del rows[min(rows, key=lambda key: (rows[key][0], key))]

    def estimate(self, row):
        if row["state"] != "working" or row["kind"] == "final":
            return row
        samples = self.samples.get((row["run"], row["agent"]), {})
        matches = [
            duration
            for ts, title, model, duration in samples.values()
            if title == row.get("title")
            and model == row.get("model")
            and ts <= row.get("started_ms", 0)
        ]
        if len(matches) < 3:
            return row
        typical = median(matches)
        # A highly variable job has no useful estimate.
        if median(abs(x - typical) for x in matches) > typical / 2:
            return row
        return {**row, "typical_ms": int(typical), "sample_count": len(matches)}
