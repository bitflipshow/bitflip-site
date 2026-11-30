"""Regression tests for WhisperX response-to-Markdown converters."""

import json
import math
import shutil
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from scripts.whisperx_api_to_md import convert as convert_single
from scripts.whisperx_tracks_api_to_md import convert_directory


def write_wav(path, seconds, loud_ranges):
    """Mono 16 kHz WAV: a tone inside loud_ranges (seconds), digital silence elsewhere."""
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        for i in range(16000 * seconds):
            t = i / 16000
            loud = any(a <= t < b for a, b in loud_ranges)
            value = int(6000 * math.sin(i * 0.17)) if loud else 0
            output.writeframesraw(struct.pack("<h", value))


class SingleTrackConverterTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_drops_prompt_echo_over_silence_in_mixed_audio(self):
        prompt = "Welcome to BitFlip. So, how's it going?"
        data = {"segments": [
            {"start": 0.5, "end": 1.5, "text": "Welcome to BitFlip.", "speaker": "SPEAKER_00"},
            {"start": 3.0, "end": 4.5, "text": "Real opening sentence.", "speaker": "SPEAKER_00"},
            {"start": 5.0, "end": 5.8, "text": "Welcome to BitFlip.", "speaker": "SPEAKER_00"},
        ]}
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "mix.wav"
            write_wav(audio, 6, [(2.5, 6.0)])
            output, dropped, kept = convert_single(data, "test", str(audio), prompt, "")
        self.assertEqual((dropped, kept), (1, 1))
        self.assertEqual(output.count("Welcome to BitFlip"), 1)
        self.assertIn("*00:05*", output)


    def test_drops_only_standalone_phrase_with_strong_non_speech_metadata(self):
        data = {
            "segments": [
                {
                    "start": 1.0,
                    "end": 1.5,
                    "text": "Thank you!",
                    "speaker": "SPEAKER_00",
                    "no_speech_prob": 0.98,
                    "avg_logprob": -1.4,
                },
                {
                    "start": 3.0,
                    "end": 3.8,
                    "text": "Thank you.",
                    "speaker": "SPEAKER_00",
                    "no_speech_prob": 0.05,
                    "avg_logprob": -0.2,
                },
            ]
        }
        output, dropped, kept = convert_single(data)
        self.assertEqual(dropped, 1)
        self.assertEqual(kept, 1)
        self.assertEqual(output, "**Speaker_00**: Thank you.\n*00:03*\n\n")

    def test_missing_confidence_preserves_candidate_phrase(self):
        output, dropped, kept = convert_single(
            {"segments": [{"start": 0, "end": 1, "text": "Thanks", "speaker": "Alex"}]}
        )
        self.assertEqual((dropped, kept), (0, 1))
        self.assertIn("Thanks", output)

    def test_aligned_response_without_no_speech_probability_keeps_phrase(self):
        output, dropped, kept = convert_single(
            {"segments": [{"start": 0, "end": 1, "text": "Thank you", "avg_logprob": -1.5}]}
        )
        self.assertEqual((dropped, kept), (0, 1))
        self.assertIn("Thank you", output)

    def test_unreadable_audio_falls_back_to_no_speech_metadata(self):
        data = {"segments": [
            {"start": 1.0, "end": 1.5, "text": "Thank you!", "speaker": "SPEAKER_00",
             "no_speech_prob": 0.98, "avg_logprob": -1.4},
            {"start": 3.0, "end": 3.8, "text": "Thank you.", "speaker": "SPEAKER_00"},
        ]}
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = str(Path(temp_dir) / "missing.wav")
            output, dropped, kept = convert_single(data, "test", missing)
        self.assertEqual((dropped, kept), (1, 1))
        self.assertIn("*00:03*", output)
        self.assertNotIn("*00:01*", output)

    def test_converts_word_level_speaker_changes(self):
        data = {
            "segments": [
                {
                    "start": 1,
                    "end": 3,
                    "text": "Hello there",
                    "words": [
                        {"start": 1.1, "end": 1.5, "word": "Hello", "speaker": "SPEAKER_00"},
                        {"start": 1.6, "end": 2.0, "word": "there", "speaker": "SPEAKER_01"},
                    ],
                }
            ]
        }
        output, _, _ = convert_single(data)
        self.assertIn("**Speaker_00**: Hello", output)
        self.assertIn("**Speaker_01**: there", output)

    def test_empty_response_fails_instead_of_writing_empty_transcript(self):
        with self.assertRaises(ValueError):
            convert_single({"segments": []})


