# Local CPU speech for Hermes

`speech.py` processes a local mono 16 kHz signed 16-bit PCM WAV. By default (`--engine gigaam`) it runs **GigaAM-v4** (`ai-sage/GigaAM-v4`, `rnnt` dual-head on CPU via `torch` + `transformers`) with `word_timestamps=True`, and optionally falls back to **faster-whisper** (`--engine whisper`, CPU INT8). Both ASR engines pair with **sherpa-onnx** (CPU) for anonymous speaker turns using the same audio timeline. It does not download models, accept media URLs, invoke cloud APIs, or write files. Use trusted local model assets. For release verification or sensitive workloads, also run with network egress disabled.

## Runtime and offline provisioning

Target Linux glibc x86-64 with CPython 3.11 in this distribution. The bundle's `requirements.lock` pins with SHA-256 hashes the engine and test dependencies (`torch==2.9.1+cpu`, `torchaudio==2.9.1+cpu` from `https://download.pytorch.org/whl/cpu`, `transformers<5`, `faster-whisper==1.2.1`, `sherpa-onnx==1.12.40`, `pillow`, `numpy`) and their transitive wheels. `requirements.txt` is only a resolver input, not the installation lock. Use the root README's bootstrap to provision a fresh environment from PyPI + PyTorch CPU index or a wheelhouse. No CUDA or network service is needed; system `ffmpeg` is required by `modeling_gigaam.py`'s audio loader and for format conversion.

## Model sources (separate local provisioning)

