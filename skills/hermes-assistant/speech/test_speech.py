import contextlib
import hashlib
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


class GigaAMTests(unittest.TestCase):
    def setUp(self):
        import numpy as np  # Keep C extension in sys.modules across patch.dict snapshots.
        self._np = np
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.wav = self.root / "fixture.wav"
        with wave.open(str(self.wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(struct.pack("<hh", -32768, 16384) * 16000)
        self.gigaam = self.root / "gigaam-v4"
        self.gigaam.mkdir(mode=0o700)
        os.chmod(self.gigaam, 0o700)
        for name in speech.GIGAAM_REQUIRED_FILES:
            p = self.gigaam / name
            p.write_bytes(b"mock")
            os.chmod(p, 0o600)
        mock_hash = hashlib.sha256(b"mock").hexdigest()
        sha_patch = patch.dict(speech.GIGAAM_PINNED_SHA256, {k: mock_hash for k in speech.GIGAAM_PINNED_SHA256})
        sha_patch.start()
        self.addCleanup(sha_patch.stop)
        self.seg = self.root / "seg.onnx"
        self.emb = self.root / "emb.onnx"
        for path in (self.seg, self.emb):
            path.write_bytes(b"mock")

    def _fake_sherpa(self, turns):
        def make_config(*, segmentation, embedding, clustering, min_duration_on, min_duration_off):
            return NS(validate=lambda: True)

        return NS(
            OfflineSpeakerSegmentationPyannoteModelConfig=lambda *, model: NS(model=model),
            OfflineSpeakerSegmentationModelConfig=lambda *, pyannote, provider, num_threads: NS(),
            SpeakerEmbeddingExtractorConfig=lambda *, model, provider, num_threads: NS(),
            FastClusteringConfig=lambda *, num_clusters, threshold: NS(),
            OfflineSpeakerDiarizationConfig=make_config,
            OfflineSpeakerDiarization=lambda config: NS(
                sample_rate=16000,
                process=lambda samples: NS(sort_by_start_time=lambda: turns),
            ),
        )

    def test_gigaam_short_cli_with_diarization(self):
        calls = []

        class FakeModel:
            def eval(self):
                calls.append("eval")

            def transcribe(self, wav_file, *, word_timestamps):
                calls.append(("transcribe", wav_file, word_timestamps))
                return {
                    "e2e": NS(
                        text="Раз, два. хвост",
                        words=[
                            NS(text="Раз,", start=0.0, end=0.5),
                            NS(text="два.", start=0.5, end=1.0),
                            NS(text="хвост", start=1.5, end=2.0),
                        ],
                    ),
                    "raw": NS(text="раз два хвост", words=[]),
                }

            def transcribe_longform(self, wav_file, *, word_timestamps):
                raise AssertionError("short clip should not call transcribe_longform")

        def from_pretrained(path, *, trust_remote_code, local_files_only, device):
            self.assertEqual((path, trust_remote_code, local_files_only, device),
                             (str(self.gigaam), True, True, "cpu"))
            return FakeModel()

        fake_torch = NS(set_num_threads=lambda n: calls.append(("threads", n)))
        fake_transformers = NS(AutoModel=NS(from_pretrained=from_pretrained))
        fake_sherpa = self._fake_sherpa([NS(start=0, end=1.1, speaker=0), NS(start=.7, end=1.2, speaker=1)])
        stdout = io.StringIO()
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": fake_transformers, "sherpa_onnx": fake_sherpa}):
            with contextlib.redirect_stdout(stdout):
                rc = speech.main([
                    str(self.wav), "--model-dir", str(self.gigaam),
                    "--segmentation-model", str(self.seg), "--embedding-model", str(self.emb),
                    "--threads", "2", "--num-speakers", "2",
                ])
        self.assertEqual(rc, 0)
        output = json.loads(stdout.getvalue())
        self.assertEqual(output["engine"], "gigaam")
        self.assertEqual(output["language"], "ru")
        self.assertIsNone(output["language_probability"])
        self.assertEqual(output["diarization_status"], "completed")
        rows = output["segments"][0]["words"]
        self.assertEqual([w["text"] for w in rows], ["Раз,", "два.", "хвост"])
        self.assertEqual([w["status"] for w in rows], ["assigned", "overlap", "no_speaker"])
        self.assertEqual([w["speaker"] for w in rows], [0, None, None])
        self.assertIn(("threads", 2), calls)
        self.assertIn(("transcribe", str(self.wav), True), calls)

    def test_gigaam_longform_flag_and_multi_segment(self):
        class FakeModel:
            def eval(self):
                pass

            def transcribe(self, wav_file, *, word_timestamps):
                raise AssertionError("--longform should call transcribe_longform")

            def transcribe_longform(self, wav_file, *, word_timestamps):
                self.assertTrue(word_timestamps)
                return {
                    "e2e": NS(segments=[
                        NS(start=0.0, end=1.0, text="Привет!", words=[NS(text="Привет!", start=0.1, end=0.8)]),
                        NS(start=1.2, end=2.0, text="Пока.", words=[NS(text="Пока.", start=1.3, end=1.9)]),
                    ])
                }

        FakeModel.assertTrue = self.assertTrue
        fake_torch = NS(set_num_threads=lambda n: None)
        fake_transformers = NS(AutoModel=NS(from_pretrained=lambda *a, **kw: FakeModel()))
        fake_sherpa = self._fake_sherpa([NS(start=0.0, end=1.1, speaker=0), NS(start=1.2, end=2.0, speaker=1)])
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": fake_transformers, "sherpa_onnx": fake_sherpa}):
            output = speech.run(
                self.wav, model_dir=self.gigaam,
                segmentation_model=self.seg, embedding_model=self.emb,
                longform=True,
            )
        self.assertEqual(output["engine"], "gigaam")
        self.assertEqual(len(output["segments"]), 2)
        self.assertEqual(output["segments"][0]["words"][0]["speaker"], 0)
        self.assertEqual(output["segments"][1]["words"][0]["speaker"], 1)

    def test_gigaam_auto_longform_over_30s(self):
        long_wav = self.root / "long.wav"
        with wave.open(str(long_wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(struct.pack("<h", 1024) * (16000 * 31))
        called = []

        class FakeModel:
            def eval(self):
                pass

            def transcribe_longform(self, wav_file, *, word_timestamps):
                called.append(word_timestamps)
                return {"e2e": NS(segments=[NS(start=0.0, end=1.0, text="Текст.", words=[NS(text="Текст.", start=0.2, end=0.7)])])}

        fake_torch = NS(set_num_threads=lambda n: None)
        fake_transformers = NS(AutoModel=NS(from_pretrained=lambda *a, **kw: FakeModel()))
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": fake_transformers}):
            output = speech.run(long_wav, model_dir=self.gigaam)
        self.assertEqual(called, [True])
        self.assertEqual(output["diarization_status"], "not_requested")
        self.assertEqual(output["segments"][0]["words"][0]["status"], "not_requested")

    def test_gigaam_missing_weights_fails_before_importing_torch(self):
        (self.gigaam / "vad.safetensors").unlink()
        with patch.dict(sys.modules, {"torch": None, "transformers": None}):
            with self.assertRaisesRegex(ValueError, "vad.safetensors"):
                speech.run(self.wav, model_dir=self.gigaam)

    def test_gigaam_rejects_whisper_model_flag(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
            speech.main([str(self.wav), "--engine", "gigaam", "--whisper-model", str(self.gigaam), "--transcribe-only"])
        self.assertEqual(ctx.exception.code, 2)

    def test_gigaam_too_short_wav_errors_cleanly(self):
        short_wav = self.root / "short10ms.wav"
        with wave.open(str(short_wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(b"\0\0" * 160)
        with patch.dict(sys.modules, {"torch": None, "transformers": None}):
            with self.assertRaisesRegex(ValueError, "too short"):
                speech.run(short_wav, model_dir=self.gigaam)

    def test_gigaam_rejects_nan_and_negative_timestamps(self):
        class BadModel:
            def eval(self):
                pass

            def transcribe(self, wav_file, *, word_timestamps):
                return {"e2e": NS(text="плохо", words=[NS(text="плохо", start=float("nan"), end=-3.0)])}

        fake_torch = NS(set_num_threads=lambda n: None)
        fake_transformers = NS(AutoModel=NS(from_pretrained=lambda *a, **kw: BadModel()))
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": fake_transformers}):
            with self.assertRaisesRegex(ValueError, "invalid interval"):
                speech.run(self.wav, model_dir=self.gigaam)

    def test_text_without_word_timestamps_marks_partial(self):
        class PartialModel:
            def eval(self):
                pass

            def transcribe_longform(self, wav_file, *, word_timestamps):
                return {"e2e": NS(segments=[
                    NS(start=0.0, end=1.5, text="recognized but no timestamps", words=[]),
                ])}

        fake_torch = NS(set_num_threads=lambda n: None)
        fake_transformers = NS(AutoModel=NS(from_pretrained=lambda *a, **kw: PartialModel()))
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": fake_transformers}):
            out = speech.run(self.wav, model_dir=self.gigaam, longform=True)
        self.assertEqual(out["timing_status"], "partial")
        self.assertEqual(out["segments_without_word_timestamps"], [0])
        self.assertEqual(out["segments"][0]["text"], "recognized but no timestamps")
        self.assertTrue(out["warnings"])

    def test_digital_silence_skips_whisper_hallucination(self):
        silent_wav = self.root / "silence.wav"
        with wave.open(str(silent_wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(b"\0\0" * (16000 * 2))
        whisper_dir = self.root / "whisper"
        whisper_dir.mkdir()
        for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
            (whisper_dir / name).write_bytes(b"mock")

        def fail_whisper(*a, **kw):
            raise AssertionError("Whisper should not be invoked on exact digital silence")

        with patch.dict(sys.modules, {"faster_whisper": NS(WhisperModel=fail_whisper)}):
            out = speech.run(silent_wav, whisper_model=whisper_dir, engine="whisper")
        self.assertEqual(out["segments"], [])
        self.assertEqual(out["timing_status"], "complete")
        self.assertTrue(any("digital silence" in w for w in out["warnings"]))

    def test_timeline_validation_rejects_bounds_and_clamps_tail_padding(self):
        class BadBoundsModel:
            def __init__(self, segments):
                self._segments = segments

            def eval(self):
                pass

            def transcribe_longform(self, wav_file, *, word_timestamps):
                return {"e2e": NS(segments=self._segments)}

        fake_torch = NS(set_num_threads=lambda n: None)
        # 1. Word way beyond duration (998..999 on 2s WAV) rejected
        m_oob = BadBoundsModel([NS(start=0.0, end=2.0, text="hi", words=[NS(text="hi", start=998.0, end=999.0)])])
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": NS(AutoModel=NS(from_pretrained=lambda *a, **kw: m_oob))}):
            with self.assertRaisesRegex(ValueError, "exceeds audio duration"):
                speech.run(self.wav, model_dir=self.gigaam, longform=True)

        # 2. Backward segment chronology rejected
        m_rev = BadBoundsModel([
            NS(start=1.2, end=1.8, text="b", words=[NS(text="b", start=1.2, end=1.8)]),
            NS(start=0.2, end=0.8, text="a", words=[NS(text="a", start=0.2, end=0.8)]),
        ])
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": NS(AutoModel=NS(from_pretrained=lambda *a, **kw: m_rev))}):
            with self.assertRaisesRegex(ValueError, "chronology reversed"):
                speech.run(self.wav, model_dir=self.gigaam, longform=True)

        # 3. Word outside segment rejected
        m_outside = BadBoundsModel([
            NS(start=0.0, end=0.5, text="a", words=[NS(text="a", start=1.2, end=1.5)]),
        ])
        with patch.dict(sys.modules, {"torch": fake_torch, "transformers": NS(AutoModel=NS(from_pretrained=lambda *a, **kw: m_outside))}):
            with self.assertRaisesRegex(ValueError, "outside segment"):
                speech.run(self.wav, model_dir=self.gigaam, longform=True)

        # 4. Small tail-padding turn (2.06s on 2.0s WAV) is clamped with diagnostic warning
        m_ok = BadBoundsModel([
            NS(start=0.0, end=1.8, text="ok", words=[NS(text="ok", start=0.2, end=1.7)]),
        ])
        fake_sherpa = self._fake_sherpa([NS(start=0.0, end=2.06, speaker=0)])
        with patch.dict(sys.modules, {
            "torch": fake_torch,
            "transformers": NS(AutoModel=NS(from_pretrained=lambda *a, **kw: m_ok)),
            "sherpa_onnx": fake_sherpa,
        }):
            out = speech.run(
                self.wav, model_dir=self.gigaam,
                segmentation_model=self.seg, embedding_model=self.emb, longform=True,
            )
        self.assertEqual(out["speaker_turns"], [{"start": 0.0, "end": 2.0, "speaker": 0}])
        self.assertTrue(any("clamped" in w for w in out["warnings"]))


class GigaAMTrustBoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.wav = self.root / "fixture.wav"
        with wave.open(str(self.wav), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(struct.pack("<hh", -32768, 16384) * 16000)
        self.gigaam = self.root / "gigaam-v4"
        self.gigaam.mkdir(mode=0o700)
        os.chmod(self.gigaam, 0o700)
        for name in speech.GIGAAM_REQUIRED_FILES:
            p = self.gigaam / name
            p.write_bytes(b"tampered")
            os.chmod(p, 0o600)

    def test_tampered_modeling_code_rejected_before_transformers_import(self):
        with patch.dict(sys.modules, {"torch": None, "transformers": None}):
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                speech.run(self.wav, model_dir=self.gigaam)

    def test_extra_python_file_rejected(self):
        (self.gigaam / "evil.py").write_text("print('hi')\n", encoding="utf-8")
        with patch.dict(sys.modules, {"torch": None, "transformers": None}):
            with self.assertRaisesRegex(ValueError, "unexpected Python file"):
                speech.run(self.wav, model_dir=self.gigaam)

    def test_group_readable_dir_permissions_rejected(self):
        os.chmod(self.gigaam, 0o755)
        with patch.dict(sys.modules, {"torch": None, "transformers": None}):
            with self.assertRaisesRegex(ValueError, "owner-only"):
                speech.run(self.wav, model_dir=self.gigaam)

    def test_symlink_ancestor_rejected(self):
        sym_parent = self.root / "sym_parent"
        sym_parent.symlink_to(self.root)
        with patch.dict(sys.modules, {"torch": None, "transformers": None}):
            with self.assertRaisesRegex(ValueError, "symlink not allowed"):
                speech.run(self.wav, model_dir=sym_parent / "gigaam-v4")
