"""Offline CPU transcription and conservative speaker attribution."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import stat
import wave
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace

SAMPLE_RATE = 16_000
GIGAAM_MIN_SAMPLES = 320
GIGAAM_SHORT_LIMIT = 30.0
GIGAAM_REQUIRED_FILES = (
    "config.json",
    "modeling_gigaam.py",
    "model.safetensors",
    "e2e_tokenizer.model",
    "raw_tokenizer.model",
    "vad.safetensors",
    "vad_config.json",
)
GIGAAM_PINNED_SHA256 = {
    "config.json": "05bc09964ee47e29c1e926ef01d70978e3d686d102f1ca0324067bead88682ca",
    "modeling_gigaam.py": "dc0b2b56e98c55dddcce2ec6400ea8df3958883a700c153a869577bcf4f52db8",
    "vad_config.json": "a2668614c2e0f8385115b6676c10c4cc02eb105bec4b4982582c56838c4b1141",
}
_EPS = 1e-9
_TAIL_PAD_TOL = 0.15
_WORD_SEG_TOL = 0.05


def _check_interval(start: float, end: float) -> None:
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
        raise ValueError(f"invalid interval: {start!r} to {end!r}")


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str
    probability: float | None = None

    def __post_init__(self) -> None:
        _check_interval(self.start, self.end)
        if self.probability is not None and not 0 <= self.probability <= 1:
            raise ValueError("invalid ASR word probability")


@dataclass(frozen=True)
class Turn:
    start: float
    end: float
    speaker: int

    def __post_init__(self) -> None:
        _check_interval(self.start, self.end)
        if self.start == self.end or self.speaker < 0:
            raise ValueError("speaker turn must have positive duration and a nonnegative speaker ID")


@dataclass(frozen=True)
class Candidate:
    speaker: int
    coverage: float


@dataclass(frozen=True)
class Attribution:
    word: Word
    status: str
    speaker: int | None = None
    candidates: tuple[Candidate, ...] = ()


def _union_length(intervals: list[tuple[float, float]]) -> float:
    length = right = 0.0
    for start, end in sorted(intervals):
        if end > right:
            length += end - max(start, right)
            right = end
    return length


def attribute(
    words: Sequence[Word], turns: Sequence[Turn], *,
    min_coverage: float = 0.60, min_margin: float = 0.20,
) -> list[Attribution]:
    """Assign only when coverage and separation are strong; retain all candidates."""
    if not (0 < min_coverage <= 1 and 0 < min_margin <= 1):
        raise ValueError("min_coverage and min_margin must be in (0, 1]")
    ordered_turns = sorted(turns, key=lambda t: t.start)
    active: list[Turn] = []
    cursor = 0
    indexed_rows = []
    for index, word in sorted(enumerate(words), key=lambda pair: pair[1].start):
        duration = word.end - word.start
        if duration == 0:
            indexed_rows.append((index, Attribution(word, "no_timing")))
            continue
        while cursor < len(ordered_turns) and ordered_turns[cursor].start < word.end:
            active.append(ordered_turns[cursor])
            cursor += 1
        active = [t for t in active if t.end > word.start]
        intersections: dict[int, list[tuple[float, float]]] = {}
        for turn in active:
            if turn.start < word.end:
                intersections.setdefault(turn.speaker, []).append(
                    (max(word.start, turn.start), min(word.end, turn.end))
                )
        lengths = [(speaker, _union_length(spans)) for speaker, spans in intersections.items()]
        lengths.sort(key=lambda pair: (-pair[1], pair[0]))
        candidates = tuple(Candidate(s, min(1.0, length / duration)) for s, length in lengths)
        chosen = None
        if not candidates:
            status = "no_speaker"
        elif len(candidates) > 1 and sum(length for _, length in lengths) > _union_length(
            [span for spans in intersections.values() for span in spans]
        ) + _EPS:
            status = "overlap"
        elif len(candidates) > 1 and candidates[0].coverage - candidates[1].coverage + _EPS < min_margin:
            status = "ambiguous"
        elif candidates[0].coverage + _EPS < min_coverage:
            status = "low_coverage"
        else:
            status = "assigned"
            chosen = candidates[0].speaker
        indexed_rows.append((index, Attribution(word, status, chosen, candidates)))
    return [row for _, row in sorted(indexed_rows)]


def _file(path: str | Path) -> Path:
    path = Path(path).expanduser().resolve()
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"expected a nonempty local file: {path}")
    return path


def _check_no_symlink_ancestors(path: str | Path) -> Path:
    raw = os.path.expanduser(str(path))
    if not raw or any(ch in raw for ch in ("\n", "\r", "\x00")) or ".." in Path(raw).parts:
        raise ValueError(f"invalid model path: {path!r}")
    abs_path = Path(os.path.abspath(raw))
    cur = Path("/")
    for idx, part in enumerate(abs_path.parts):
        if idx > 0:
            cur = cur / part
        if not cur.exists() and not cur.is_symlink():
            raise ValueError(f"model path does not exist: {cur}")
        st = cur.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"symlink not allowed in model path: {cur}")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"expected directory in model path: {cur}")
    return abs_path


def _verify_gigaam_model_dir(raw_model_dir: str | Path) -> Path:
    model = _check_no_symlink_ancestors(raw_model_dir)
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)
    dir_fd = os.open(model, os.O_RDONLY | o_dir | o_nofollow | o_cloexec)
    try:
        st = os.fstat(dir_fd)
        uid = os.getuid()
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"GigaAM model path is not a directory: {model}")
        if st.st_uid != uid:
            raise ValueError(f"GigaAM model directory must be owned by current user: {model}")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise ValueError(
                f"GigaAM model directory permissions must be owner-only (0700/0500), got {oct(stat.S_IMODE(st.st_mode))}: {model}"
            )
        for entry in os.listdir(dir_fd):
            if entry.endswith(".py") and entry != "modeling_gigaam.py":
                raise ValueError(f"unexpected Python file in GigaAM model directory: {entry}")
        for name in GIGAAM_REQUIRED_FILES:
            try:
                ffd = os.open(name, os.O_RDONLY | o_nofollow | o_cloexec, dir_fd=dir_fd)
            except FileNotFoundError:
                raise ValueError(f"expected a nonempty local file: {model / name}") from None
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ValueError(f"symlink not allowed for GigaAM model file: {model / name}") from exc
                raise
            try:
                fst = os.fstat(ffd)
                if not stat.S_ISREG(fst.st_mode) or fst.st_size == 0:
                    raise ValueError(f"expected a nonempty local file: {model / name}")
                if fst.st_uid != uid or (stat.S_IMODE(fst.st_mode) & 0o022):
                    raise ValueError(f"GigaAM model file permissions/owner untrusted: {model / name}")
                expected_sha = GIGAAM_PINNED_SHA256.get(name)
                if expected_sha is not None:
                    digest = hashlib.sha256()
                    with os.fdopen(os.dup(ffd), "rb") as fh:
                        while chunk := fh.read(1024 * 1024):
                            digest.update(chunk)
                    if digest.hexdigest() != expected_sha:
                        raise ValueError(f"SHA-256 mismatch for GigaAM file {name}: {model / name}")
            finally:
                os.close(ffd)
    finally:
        os.close(dir_fd)
    return model


def _read_wav(path: str | Path):
    with wave.open(str(_file(path)), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (
            1, 2, SAMPLE_RATE, "NONE"
        ):
            raise ValueError("audio must be mono 16 kHz WAV with signed 16-bit PCM")
        frames = wav.getnframes()
        data = wav.readframes(frames)
    if not frames or len(data) != 2 * frames:
        raise ValueError("WAV is empty or truncated")
    import numpy as np

    return np.frombuffer(data, dtype="<i2").astype(np.float32) * np.float32(1 / 32768)


def _recognize(samples, path: Path, threads: int, language: str | None):
    from faster_whisper import WhisperModel

    model = WhisperModel(str(path), device="cpu", compute_type="int8", cpu_threads=threads,
                         local_files_only=True)
    segments, info = model.transcribe(samples, language=language, word_timestamps=True,
                                      vad_filter=False)
    metadata, words = [], []
    for segment in segments:
        start, end = float(segment.start), float(segment.end)
        _check_interval(start, end)
        begin = len(words)
        for w in segment.words or ():
            words.append(Word(float(w.start), float(w.end), w.word,
                              None if w.probability is None else float(w.probability)))
        metadata.append((start, end, segment.text, begin, len(words)))
    return info, metadata, words


def _recognize_gigaam(
    audio_path: Path,
    duration: float,
    path: Path,
    threads: int,
    language: str | None,
    longform: bool,
):
    try:
        import torch
        from transformers import AutoModel
    except ImportError as exc:
        raise RuntimeError("torch and transformers are required for GigaAM; see README.md") from exc

    torch.set_num_threads(threads)
    model = AutoModel.from_pretrained(
        str(path),
        trust_remote_code=True,
        local_files_only=True,
        device="cpu",
    )
    model.eval()
    metadata, words = [], []
    use_longform = longform or duration > GIGAAM_SHORT_LIMIT
    if use_longform:
        raw = model.transcribe_longform(str(audio_path), word_timestamps=True)
        head = raw["e2e"] if isinstance(raw, dict) else raw
        for seg in head.segments:
            start, end = float(seg.start), float(seg.end)
            _check_interval(start, end)
            begin = len(words)
            for w in seg.words or ():
                words.append(Word(float(w.start), float(w.end), w.text, None))
            metadata.append((start, end, seg.text, begin, len(words)))
    else:
        raw = model.transcribe(str(audio_path), word_timestamps=True)
        head = raw["e2e"] if isinstance(raw, dict) else raw
        begin = len(words)
        for w in head.words or ():
            words.append(Word(float(w.start), float(w.end), w.text, None))
        if head.text or words:
            seg_start = words[0].start if words else 0.0
            seg_end = words[-1].end if words else duration
            _check_interval(seg_start, seg_end)
            metadata.append((seg_start, seg_end, head.text, begin, len(words)))
    info = SimpleNamespace(language=language or "ru", language_probability=None)
    return info, metadata, words


def _validate_timeline(
    segments: Sequence[tuple[float, float, str, int, int]],
    words: Sequence[Word],
    turns: Sequence[Turn],
    duration: float,
) -> tuple[list[tuple[float, float, str, int, int]], list[Word], list[Turn], list[str]]:
    """Enforce finite, ordered, in-bounds intervals; clamp minor backend tail padding."""
    warnings: list[str] = []
    clamped_segments = 0
    clamped_words = 0
    clamped_turns = 0
    dropped_turns = 0
    validated_segments: list[tuple[float, float, str, int, int]] = []
    validated_words: list[Word] = []
    prev_seg_start = 0.0

    for seg_start, seg_end, text, begin, stop in segments:
        _check_interval(seg_start, seg_end)
        if seg_start + _EPS < prev_seg_start:
            raise ValueError(f"segment chronology reversed: {seg_start} < {prev_seg_start}")
        prev_seg_start = seg_start
        if seg_start > duration + _EPS or seg_end > duration + _TAIL_PAD_TOL + _EPS:
            raise ValueError(f"segment interval {seg_start}..{seg_end} exceeds audio duration {duration:.3f}s")
        if seg_end > duration:
            seg_end = duration
            clamped_segments += 1
        new_begin = len(validated_words)
        for w in words[begin:stop]:
            ws, we = w.start, w.end
            if ws > duration + _EPS or we > duration + _TAIL_PAD_TOL + _EPS:
                raise ValueError(f"word interval {ws}..{we} exceeds audio duration {duration:.3f}s")
            if we > duration:
                we = duration
                clamped_words += 1
            if ws < seg_start - _WORD_SEG_TOL - _EPS or we > seg_end + _WORD_SEG_TOL + _EPS:
                raise ValueError(f"word interval {ws}..{we} falls outside segment {seg_start}..{seg_end}")
            validated_words.append(Word(ws, we, w.text, w.probability) if we != w.end else w)
        validated_segments.append((seg_start, seg_end, text, new_begin, len(validated_words)))

    validated_turns: list[Turn] = []
    for t in turns:
        if t.start > duration + _TAIL_PAD_TOL + _EPS or t.end > duration + _TAIL_PAD_TOL + _EPS:
            raise ValueError(f"speaker turn {t.start}..{t.end} exceeds audio duration {duration:.3f}s")
        if t.start >= duration - _EPS:
            dropped_turns += 1
            continue
        if t.end > duration:
            validated_turns.append(Turn(t.start, duration, t.speaker))
            clamped_turns += 1
        else:
            validated_turns.append(t)

    if clamped_segments:
        warnings.append(f"clamped {clamped_segments} segment(s) exceeding audio duration by <= {_TAIL_PAD_TOL:.2f}s")
    if clamped_words:
        warnings.append(f"clamped {clamped_words} word(s) exceeding audio duration by <= {_TAIL_PAD_TOL:.2f}s")
    if clamped_turns:
        warnings.append(f"clamped {clamped_turns} speaker turn(s) exceeding audio duration by <= {_TAIL_PAD_TOL:.2f}s")
    if dropped_turns:
        warnings.append(f"dropped {dropped_turns} trailing speaker turn(s) starting at/after audio duration")
    return validated_segments, validated_words, validated_turns, warnings


def _diarize(sherpa, samples, segmentation: Path, embedding: Path, threads: int,
             num_speakers: int | None, cluster_threshold: float) -> list[Turn]:
    config = sherpa.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(segmentation)),
            provider="cpu", num_threads=threads,
        ),
        embedding=sherpa.SpeakerEmbeddingExtractorConfig(
            model=str(embedding), provider="cpu", num_threads=threads,
        ),
        clustering=sherpa.FastClusteringConfig(
            num_clusters=-1 if num_speakers is None else num_speakers, threshold=cluster_threshold,
        ),
        min_duration_on=0.3, min_duration_off=0.5,
    )
    if not config.validate():
        raise ValueError("sherpa-onnx rejected the diarization configuration")
    backend = sherpa.OfflineSpeakerDiarization(config)
    if backend.sample_rate != SAMPLE_RATE:
        raise ValueError(f"diarization model expects {backend.sample_rate} Hz, not {SAMPLE_RATE} Hz")
    return [Turn(float(r.start), float(r.end), int(r.speaker))
            for r in backend.process(samples).sort_by_start_time()]


def run(
    audio: str | Path,
    whisper_model: str | Path | None = None,
    *,
    engine: str | None = None,
    model_dir: str | Path | None = None,
    segmentation_model: str | Path | None = None,
    embedding_model: str | Path | None = None,
    language: str | None = None,
    threads: int = 2,
    num_speakers: int | None = None,
    cluster_threshold: float = 0.5,
    longform: bool = False,
) -> dict:
    """Return JSON-ready transcription for a local WAV; omit both ONNX files for ASR only."""
    if (segmentation_model is None) != (embedding_model is None):
        raise ValueError("provide both diarization models or neither")
    if threads < 1 or (num_speakers is not None and num_speakers < 1):
        raise ValueError("threads and known speaker count must be positive integers")
    if not 0 < cluster_threshold <= 1:
        raise ValueError("cluster threshold must be in (0, 1]")
    if engine is None:
        engine = "whisper" if (model_dir is None and whisper_model is not None) else "gigaam"
    if engine not in ("gigaam", "whisper"):
        raise ValueError(f"unsupported ASR engine: {engine!r}")
    if engine == "whisper":
        raw_model = model_dir if model_dir is not None else whisper_model
        if raw_model is None:
            raise ValueError("provide whisper_model or model_dir for engine='whisper'")
        model = Path(raw_model).expanduser().resolve()
        # A local directory alone is insufficient: WhisperModel can fetch a missing tokenizer.
        for name in ("config.json", "model.bin", "tokenizer.json"):
            _file(model / name)
        if not any(p.is_file() and p.stat().st_size for p in
                   (model / "vocabulary.txt", model / "vocabulary.json")):
            raise ValueError(f"expected local vocabulary.txt or vocabulary.json in {model}")
    else:
        if model_dir is None and whisper_model is not None:
            raise ValueError("use model_dir for engine='gigaam' or set engine='whisper'")
        if model_dir is None:
            raise ValueError("provide model_dir for engine='gigaam'")
        model = _verify_gigaam_model_dir(model_dir)
    diar_models = None
    if segmentation_model is not None and embedding_model is not None:
        diar_models = (_file(segmentation_model), _file(embedding_model))
    audio_path = _file(audio)
    samples = _read_wav(audio_path)
    duration = len(samples) / SAMPLE_RATE
    if engine == "gigaam" and len(samples) < GIGAAM_MIN_SAMPLES:
        raise ValueError(
            f"audio is too short for GigaAM ({len(samples)} samples / {duration * 1000:.1f} ms; "
            f"minimum {GIGAAM_MIN_SAMPLES} samples / {GIGAAM_MIN_SAMPLES / SAMPLE_RATE * 1000:.0f} ms)"
        )
    if diar_models is not None:
        # Fail early if the requested engine is missing; never silently fall back to ASR-only.
        try:
            import sherpa_onnx as sherpa
        except ImportError as exc:
            raise RuntimeError("sherpa-onnx is required for diarization; see README.md") from exc
    if not samples.any():
        return {
            "schema_version": 1,
            "engine": engine,
            "duration": duration,
            "language": language or ("ru" if engine == "gigaam" else None),
            "language_probability": None,
            "diarization_status": "not_requested" if diar_models is None else "completed",
            "timing_status": "complete",
            "segments_without_word_timestamps": [],
            "warnings": ["digital silence detected (all PCM samples are zero); skipped ASR/diarization"],
            "speaker_turns": [],
            "segments": [],
        }

    if engine == "gigaam":
        info, segments, words = _recognize_gigaam(audio_path, duration, model, threads, language, longform)
    else:
        info, segments, words = _recognize(samples, model, threads, language)
    turns = []
    if diar_models is not None:
        turns = _diarize(sherpa, samples, *diar_models, threads, num_speakers, cluster_threshold)
    segments, words, turns, warnings = _validate_timeline(segments, words, turns, duration)
    if diar_models is None:
        attribution = [Attribution(w, "not_requested") for w in words]
    else:
        attribution = attribute(words, turns)

    missing_word_segments = [
        idx for idx, (_, _, text, begin, stop) in enumerate(segments)
        if text.strip() and not any(w.end > w.start for w in words[begin:stop])
    ]
    timing_status = "partial" if missing_word_segments else "complete"
    if missing_word_segments:
        warnings.append(f"segments without word timestamps: {missing_word_segments}")

    def word_record(row: Attribution) -> dict:
        return {**asdict(row.word), "speaker": row.speaker, "status": row.status,
                "candidates": [asdict(c) for c in row.candidates]}

    return {
        "schema_version": 1,
        "engine": engine,
        "duration": duration,
        "language": info.language,
        "language_probability": None if info.language_probability is None else float(info.language_probability),
        "diarization_status": "not_requested" if diar_models is None else "completed",
        "timing_status": timing_status,
        "segments_without_word_timestamps": missing_word_segments,
        "warnings": warnings,
        "speaker_turns": [asdict(t) for t in turns],
        "segments": [{"start": start, "end": end, "text": text,
                      "words": [word_record(w) for w in attribution[begin:stop]]}
                     for start, end, text, begin, stop in segments],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, help="local mono 16 kHz signed-16-bit PCM WAV")
    parser.add_argument("--engine", choices=("gigaam", "whisper"), default=None,
                        help="ASR engine: gigaam (default) or whisper (fallback)")
    parser.add_argument("--model-dir", type=Path, help="local ASR model directory (GigaAM-v4 by default)")
    parser.add_argument("--whisper-model", type=Path,
                        help="local CTranslate2 Whisper directory (fallback for --engine whisper)")
    parser.add_argument("--segmentation-model", type=Path, help="local pyannote segmentation ONNX")
    parser.add_argument("--embedding-model", type=Path, help="local speaker embedding ONNX")
    parser.add_argument("--transcribe-only", action="store_true", help="skip diarization explicitly")
    parser.add_argument("--longform", action="store_true",
                        help="force GigaAM VAD longform mode even for audio <= 30 s")
    parser.add_argument("--language", help="ASR language code (Whisper auto-detects; GigaAM defaults to ru)")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--num-speakers", type=int, help="known speaker count; default: automatic")
    parser.add_argument("--cluster-threshold", type=float, default=0.5)
    args = parser.parse_args(argv)
    engine = (
        "whisper"
        if args.engine is None and args.whisper_model is not None and args.model_dir is None
        else (args.engine or "gigaam")
    )
    if engine == "gigaam":
        if args.whisper_model is not None:
            parser.error("--whisper-model cannot be used with --engine gigaam; pass --model-dir or --engine whisper")
        if args.model_dir is None:
            parser.error("provide --model-dir for GigaAM-v4, or pass --engine whisper --whisper-model ...")
    elif args.whisper_model is None and args.model_dir is None:
        parser.error("provide --whisper-model (or --model-dir) for --engine whisper")
    if args.transcribe_only:
        if any(x is not None for x in (args.segmentation_model, args.embedding_model, args.num_speakers)):
            parser.error("--transcribe-only cannot be combined with diarization models or --num-speakers")
    elif args.segmentation_model is None or args.embedding_model is None:
        parser.error("provide both diarization models, or explicitly pass --transcribe-only")
    try:
        result = run(args.audio, args.whisper_model, engine=engine, model_dir=args.model_dir,
                     segmentation_model=args.segmentation_model, embedding_model=args.embedding_model,
                     language=args.language, threads=args.threads, num_speakers=args.num_speakers,
                     cluster_threshold=args.cluster_threshold, longform=args.longform)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ImportError, ValueError, OSError, EOFError, wave.Error, RuntimeError) as exc:
        parser.exit(1, f"speech: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