class PerTrackConverterTests(unittest.TestCase):
    def test_interleaves_tracks_and_keeps_real_thanks(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Geoff.json").write_text(
                json.dumps({"segments": [{"start": 1, "end": 2, "text": "Opening thought."}]}),
                encoding="utf-8",
            )
            (root / "Alex.json").write_text(
                json.dumps(
                    {
                        "segments": [
                            {
                                "start": 3,
                                "end": 4,
                                "text": "Thank you.",
                                "no_speech_prob": 0.1,
                                "avg_logprob": -0.2,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            output, dropped, kept, counts = convert_directory(temp_dir)
        self.assertEqual(dropped, 0)
        self.assertEqual(kept, 1)
        self.assertEqual(counts, {"Alex": 2, "Geoff": 2})
        self.assertLess(output.index("Opening thought"), output.index("Thank you"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_drops_suspicious_phrases_only_where_the_track_is_silent(self):
        prompt = "Welcome to BitFlip. So, how's it going?"
        hotwords = "BitFlip, Geoff, Stephen, UniFi"
        # Sound from 0-2s and 6-8s; digital silence elsewhere.
        segments = [
            (0.2, 1.8, "Real opening sentence."),
            (3.0, 3.8, "Thank you."),
            (4.0, 4.8, "Welcome to BitFlip."),
            (5.0, 5.8, "Geoff, Stephen, UniFi."),
            (6.1, 6.9, "Thank you."),
            (7.0, 7.8, "So, how's it going?"),
            (8.5, 9.5, "Unrelated words stay."),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            audio = root / "track.wav"
            write_wav(audio, 10, [(0, 2), (6, 8)])
            (root / "Alex.json").write_text(json.dumps({"segments": [
                {"start": a, "end": b, "text": t} for a, b, t in segments]}), encoding="utf-8")
            (root / "Alex.track").write_text(f"{audio}\n", encoding="utf-8")
            output, dropped, kept, _ = convert_directory(temp_dir, prompt, hotwords)
        self.assertEqual((dropped, kept), (3, 2))
        self.assertEqual(output.count("Thank you"), 1)
        self.assertNotIn("Welcome to BitFlip", output)
        self.assertNotIn("UniFi", output)
        self.assertIn("how's it going", output)
        self.assertIn("Unrelated words stay", output)

    def test_unmeasurable_audio_without_metadata_keeps_phrase(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Alex.json").write_text(
                json.dumps({"segments": [{"start": 1, "end": 2, "text": "Thank you"}]}),
                encoding="utf-8")
            (root / "Alex.track").write_text(str(root / "missing.wav"), encoding="utf-8")
            output, dropped, kept, _ = convert_directory(temp_dir)
        self.assertEqual((dropped, kept), (0, 1))
        self.assertIn("Thank you", output)

    def test_unmeasurable_audio_falls_back_to_no_speech_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Alex.json").write_text(json.dumps({"segments": [
                {"start": 1, "end": 2, "text": "Thank you",
                 "no_speech_prob": 0.99, "avg_logprob": -1.5},
                {"start": 4, "end": 5, "text": "Real sentence."},
            ]}), encoding="utf-8")
            output, dropped, kept, _ = convert_directory(temp_dir)
        self.assertEqual((dropped, kept), (1, 0))
        self.assertNotIn("Thank you", output)
        self.assertIn("Real sentence", output)

    def test_short_reply_is_not_merged_into_next_turn(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "Geoff.json").write_text(json.dumps({"segments": [
                {"start": 1.0, "end": 1.4, "text": "Yeah."},
                {"start": 6.0, "end": 9.0, "text": "So the next topic is backups."},
            ]}), encoding="utf-8")
            output, _, _, _ = convert_directory(temp_dir)
        self.assertEqual(
            [line for line in output.splitlines() if line.startswith("**")],
            ["**Geoff**: Yeah.", "**Geoff**: So the next topic is backups."])

    def test_short_opener_rejoins_after_brief_pause(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "Geoff.json").write_text(json.dumps({"segments": [
                {"start": 1.0, "end": 1.8, "text": "Yeah, exactly."},
                {"start": 3.8, "end": 6.0, "text": "And the backup job failed."},
            ]}), encoding="utf-8")
            output, _, _, _ = convert_directory(temp_dir)
        self.assertEqual(
            [line for line in output.splitlines() if line.startswith("**")],
            ["**Geoff**: Yeah, exactly. And the backup job failed."])

    def test_ongoing_speech_from_before_the_turn_is_not_an_interruption(self):
        def track(*words):
            return json.dumps({"segments": [{
                "start": words[0][0], "end": words[-1][0] + 0.3,
                "text": " ".join(w for _, w in words),
                "words": [{"start": s, "end": s + 0.3, "word": w} for s, w in words],
            }]})

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            # Geoff is mid-sentence when Adam starts; Adam's two sentences stay one turn.
            (root / "Geoff.json").write_text(
                track((0.0, "So"), (0.5, "anyway"), (1.2, "the"), (2.0, "thing.")), encoding="utf-8")
            (root / "Adam.json").write_text(
                track((1.0, "Right."), (1.5, "Totally"), (2.2, "agree.")), encoding="utf-8")
            output, _, _, _ = convert_directory(temp_dir)
        self.assertIn("**Adam**: Right. Totally agree.", output)

    def test_overlapping_speech_keeps_sentences_whole(self):
        def track(*words):
            return json.dumps({"segments": [{
                "start": words[0][0], "end": words[-1][0] + 0.3,
                "text": " ".join(w for _, w in words),
                "words": [{"start": s, "end": s + 0.3, "word": w} for s, w in words],
            }]})

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Adam.json").write_text(
                track((1.0, "The"), (1.4, "abuse"), (2.2, "was"), (2.6, "bad."), (3.0, "Really.")),
                encoding="utf-8")
            (root / "Geoff.json").write_text(
                track((1.7, "I"), (2.4, "know.")), encoding="utf-8")
            output, _, _, _ = convert_directory(temp_dir)
        self.assertEqual(
            [line for line in output.splitlines() if line.startswith("**")],
            ["**Adam**: The abuse was bad.", "**Geoff**: I know.", "**Adam**: Really."])

    def test_sentence_end_inside_closing_quote_splits_on_overlap(self):
        def track(*words):
            return json.dumps({"segments": [{
                "start": words[0][0], "end": words[-1][0] + 0.3,
                "text": " ".join(w for _, w in words),
                "words": [{"start": s, "end": s + 0.3, "word": w} for s, w in words],
            }]})

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Adam.json").write_text(
                track((1.0, "He"), (1.4, "said"), (2.2, "\u201cbroken.\u201d"), (3.0, "Really.")),
                encoding="utf-8")
            (root / "Geoff.json").write_text(track((1.7, "Oh"), (2.4, "no.")), encoding="utf-8")
            output, _, _, _ = convert_directory(temp_dir)
        self.assertEqual(
            [line for line in output.splitlines() if line.startswith("**")],
            ["**Adam**: He said \u201cbroken.\u201d", "**Geoff**: Oh no.", "**Adam**: Really."])

    def test_unaligned_word_keeps_its_place(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "Adam.json").write_text(json.dumps({"segments": [{
                "start": 10.0, "end": 12.0, "text": "There were 6 buttons.",
                "words": [
                    {"word": "There", "start": 10.0, "end": 10.3},
                    {"word": "were", "start": 10.4, "end": 10.6},
                    {"word": "6"},
                    {"word": "buttons.", "start": 11.2, "end": 11.8},
                ],
            }]}), encoding="utf-8")
            output, _, _, _ = convert_directory(temp_dir)
        self.assertIn("**Adam**: There were 6 buttons.", output)

    def test_empty_track_response_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            (Path(temp_dir) / "Alex.json").write_text("{\"segments\": []}", encoding="utf-8")
            with self.assertRaises(ValueError):
                convert_directory(temp_dir)


if __name__ == "__main__":
    unittest.main()
