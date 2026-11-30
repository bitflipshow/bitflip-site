#!/usr/bin/env python3
"""Interleave per-speaker WhisperX responses into BitFlip transcript Markdown."""

from __future__ import annotations

import bisect
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

try:
    from .audio_energy import is_suspicious, silent_segments
    from .transcript_common import (
        fmt_ts,
        segment_bounds,
        validate_segments,
        valid_word_bounds,
    )
except ImportError:  # direct execution as `python scripts/whisperx_tracks_api_to_md.py`
    from audio_energy import is_suspicious, silent_segments
    from transcript_common import (
        fmt_ts,
        segment_bounds,
        validate_segments,
        valid_word_bounds,
    )

PAUSE_GAP = 1.5  # silence that always ends a turn
REJOIN_GAP = 4.0  # always rejoin a speaker's back-to-back turns this close
MERGE_GAP = 8.0  # rejoin up to this far apart...
MERGE_MIN_WORDS = 5  # ...unless the earlier turn is a short standalone reply
SENTENCE_END = (".", "?", "!", "\u2026")
CLOSERS = "\"'\u201d\u2019)]"


def ends_sentence(word: str) -> bool:
    return word.rstrip(CLOSERS).endswith(SENTENCE_END)

Item = tuple[float, float, str, str]  # start, end, speaker, text


def build_turns(words: list[Item], other_starts: list[float]) -> list[Item]:
    """Group ONE speaker's words into turns, keeping overlapped sentences whole.

    A turn ends at a long pause, or at the end of a sentence if someone else
    started talking since the turn began.
    """
    turns: list[Item] = []
    current: list[Item] = []

    def flush() -> None:
        if current:
            turns.append((current[0][0], max(w[1] for w in current), current[0][2],
                          " ".join(w[3] for w in current)))
            current.clear()

    for word in sorted(words, key=lambda item: item[0]):
        if current:
            previous = current[-1]
            paused = word[0] - previous[1] >= PAUSE_GAP
            i = bisect.bisect_right(other_starts, current[0][0])
            interrupted = i < len(other_starts) and other_starts[i] < word[0]
            if paused or (interrupted and ends_sentence(previous[3])):
                flush()
        current.append(word)
    flush()
    return turns


def convert_directory(json_dir: str, prompt: str = "", hotwords: str = "") -> tuple[str, int, int, dict[str, int]]:
    directory = Path(json_dir)
    if not directory.is_dir():
        raise ValueError(f"JSON directory does not exist: {json_dir}")
    json_files = sorted(path for path in directory.iterdir() if path.is_file() and path.suffix == ".json")
    if not json_files:
        raise ValueError(f"no JSON files found in {json_dir}")

    all_words: list[tuple[float, float, str, str]] = []
    word_counts: dict[str, int] = {}
    dropped_phrases = 0
    kept_candidates = 0

    for path in json_files:
        speaker = path.stem
        with path.open(encoding="utf-8") as source:
            data: Any = json.load(source)
        segments = validate_segments(data, str(path))
        word_count = 0

        track = path.with_suffix(".track")
        audio_path = track.read_text(encoding="utf-8").strip() if track.is_file() else None
        silent = silent_segments(segments, audio_path, speaker, prompt, hotwords)

        for index, segment in enumerate(segments):
            seg_start, seg_end = segment_bounds(segment)
            text = segment.get("text", "").strip()
            if index in silent:
                dropped_phrases += 1
                continue
            if text and is_suspicious(text, prompt, hotwords):
                kept_candidates += 1

            words = segment.get("words", [])
            if words:
                # WhisperX leaves untimed any word it cannot align (often numbers);
                # place those right after the previous word so they stay in order.
                last_end = seg_start
                for word in words:
                    if not isinstance(word, dict):
                        raise ValueError(f"{path}: segment {index} contains a non-object word")
                    word_text = word.get("word", "")
                    if not isinstance(word_text, str):
                        raise ValueError(f"{path}: segment {index} contains invalid word text")
                    word_text = word_text.strip()
                    if not word_text:
                        continue
                    start, end = valid_word_bounds(word, last_end)
                    last_end = end
                    all_words.append((start, end, speaker, word_text))
                    word_count += 1
            elif text:
                all_words.append((seg_start, seg_end, speaker, text))
                word_count += len(text.split())

        word_counts[speaker] = word_count
        print(f"  {speaker}: {word_count} words")

    if not all_words:
        raise ValueError("no usable words extracted from any track")

    # Pass 1: split each speaker on pauses only, to find where people start talking.
    words_by_speaker = {
        speaker: [w for w in all_words if w[2] == speaker] for speaker in word_counts}
    pause_turns = {
        speaker: build_turns(words, []) for speaker, words in words_by_speaker.items()}

    # Pass 2: also end a turn at a sentence boundary once someone else has started
    # a turn. Turn starts, not every word, so another speaker's ongoing speech or a
    # stray word mid-turn does not count as an interruption.
    turns: list[Item] = []
    for speaker, words in words_by_speaker.items():
        others = sorted(t[0] for other, ts in pause_turns.items() if other != speaker for t in ts)
        turns.extend(build_turns(words, others))
    turns.sort(key=lambda item: item[0])

    merged: list[Item] = []
    for start, end, speaker, text in turns:
        gap = start - merged[-1][1] if merged else 0.0
        if merged and merged[-1][2] == speaker and (
                gap < REJOIN_GAP
                or (gap < MERGE_GAP and len(merged[-1][3].split()) >= MERGE_MIN_WORDS)):
            prev_start, prev_end, _, prev_text = merged[-1]
            merged[-1] = (prev_start, max(prev_end, end), speaker, f"{prev_text} {text}")
        else:
            merged.append((start, end, speaker, text))

    if not merged:
        raise ValueError("no transcript lines remain after grouping")
    output = "".join(
        f"**{speaker}**: {text}\n*{fmt_ts(start)}*\n\n"
        for start, _, speaker, text in merged
    )
    return output, dropped_phrases, kept_candidates, word_counts


def write_atomic(path: str, content: str) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            output.write(content)
        os.replace(temp_name, destination)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def main() -> int:
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <json_dir> <output.md>", file=sys.stderr)
        return 2
    json_dir, output_path = sys.argv[1:]
    try:
        content, dropped, kept, counts = convert_directory(
            json_dir,
            prompt=os.environ.get("WHISPER_PROMPT", ""),
            hotwords=os.environ.get("WHISPER_HOTWORDS", ""),
        )
        write_atomic(output_path, content)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    line_count = sum(1 for line in content.splitlines() if line.startswith("**"))
    print(f"Total words across tracks: {sum(counts.values())}")
    print(f"Transcript written: {output_path} ({line_count} lines)")
    if dropped:
        print(f"Suppressed {dropped} phrase(s) with no matching sound on the track")
    if kept:
        print(f"Kept {kept} suspicious phrase(s): not shown to be silent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
