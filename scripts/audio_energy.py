#!/usr/bin/env python3
"""Measure speaker-track loudness to spot text transcribed from silence."""

from __future__ import annotations

import math
import re
import statistics
import subprocess
import sys
from difflib import SequenceMatcher
from typing import Any

try:
    from .transcript_common import (
        fmt_ts,
        is_filler_phrase,
        likely_silence_hallucination,
        normalize_phrase,
        segment_bounds,
        valid_word_bounds,
    )
except ImportError:  # direct script execution
    from transcript_common import (
        fmt_ts,
        is_filler_phrase,
        likely_silence_hallucination,
        normalize_phrase,
        segment_bounds,
        valid_word_bounds,
    )

SAMPLE_RATE = 16000
FRAME_SECONDS = 0.05
QUIET_MARGIN_DB = 25.0   # this far below the speaker's normal level is "quiet"
SILENCE_FLOOR_DB = -60.0  # at or below this counts as silence for any speaker
ECHO_SIMILARITY = 0.85
MIN_HOTWORD_ECHO = 3     # hotwords in a row, with nothing else, look like an echo

_LEVEL_KEY = "lavfi.astats.Overall.RMS_level"


def frame_levels(path: str) -> list[float]:
    """Return the RMS level (dBFS) of each frame of an audio file, via ffmpeg."""
    samples = int(SAMPLE_RATE * FRAME_SECONDS)
    filters = (
        f"aresample={SAMPLE_RATE},asetnsamples=n={samples},"
        "astats=metadata=1:reset=1,"
        f"ametadata=mode=print:key={_LEVEL_KEY}:file=-"
    )
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1",
         "-af", filters, "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    prefix = f"{_LEVEL_KEY}="
    levels = [float(line[len(prefix):]) for line in result.stdout.splitlines()
              if line.startswith(prefix)]
    if not levels:
        raise ValueError(f"ffmpeg returned no audio levels for {path}")
    return levels


def span_level(levels: list[float], spans: list[tuple[float, float]]) -> float | None:
    """Loudness of the louder frames (90th percentile) within the time spans."""
    frames: list[float] = []
    for start, end in spans:
        first = max(0, int(start / FRAME_SECONDS))
        last = max(first + 1, math.ceil(end / FRAME_SECONDS))
        frames.extend(levels[first:last])
    frames = sorted(-math.inf if math.isnan(f) else f for f in frames)
    if not frames:
        return None
    return frames[int(0.9 * (len(frames) - 1))]


def quiet_threshold(speech_levels: list[float]) -> float:
    """Level below which a phrase counts as quiet for this speaker."""
    finite = [level for level in speech_levels if math.isfinite(level)]
    if not finite:
        return SILENCE_FLOOR_DB
    return max(statistics.median(finite) - QUIET_MARGIN_DB, SILENCE_FLOOR_DB)


def _sentences(text: str) -> list[str]:
    return [s for s in (normalize_phrase(p) for p in re.split(r"[.!?]+", text)) if s]


def is_prompt_echo(text: str, prompt: str, hotwords: str) -> bool:
    """True if the text is only prompt sentences, or only a run of hotwords."""
    spoken = _sentences(text)
    if not spoken:
        return False
    prompted = _sentences(prompt)
    if prompted and all(
        any(SequenceMatcher(None, s, p).ratio() >= ECHO_SIMILARITY for p in prompted)
        for s in spoken
    ):
        return True
    names = {normalize_phrase(w) for w in hotwords.split(",")} - {""}
    parts = [normalize_phrase(p) for p in re.split(r"[,.!?;]+", text)]
    parts = [p for p in parts if p]
    return len(parts) >= MIN_HOTWORD_ECHO and all(p in names for p in parts)


def is_suspicious(text: str, prompt: str = "", hotwords: str = "") -> bool:
    return is_filler_phrase(text) or is_prompt_echo(text, prompt, hotwords)


def spoken_spans(segment: dict[str, Any]) -> list[tuple[float, float]]:
    """Word timings if the segment has them, otherwise the segment's own bounds."""
    start, end = segment_bounds(segment)
    spans = []
    for word in segment.get("words", []):
        # Skip words WhisperX could not align (no usable start); they have no
        # real position in the audio to measure.
        if not isinstance(word, dict) or not _is_time(word.get("start")):
            continue
        spans.append(valid_word_bounds(word, start))
    return spans or [(start, end)]


def _is_time(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def silent_segments(segments: list[dict[str, Any]], audio_path: str | None, label: str,
                    prompt: str = "", hotwords: str = "") -> set[int]:
    """Indexes of suspicious segments with no matching sound in the audio.

    If the audio cannot be measured, fall back to Whisper's own no-speech
    metadata, so strong non-speech evidence still drops a suspicious phrase.
    """
    texts = [str(s.get("text", "")).strip() for s in segments]
    suspects = {i for i, text in enumerate(texts) if is_suspicious(text, prompt, hotwords)}
    if not suspects:
        return set()

    def fallback(reason: str) -> set[int]:
        print(f"  WARNING: {label}: {reason}; using no-speech metadata instead", file=sys.stderr)
        return {i for i in suspects if likely_silence_hallucination(segments[i])}

    if not audio_path:
        return fallback("no audio path, silence check skipped")
    try:
        levels = frame_levels(audio_path)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        return fallback(f"silence check skipped: {error}")

    measured = [span_level(levels, spoken_spans(s)) for s in segments]
    threshold = quiet_threshold(
        [level for i, level in enumerate(measured) if i not in suspects and level is not None])
    dropped = set()
    for i in sorted(suspects):
        level = measured[i]
        if level is None:
            if likely_silence_hallucination(segments[i]):
                dropped.add(i)
            continue
        # Near-silence is enough on its own. Merely quiet (below this speaker's
        # usual level) also needs Whisper's own no-speech evidence, so a softly
        # spoken real phrase is not dropped on loudness alone.
        quiet = level <= SILENCE_FLOOR_DB or (
            level < threshold and likely_silence_hallucination(segments[i]))
        if quiet:
            dropped.add(i)
        print(f"  {'DROPPED' if quiet else 'kept'} {label} "
              f"{fmt_ts(segment_bounds(segments[i])[0])} "
              f"({level:.0f} dB, threshold {threshold:.0f} dB): {texts[i]!r}")
    return dropped
