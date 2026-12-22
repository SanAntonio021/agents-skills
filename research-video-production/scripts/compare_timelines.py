"""Compare two full-film timing sheets or two SRT tracks without editing them."""
import argparse
from collections import Counter
from difflib import SequenceMatcher
from fractions import Fraction
import json
from pathlib import Path
import re


def require(condition, message):
    if not condition:
        raise ValueError(message)


def srt_rows(text):
    def milliseconds(stamp):
        match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{3})", stamp)
        require(match, f"Invalid SRT timestamp: {stamp}")
        h, m, s, ms = map(int, match.groups())
        return ((h * 60 + m) * 60 + s) * 1000 + ms

    cues = []
    for block in re.split(r"\n[ \t]*\n+", text.strip()):
        lines = block.strip().splitlines()
        require(len(lines) >= 3 and lines[0].strip().isdigit(), "Invalid SRT block")
        times = lines[1].split()
        require(len(times) == 3 and times[1] == "-->", "Invalid SRT timing")
        cues.append(dict(index=int(lines[0]), text="\n".join(lines[2:]),
                         start_ms=milliseconds(times[0]), end_ms=milliseconds(times[2])))
    return cues


def load(path):
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".srt":
        return {"subtitles": srt_rows(text)}
    data = json.loads(text)
    require(isinstance(data, dict), "Expected a JSON object")
    require(Fraction(str(data["fps"])) > 0, "Invalid fps")
    require(type(data["total_frames"]) is int and data["total_frames"] > 0,
            "Invalid total_frames")
    return data


def interval(row, unit):
    start, end = row["start_" + unit], row["end_" + unit]
    require(type(start) is int and type(end) is int and 0 <= start < end,
            f"Invalid {unit} interval: {start}, {end}")
    return start, end


def tracks(data, unit):
    out = {}
    for kind, key in (("parts", "part"), ("shots", "shot"), ("subtitles", "index")):
        if kind not in data:
            continue
        rows = data[kind]
        require(isinstance(rows, list) and rows, f"Expected non-empty {kind}")
        fields = (key, "start_" + unit, "end_" + unit)
        if kind == "subtitles":
            fields += ("part", "text", "start_ms", "end_ms", "speech_end_frame")
        require(all(isinstance(row, dict) for row in rows), f"Invalid {kind} row")
        out[kind] = [{k: row[k] for k in fields if k in row} for row in rows]
        ids = [row[key] for row in out[kind]]
        require(all(type(x) in (str, int) and str(x).strip() for x in ids)
                and len(set(ids)) == len(ids), f"Missing or duplicate {key}")
    if "subtitle_count" in data:
        require(len(out.get("subtitles", [])) == data["subtitle_count"], "Subtitle count mismatch")
    parts = data.get("parts", [])
    if any("clauses" in p for p in parts):
        require(all(isinstance(p.get("clauses"), list) for p in parts),
                "Incomplete clause lists")
        require(all(isinstance(c, dict) for p in parts for c in p["clauses"]),
                "Invalid clause row")
        fields = ("text", "start_frame", "end_frame", "start_ms", "end_ms",
                  "start_sample", "end_sample")
        out["clauses"] = [dict({k: c[k] for k in fields if k in c}, part=p["part"], index=i)
                          for p in parts for i, c in enumerate(p["clauses"], 1)]
        require(out["clauses"], "Empty clause lists")
    require("subtitles" in out or "clauses" in out, "Missing subtitles and clauses")
    for kind, rows in out.items():
        previous = -1
        for row in rows:
            start, end = interval(row, unit)
            require(start >= previous, f"Unsorted {kind}")
            previous = start
            if unit == "frame":
                require(end <= data["total_frames"], f"{kind} outside film")
            for extra in ("ms", "sample"):
                if "start_" + extra in row or "end_" + extra in row:
                    interval(row, extra)
            if kind in ("clauses", "subtitles"):
                require(isinstance(row["text"], str) and row["text"].strip(), "Empty text")
    return out


def changes(kind, old, new):
    # Cue numbers often shift after an insertion. Use text and context instead.
    def identity(row):
        if kind in ("parts", "shots"):
            return row[kind[:-1]]
        return row.get("part"), row["text"]

    a, b = ([identity(r) for r in rows] for rows in (old, new))
    repeated = {key for key, n in (Counter(a) | Counter(b)).items() if n > 1} if a != b else set()
    for op, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            # Splits, merges and rewrites have no guaranteed one-to-one mapping.
            yield dict(change=op, old=old[i:j], new=new[k:l])
            continue
        for x, y in zip(old[i:j], new[k:l]):
            keys = (x.keys() | y.keys()) - {"index"}
            if any(x.get(field) != y.get(field) for field in keys):
                tag = "review_repeat" if identity(x) in repeated else "timing"
                yield dict(change=tag, old=[x], new=[y])


def compare(old, new):
    require(("fps" in old) == ("fps" in new), "Use two JSON sheets or two SRT files")
    unit = "frame" if "fps" in old else "ms"
    result = {"unit": unit, "interval": "[start,end)"}
    if unit == "frame":
        require(Fraction(str(old["fps"])) == Fraction(str(new["fps"])),
                "Frame rates differ. Convert both sheets to the same time base first.")
        require(old.get("sample_rate") == new.get("sample_rate"), "Sample rates differ")
        result.update(fps=old["fps"], total_frames=[old["total_frames"], new["total_frames"]])
    before, after = tracks(old, unit), tracks(new, unit)
    require(before.keys() == after.keys(), "Different tracks. Compare equivalent sheets.")
    diff = {kind: list(changes(kind, rows, after[kind])) for kind, rows in before.items()}
    result["changes"] = diff
    # A section cut may move in silence, even if no cue moves with it.
    windows = []
    for source, edits in diff.items():
        for edit in edits:
            if source in ("parts", "shots") and edit["change"] == "timing":
                original = interval(edit["old"][0], unit)
                revised = interval(edit["new"][0], unit)
                windows.extend((min(a, b), max(a, b))
                               for a, b in zip(original, revised) if a != b)
            else:
                windows.extend(interval(r, unit) for r in edit["old"] + edit["new"])

    # Inspect both timelines, including the shot a cue moved away from.
    for kind in ("parts", "shots"):
        if kind not in before:
            continue
        affected = set()
        for clip in before[kind] + after[kind]:
            start, end = interval(clip, unit)
            if any(start < right and end > left for left, right in windows):
                affected.add(clip[kind[:-1]])
        result["review_" + kind] = sorted(affected, key=str)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    args = parser.parse_args()
    try:
        result = compare(load(args.old), load(args.new))
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
