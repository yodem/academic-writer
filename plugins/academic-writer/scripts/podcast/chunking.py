"""Split an episode into render chunks.

A chunk is a list of (segment_id, turn) pairs in episode order. Chunks are cut at
segment boundaries; a segment is split at turn boundaries only when it alone is longer
than the limit. Estimated seconds for a turn = words / wpm * 60.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

Chunk = List[Tuple[str, Dict[str, Any]]]


def turn_seconds(turn: Dict[str, Any], wpm: float) -> float:
    return len(str(turn.get("text", "")).split()) / float(wpm) * 60.0


def chunk(episode: Dict[str, Any], max_seconds: Optional[float], wpm: float,
          one_segment_per_chunk: bool = False) -> List[Chunk]:
    """Return the chunks for an episode.

    max_seconds=None means one chunk per segment (backends without a request-size limit).
    one_segment_per_chunk keeps short segments apart too, so a chunk never holds two segments (an engine whose
    turn timings are estimates cannot be cut inside a chunk, so each chapter must start a chunk).
    """
    chunks: List[Chunk] = []
    current: Chunk = []
    current_s = 0.0

    def flush() -> None:
        nonlocal current, current_s
        if current:
            chunks.append(current)
        current, current_s = [], 0.0

    for seg in episode["segments"]:
        pairs: Chunk = [(seg["id"], t) for t in seg["turns"]]
        if max_seconds is None:
            flush()
            chunks.append(pairs)
            continue
        seg_s = sum(turn_seconds(t, wpm) for _, t in pairs)
        if seg_s > max_seconds:
            flush()
            for pair in pairs:
                s = turn_seconds(pair[1], wpm)
                if current and current_s + s > max_seconds:
                    flush()
                current.append(pair)
                current_s += s
            flush()
        elif current and (one_segment_per_chunk or current_s + seg_s > max_seconds):
            flush()
            current, current_s = list(pairs), seg_s
        else:
            current.extend(pairs)
            current_s += seg_s
    flush()
    return chunks
