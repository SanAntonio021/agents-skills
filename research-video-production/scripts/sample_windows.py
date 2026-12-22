"""Produce local candidate frames for inspection, never an edit decision."""
import argparse
import json
import math
from pathlib import Path

import av


# Adapted from whitehole-era/media-index-skill, scripts/prepare.py:windows_for.
# Copyright (c) 2026 whitehole-era. See ../references/media-index-LICENSE.txt.
def windows_for(duration, last_frame_time, start=0, stop=None):
    end = duration if stop is None else min(duration, stop)
    if not 0 <= start < end or not math.isfinite(end):
        raise ValueError("Invalid sampling interval")
    step = 20 if duration > 300 else 12
    for i in range(math.ceil((end - start) / step)):
        left = start + i * step
        right = min(left + step, end)
        times = [left + (right - left) * f for f in (0.1, 0.5, 0.9)]
        yield left, right, times, [min(t, last_frame_time) for t in times]


def sample(src, out, start, end):
    with av.open(str(src)) as clip:
        st = clip.streams.video[0]
        origin = st.start_time or 0
        if st.duration:
            duration = float(st.duration * st.time_base)
        elif clip.duration:
            duration = clip.duration / av.time_base
        else:
            raise ValueError("Missing duration. Inspect original timestamps.")
        last = max(0.0, duration - (1 / float(st.average_rate) if st.average_rate else 0))
        out.mkdir(exist_ok=False)
        for n, (left, right, requested, seeks) in enumerate(windows_for(duration, last, start, end)):
            result = {"start": left, "end": right, "samples": []}
            for j, seek in enumerate(seeks):
                clip.seek(origin + int(seek / st.time_base), stream=st, backward=True)
                chosen = None
                for frame in clip.decode(st):
                    if frame.pts is None:
                        continue
                    actual = float((frame.pts - origin) * st.time_base)
                    chosen = frame
                    if actual >= seek:
                        break
                if chosen is None:
                    raise ValueError(f"No frame at {seek:.3f}")
                image = chosen.to_image()
                image.thumbnail((640, 360))
                file = out / f"{n:04d}-{j}.jpg"
                image.save(file, quality=80)
                result["samples"].append({"target": requested[j], "seek": seek, "actual": actual,
                                          "inside": left <= actual < right, "file": file.name})
            print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("output", type=Path, help="New preview directory under the task temp folder")
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--end", type=float)
    args = parser.parse_args()
    sample(args.original, args.output, args.start, args.end)
