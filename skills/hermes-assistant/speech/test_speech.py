import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import speech


class AttributionTests(unittest.TestCase):
    def test_overlap_is_not_forced_even_with_a_dominant_speaker(self):
        words = [speech.Word(0, 1, " first", .9), speech.Word(1, 2, " second!")]
        result = speech.attribute(words, [speech.Turn(0, 2, 0), speech.Turn(.2, .6, 1)])
        self.assertEqual([w.word.text for w in result], [" first", " second!"])
        self.assertEqual(result[0].status, "overlap")
        self.assertIsNone(result[0].speaker)
        self.assertEqual([c.speaker for c in result[0].candidates], [0, 1])
        self.assertAlmostEqual(result[0].candidates[1].coverage, .4)
        self.assertEqual((result[1].status, result[1].speaker), ("assigned", 0))

    def test_boundary_tie_and_weak_coverage_remain_unknown(self):
        result = speech.attribute(
            [speech.Word(0, 2, " tie"), speech.Word(3, 5, " weak"),
             speech.Word(6, 6, "!"), speech.Word(8, 9, " missing")],
            [speech.Turn(0, 1, 1), speech.Turn(1, 2, 2),
             speech.Turn(3, 3.4, 7), speech.Turn(3.1, 3.5, 7)],
        )
        self.assertEqual([w.status for w in result],
                         ["ambiguous", "low_coverage", "no_timing", "no_speaker"])
        self.assertTrue(all(w.speaker is None for w in result))
        self.assertAlmostEqual(result[1].candidates[0].coverage, .25)

    def test_out_of_order_words_keep_asr_order(self):
        words = [speech.Word(4, 5, " later"), speech.Word(0, 1, " early")]
        rows = speech.attribute(words, [speech.Turn(4, 6, 4), speech.Turn(0, 2, 3)])
        self.assertEqual([(r.word.text, r.speaker) for r in rows], [(" later", 4), (" early", 3)])

    def test_invalid_intervals_fail(self):
        for start, end in [(2, 1), (-1, 1), (0, float("nan"))]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                speech.Word(start, end, "bad")
        with self.assertRaises(ValueError):
            speech.Turn(1, 1, 0)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.wav = self.root / "fixture.wav"
        with wave.open(str(self.wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(struct.pack("<hh", -32768, 16384) * 16000)
        self.model = self.root / "asr"
        self.model.mkdir()
        for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
            (self.model / name).write_bytes(b"mock")
        self.seg = self.root / "seg.onnx"
        self.emb = self.root / "emb.onnx"
        for path in (self.seg, self.emb):
            path.write_bytes(b"mock")

    def test_full_cli_through_apis_with_synthetic_wav(self):
        # The real pipeline runs; only the native inference boundaries are doubled.
        import numpy as np

        def transcribe(audio, *, language, word_timestamps, vad_filter):
            self.assertEqual((language, word_timestamps, vad_filter), ("en", True, False))
            self.assertEqual((audio.dtype, audio.shape), (np.float32, (32000,)))
            self.assertEqual(audio[:2].tolist(), [-1.0, .5])
            segment = NS(start=0.0, end=2.0, text=" One, two. tail", words=[
                NS(start=0.0, end=.5, word=" One,", probability=.9),
                NS(start=.5, end=1.0, word=" two.", probability=.8),
                NS(start=1.5, end=2.0, word=" tail", probability=.7),
            ])
            self.samples = audio
            return iter([segment]), NS(language="en", language_probability=1.0)

        def whisper(path, *, device, compute_type, cpu_threads, local_files_only):
            self.assertEqual((path, device, compute_type, cpu_threads, local_files_only),
                             (str(self.model), "cpu", "int8", 2, True))
            return NS(transcribe=transcribe)

        def segmentation(*, pyannote, provider, num_threads):
            self.assertEqual((pyannote.model, provider, num_threads), (str(self.seg), "cpu", 2))
            return NS()

        def embedding(*, model, provider, num_threads):
            self.assertEqual((model, provider, num_threads), (str(self.emb), "cpu", 2))
            return NS()

        def clustering(*, num_clusters, threshold):
            self.assertEqual((num_clusters, threshold), (2, .5))
            return NS()

        def diarization(config):
            self.assertTrue(config.checked)

            def process(samples):
                self.assertIs(samples, self.samples)
                return NS(sort_by_start_time=lambda: [NS(start=0, end=1.1, speaker=0),
                                                     NS(start=.7, end=1.2, speaker=1)])

            return NS(sample_rate=16000, process=process)

        def make_config(*, segmentation, embedding, clustering, min_duration_on, min_duration_off):
            self.assertEqual((min_duration_on, min_duration_off), (.3, .5))
            config = NS(checked=False)

            def validate():
                config.checked = True
                return True

            config.validate = validate
            return config

        fake = NS(OfflineSpeakerSegmentationPyannoteModelConfig=lambda *, model: NS(model=model),
                  OfflineSpeakerSegmentationModelConfig=segmentation,
                  SpeakerEmbeddingExtractorConfig=embedding, FastClusteringConfig=clustering,
                  OfflineSpeakerDiarizationConfig=make_config, OfflineSpeakerDiarization=diarization)
        stdout = io.StringIO()
        with patch.dict(sys.modules, {"faster_whisper": NS(WhisperModel=whisper), "sherpa_onnx": fake}):
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(speech.main([str(self.wav), "--whisper-model", str(self.model),
                    "--segmentation-model", str(self.seg), "--embedding-model", str(self.emb),
                    "--language", "en", "--threads", "2", "--num-speakers", "2"]), 0)
        output = json.loads(stdout.getvalue())
        self.assertEqual(output["diarization_status"], "completed")
        self.assertEqual(output["language"], "en")
        self.assertEqual(output["duration"], 2)
        self.assertEqual(len(output["speaker_turns"]), 2)
        rows = output["segments"][0]["words"]
        self.assertEqual([w["text"] for w in rows], [" One,", " two.", " tail"])
        self.assertEqual([w["status"] for w in rows], ["assigned", "overlap", "no_speaker"])
        self.assertEqual([w["speaker"] for w in rows], [0, None, None])

    def test_missing_tokenizer_does_not_construct_whisper(self):
        (self.model / "tokenizer.json").unlink()
        with patch.dict(sys.modules, {"faster_whisper": None}):
            with self.assertRaisesRegex(ValueError, "tokenizer.json"):
                speech.run(self.wav, self.model)

    def test_model_pair_is_required_together(self):
        with self.assertRaisesRegex(ValueError, "both diarization models"):
            speech.run(self.wav, self.model, segmentation_model=self.seg)

    def test_missing_diarization_backend_never_falls_back(self):
        with patch.dict(sys.modules, {"faster_whisper": None, "sherpa_onnx": None}):
            with self.assertRaisesRegex(RuntimeError, "sherpa-onnx is required"):
                speech.run(self.wav, self.model, segmentation_model=self.seg, embedding_model=self.emb)

    def test_non_conforming_wav_errors_without_using_a_model(self):
        with wave.open(str(self.wav), "wb") as out:
            out.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(b"\0" * 4)
        with patch.dict(sys.modules, {"faster_whisper": None}):
            with self.assertRaisesRegex(ValueError, "mono 16 kHz"):
                speech.run(self.wav, self.model)


class NativeIntegrationTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("SPEECH_NATIVE_FIXTURES"), "requires provisioned native engines and fixtures")
    def test_official_four_speaker_fixture(self):
        root = Path(os.environ["SPEECH_NATIVE_FIXTURES"])
        result = speech.run(
            root / "0-four-speakers-zh.wav", root / "whisper-small",
            segmentation_model=root / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx",
            embedding_model=root / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx",
            num_speakers=4, language="zh",
        )
        self.assertEqual(result["diarization_status"], "completed")
        turns = result["speaker_turns"]
        labels = {t["speaker"] for t in turns}
        self.assertGreaterEqual(len(labels), 2)
        # Allow small model frame-boundary rounding at the very end.
        self.assertTrue(all(0 <= t["start"] < t["end"] <= result["duration"] + .1 for t in turns))
        words = [w for segment in result["segments"] for w in segment["words"]]
        self.assertTrue(any(w["end"] > w["start"] for w in words))
        self.assertTrue(any(w["status"] == "assigned" and w["speaker"] in labels for w in words))
