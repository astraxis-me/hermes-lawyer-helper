# Local CPU speech for Hermes

`speech.py` processes a local mono 16 kHz signed 16-bit PCM WAV. It runs faster-whisper (CPU INT8) for word timestamps and sherpa-onnx (CPU) for anonymous speaker turns. Both engines use the same samples and time origin. It does not download models, accept media URLs, invoke cloud APIs, or write files. Use trusted local model assets. For release verification or sensitive workloads, also run with network egress disabled.

## Runtime and offline provisioning

Target Linux glibc x86-64 with CPython 3.11 in this distribution. The bundle's `requirements.lock` pins with SHA-256 hashes the engine and test dependencies and their transitive wheels. `requirements.txt` is only a resolver input, not the installation lock. Use the root README's bootstrap to provision a fresh environment from PyPI or a wheelhouse. No CUDA, PyTorch, system FFmpeg, or network service is needed by the speech module; FFmpeg is only for conversion or the generated native-test fixture.

## Model sources (separate local provisioning)

| Local path under `models/` | Official source and integrity | Licensing / release notes |
| --- | --- | --- |
| `whisper-small/` | [SYSTRAN CTranslate2 small snapshot](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120).[3] Keep `config.json`, `model.bin`, `tokenizer.json`, and `vocabulary.txt` together. `model.bin` SHA-256: `3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671`. | Model card declares MIT.[3] Preserve applicable notices if bundling. `tokenizer.json` is mandatory: faster-whisper can otherwise try a pretrained-tokenizer lookup even for a local model directory.[4] |
| `sherpa-onnx-pyannote-segmentation-3-0/model.onnx` | [sherpa-onnx release archive](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2), identified by its example.[5] Archive SHA-256: `24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488`; extracted `model.onnx`: `220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079`. | Public sherpa-onnx archive contains MIT license (CNRS); preserve it. The original Hugging Face checkpoint is gated despite its MIT declaration; the runtime uses the public ONNX, not that checkpoint.[5][6] |
| `3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx` | [sherpa-onnx release ONNX](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx), identified by its example.[5] SHA-256: `f1ee61be04000b50392a63442e5dd9feaea7e81dddd494d3647cf1c3d88a1498`. | Upstream collaborator confirms Apache-2.0 on the ModelScope `iic/speech_eres2net_base_sv_zh-cn_3dspeaker_16k` checkpoint, but does not confirm the provenance or notice set for this exact preconverted sherpa release binary.[7] Before bundling it, confirm the hash-to-checkpoint chain and required notices or produce and verify your own upstream export. |

The two sherpa asset hashes were checked against the downloaded bytes. The local Whisper weight matched the pinned repository's LFS hash. No weights are included; the CLI does not perform hash checks. Wheel and media redistribution clearances are not implied by package or model availability. The library licenses are [MIT for faster-whisper](https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/LICENSE) and [Apache-2.0 for sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.40/LICENSE), independently of weights and other dependencies.

## Run and read results

If necessary, convert the first local audio track with an existing FFmpeg, then run the module. The WAV file defines time zero. FFmpeg is optional and is not invoked by the module:

```sh
ffmpeg -nostdin -v error -protocol_whitelist file,pipe -i ./input.mp4 \
  -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le ./input.wav
HF_HUB_OFFLINE=1 python speech.py ./input.wav \
  --whisper-model ./models/whisper-small \
  --segmentation-model ./models/sherpa-onnx-pyannote-segmentation-3-0/model.onnx \
  --embedding-model ./models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx \
  > transcript.json
```

Optional flags: `--threads` (default 2), `--language` (default auto), and `--num-speakers` only when known. Otherwise sherpa clusters automatically using `--cluster-threshold` (default 0.5). `--transcribe-only` explicitly skips both ONNX models. A failed diarization run does not output an ASR-only transcript. Check the exit code before consuming the JSON. Python integration: call `run(audio, whisper_model, segmentation_model=..., embedding_model=...)`; see `speech.py` for defaults.

The JSON includes `schema_version`, duration, language, `diarization_status`, raw `speaker_turns`, and ASR `segments` with ordered word records. Timestamps are in seconds. Word text, punctuation, timing and probability are preserved as returned by ASR; model words are not re-tokenized. Candidate coverage is the fraction of the word interval intersecting the **union** of a speaker's turns, not a probability. `speaker` is an integer cluster ID or `null`:

- `assigned`: at least 60% coverage and a lead of at least 20 percentage points over any runner-up, with no concurrent detected voice inside that word.
- `overlap`: concurrent detected turns from different speakers; keep all candidates, no forced assignment.
- `ambiguous`: different non-concurrent candidates with too small a lead. `low_coverage`: too little coverage. `no_speaker`: no overlapping turn. `no_timing`: zero-length word interval.
- `not_requested`: ASR-only. `diarization_status: completed` means the engine returned, not that it detected speech or assigned every word.

The pipeline does not separate channels or recover a second transcript of simultaneous speech. Mono downmix can lose separation, and model boundaries and speaker counts can be wrong. Preserve raw turns and review uncertain words against the audio. Both engines use whole-file samples in memory; benchmark representative long recordings before deploying.

## Verification and release gate

```sh
python -B -m unittest -v
```

The unit suite uses generated PCM and API doubles (NumPy required; no model or network required). For the release's actual native results, see the repository's root `TEST-REPORT.md`. The root `test_native.py` generates its own synthetic fixture and requires no third-party audio download. It tests a known speaker count, not automatic counting or overlap separation.

An additional optional upstream gate can be run with both engines and all model files available in `models/`. Add the release's [public four-speaker WAV](https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/0-four-speakers-zh.wav) into that same directory (SHA-256 `bedf036caed208386c67b4ef4b11f83d74dd0d420b102163a1c33cd09cde7010`); fixture redistribution rights have not been checked, so it is not bundled or required. The gate checks multiple labeled turns, sane timing, a word transcript and at least one assigned word.

```sh
HF_HUB_OFFLINE=1 SPEECH_NATIVE_FIXTURES="$PWD/models" \
  python -B -m unittest -v test_speech.NativeIntegrationTest
```

## Sources

1. [sherpa-onnx 1.12.40 wheel metadata](https://pypi.org/pypi/sherpa-onnx/1.12.40/json)
2. [sherpa-onnx-core 1.12.40 wheel metadata](https://pypi.org/pypi/sherpa-onnx-core/1.12.40/json)
3. [SYSTRAN pinned small model tree and card](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120)
4. [faster-whisper 1.2.1 transcription implementation](https://github.com/SYSTRAN/faster-whisper/blob/v1.2.1/faster_whisper/transcribe.py)
5. [sherpa-onnx 1.12.40 Python diarization example](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.40/python-api-examples/offline-speaker-diarization.py)
6. [pyannote segmentation-3.0 model card](https://huggingface.co/pyannote/segmentation-3.0)
7. [3D-Speaker maintainer's checkpoint license clarification](https://github.com/modelscope/3D-Speaker/issues/268#issuecomment-6264833842)
8. [sherpa-onnx 1.12.40 Python binding](https://github.com/k2-fsa/sherpa-onnx/blob/v1.12.40/sherpa-onnx/python/csrc/offline-speaker-diarization.cc)