| Local path under `models/` | Official source and integrity | Licensing / release notes |
| --- | --- | --- |
| `gigaam-v4/` | [ai-sage/GigaAM-v4](https://huggingface.co/ai-sage/GigaAM-v4/tree/9fe3ebf50c9e0cce5eed60d546938632238b6a96) (revision `rnnt`, commit `9fe3ebf50c9e0cce5eed60d546938632238b6a96`). Keep `config.json` (`05bc09964ee47e29c1e926ef01d70978e3d686d102f1ca0324067bead88682ca`), `modeling_gigaam.py` (`dc0b2b56e98c55dddcce2ec6400ea8df3958883a700c153a869577bcf4f52db8`), `model.safetensors` (`2c38690c38edbd9dfc2190f1a2dacdcfbea2a692078457fc145a6034c031840a`), `e2e_tokenizer.model` (`f547bcb38e071694ef1ddb25d9d40c86b4ab88cd0b16ab9fd52f27dd52c48e39`), `raw_tokenizer.model` (`dcbe2598d1b374065091832970593a06065d498a43fbb1787de73e180d0556bc`), `vad.safetensors` (`fd8dfeba717992416d7f76689977c4ae9e9cc99737c1853ed625355b9f2bf692`), and `vad_config.json` (`a2668614c2e0f8385115b6676c10c4cc02eb105bec4b4982582c56838c4b1141`) together. | MIT license in upstream repo (`LICENSE` in Hugging Face repo). Uses `trust_remote_code=True` with `local_files_only=True` from the verified local directory. `transcribe()` has a 30 s limit; recordings > 30 s automatically use `transcribe_longform(word_timestamps=True)` with `vad.safetensors`. |
| `whisper-small/` *(optional fallback)* | [SYSTRAN CTranslate2 small snapshot](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120).[3] Keep `config.json`, `model.bin`, `tokenizer.json`, and `vocabulary.txt` together. `model.bin` SHA-256: `3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671`. | Model card declares MIT.[3] `tokenizer.json` is mandatory: faster-whisper can otherwise try a pretrained-tokenizer lookup even for a local model directory.[4] Install via `install.sh --with-whisper`. |
| `sherpa-onnx-pyannote-segmentation-3-0/model.onnx` | [sherpa-onnx release archive](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2), identified by its example.[5] Archive SHA-256: `24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488`; extracted `model.onnx`: `220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079`. | Public sherpa-onnx archive contains MIT license (CNRS); preserve it. The original Hugging Face checkpoint is gated despite its MIT declaration; the runtime uses the public ONNX, not that checkpoint.[5][6] |
| `3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx` | [sherpa-onnx release ONNX](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx), identified by its example.[5] SHA-256: `f1ee61be04000b50392a63442e5dd9feaea7e81dddd494d3647cf1c3d88a1498`. | Upstream collaborator confirms Apache-2.0 on the ModelScope `iic/speech_eres2net_base_sv_zh-cn_3dspeaker_16k` checkpoint, but does not confirm the provenance or notice set for this exact preconverted sherpa release binary.[7] |

No weights are included in the git repository. For GigaAM-v4, `speech.py` verifies at every run that the model path has no symlink ancestors, owner-only `0700`/`0500` directory permissions, no unexpected `.py` files, and pinned SHA-256 digests for `modeling_gigaam.py`, `config.json`, and `vad_config.json` before `AutoModel.from_pretrained(..., trust_remote_code=True)`. This CLI does **not** provide a built-in network or filesystem sandbox — isolate sensitive workloads externally (egress-deny, no credentials). Library licenses include MIT (`faster-whisper`, GigaAM modeling code) and Apache-2.0 (`sherpa-onnx`, `transformers`), alongside BSD/MIT dependencies in `requirements.lock`.

## Run and read results

If necessary, convert the first local audio track with FFmpeg, then run the module. The WAV file defines time zero:

```sh
ffmpeg -nostdin -v error -protocol_whitelist file,pipe -i ./input.mp4 \
  -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le ./input.wav
( set -C; HF_HUB_OFFLINE=1 python speech.py ./input.wav \
  --model-dir ./models/gigaam-v4 \
  --segmentation-model ./models/sherpa-onnx-pyannote-segmentation-3-0/model.onnx \
  --embedding-model ./models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx \
  > ./new-transcript.json )
```

Whisper small fallback:

```sh
( set -C; HF_HUB_OFFLINE=1 python speech.py ./input.wav \
  --engine whisper \
  --whisper-model ./models/whisper-small \
  --segmentation-model ./models/sherpa-onnx-pyannote-segmentation-3-0/model.onnx \
  --embedding-model ./models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx \
  > ./new-transcript.json )
```

Always redirect to a new path (`set -C`), or write to a temporary file and rename into place only after exit code `0` and JSON validation; shell redirection truncates/creates the target before `speech.py` starts.

Options:
- `--engine {gigaam,whisper}`: defaults to `gigaam` (automatically infers `whisper` if only `--whisper-model` is passed).
- `--model-dir PATH`: ASR model directory (`gigaam-v4/` for GigaAM).
- `--longform`: force GigaAM `transcribe_longform(word_timestamps=True)` even for audio ≤ 30 s (recordings > 30 s always use `transcribe_longform`).
- `--threads` (default 2), `--language` (GigaAM defaults to `ru`; Whisper auto-detects), and `--num-speakers` only when known (otherwise sherpa clusters automatically using `--cluster-threshold`, default 0.5).
- `--transcribe-only` explicitly skips both ONNX diarization models. A failed diarization run does not output an ASR-only transcript.

The JSON includes `schema_version`, `engine`, `duration`, `language`, `language_probability` (`null` for GigaAM), `diarization_status`, `timing_status` (`complete` or `partial` when any non-empty segment lacks positive-duration word timestamps), `segments_without_word_timestamps`, `warnings`, raw `speaker_turns`, and ASR `segments` with ordered word records. Exact digital silence (all zero PCM samples) short-circuits with empty segments and a warning instead of decoding ASR hallucinations; minor tail padding (`<= 0.15s`) beyond `duration` is clamped with a diagnostic warning, while malformed or out-of-bounds timings fail with exit `1`. Timestamps are in seconds. Candidate coverage is the fraction of the word interval intersecting the **union** of a speaker's turns, not a probability. `speaker` is an integer cluster ID or `null`:

- `assigned`: at least 60% coverage and a lead of at least 20 percentage points over any runner-up, with no concurrent detected voice inside that word.
- `overlap`: concurrent detected turns from different speakers; keep all candidates, no forced assignment.
- `ambiguous`: different non-concurrent candidates with too small a lead. `low_coverage`: too little coverage. `no_speaker`: no overlapping turn. `no_timing`: zero-length word interval.
- `not_requested`: ASR-only. `diarization_status: completed` means the engine returned, not that it detected speech or assigned every word.

## Verification and release gate

```sh
python -B -m unittest -v
```

The unit suite uses generated PCM and API doubles (NumPy required; no model or network required). The root `test_native.py` generates a synthetic two-voice fixture (`--engine gigaam` by default, or `--engine whisper`) and verifies diarization + word attribution end-to-end.

## Sources

1. [sherpa-onnx 1.12.40 wheel metadata](https://pypi.org/pypi/sherpa-onnx/1.12.40/json)
2. [sherpa-onnx-core 1.12.40 wheel metadata](https://pypi.org/pypi/sherpa-onnx-core/1.12.40/json)
3. [SYSTRAN pinned small model tree and card](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120)
4. [faster-whisper 1.2.1 transcription implementation](https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/transcribe.py)
5. [sherpa-onnx 1.12.40 Python diarization example](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.40/python-api-examples/offline-speaker-diarization.py)
6. [pyannote segmentation-3.0 model card](https://huggingface.co/pyannote/segmentation-3.0)
7. [3D-Speaker maintainer's checkpoint license clarification](https://github.com/modelscope/3D-Speaker/issues/268#issuecomment-6264833842)
8. [sherpa-onnx 1.12.40 Python binding](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.40/sherpa-onnx/python/csrc/offline-speaker-diarization.cc)
9. [ai-sage/GigaAM-v4 (rnnt commit 9fe3ebf)](https://huggingface.co/ai-sage/GigaAM-v4/tree/9fe3ebf50c9e0cce5eed60d546938632238b6a96)
