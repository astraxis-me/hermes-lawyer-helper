"""Generate a two-voice synthetic fixture with FFmpeg/Flite and test native speech."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import wave

ROOT = Path(__file__).resolve().parent
SEGMENT = 'sherpa-onnx-pyannote-segmentation-3-0/model.onnx'
EMBED = '3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx'
LINES = [
    ('slt', 'The first sample starts now. A silver train crosses the valley in the morning.'),
    ('awb', 'This is the second speaker. The orange basket stands beside the front door.'),
    ('slt', 'The first voice is back again. A paper lantern is hanging in the kitchen.'),
    ('awb', 'The second voice returns now. Three wooden boats are waiting near the river.'),
]


def verify_models(models, diarization_only, engine):
    rows = (ROOT / 'models.sha256').read_text().splitlines()
    if engine == 'whisper':
        rows = [r for r in rows if not r.split(maxsplit=1)[1].startswith('gigaam-v4/')]
        rows += (ROOT / 'models-whisper.sha256').read_text().splitlines()
    for row in rows:
        expected, rel = row.split(maxsplit=1)
        if diarization_only and rel.startswith(('gigaam-v4/', 'whisper-small/')):
            continue
        with (models / rel).open('rb') as f:
            actual = hashlib.file_digest(f, 'sha256').hexdigest()
        if actual != expected:
            raise ValueError(f'SHA-256 mismatch: {rel}')


def fixture(folder):
    target = folder / 'two-synthetic-voices.wav'
    sample_rate = 16000
    midpoints = []
    with wave.open(str(target), 'wb') as out:
        out.setparams((1, 2, sample_rate, 0, 'NONE', 'not compressed'))
        silence = bytes(sample_rate * 2)
        out.writeframes(silence)
        cursor = 1.0
        for voice, line in LINES:
            pcm = subprocess.check_output(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi',
                                           '-i', f'flite=voice={voice}:text={line}', '-ar', '16000',
                                           '-ac', '1', '-f', 's16le', '-'])
            duration = len(pcm) / (2 * sample_rate)
            assert duration > 2, duration
            midpoints.append(cursor + duration / 2)
            cursor += duration + 1
            out.writeframes(pcm + silence)
    return target, midpoints, cursor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('launcher', type=Path)
    parser.add_argument('model_dir', type=Path)
    parser.add_argument('--engine', choices=('gigaam', 'whisper'), default='gigaam')
    parser.add_argument('--diarization-only', action='store_true', help='test native Sherpa even without ASR')
    args = parser.parse_args()
    models = args.model_dir.resolve()
    verify_models(models, args.diarization_only, args.engine)
    launcher = args.launcher.resolve()
    with TemporaryDirectory(prefix='assistant speech ', dir=os.environ.get('TMPDIR')) as tmp:
        wav, midpoints, duration = fixture(Path(tmp))
        if args.diarization_only:
            # Exercise the installed implementation with its actual native engine.
            py = launcher.parents[2] / '.assistant-venv/bin/python'
            result = json.loads(subprocess.check_output([
                py, '-E', '-s', '-B', '-c',
                'import json, sys, sherpa_onnx; from dataclasses import asdict; from pathlib import Path; '
                'sys.path.insert(0, sys.argv[1]); import speech; '
                'samples = speech._read_wav(sys.argv[2]); '
                'print(json.dumps([asdict(t) for t in speech._diarize(sherpa_onnx, samples, '
                'Path(sys.argv[3]), Path(sys.argv[4]), 2, 2, .5)]))',
                launcher.parent / 'speech', wav, models / SEGMENT, models / EMBED]))
            turns = result
        else:
            asr_args = (
                ['--engine', 'whisper', '--whisper-model', models / 'whisper-small', '--language', 'en']
                if args.engine == 'whisper' else
                ['--engine', 'gigaam', '--model-dir', models / 'gigaam-v4']
            )
            result = json.loads(subprocess.check_output([
                'sh', launcher, 'speech', wav, *asr_args,
                '--segmentation-model', models / SEGMENT, '--embedding-model', models / EMBED,
                '--num-speakers', '2']))
            assert result['engine'] == args.engine, result['engine']
            assert result['diarization_status'] == 'completed', result['diarization_status']
            assert abs(result['duration'] - duration) < .01
            turns = result['speaker_turns']
            words = [w for seg in result['segments'] for w in seg['words']]
            assigned = [w for w in words if w['status'] == 'assigned']
            assert len(words) >= 15 and len(assigned) >= 10, (len(words), len(assigned))
            assert {w['speaker'] for w in assigned} == {t['speaker'] for t in turns}
            print(f'Native ASR: {len(words)} timed word records; {len(assigned)} assigned')
    assert turns and all(0 <= t['start'] < t['end'] <= duration + .1 for t in turns), turns
    labels = [{t['speaker'] for t in turns if t['start'] < mid < t['end']} for mid in midpoints]
    assert all(len(label) == 1 for label in labels), (labels, turns)
    assert labels[0] == labels[2] and labels[1] == labels[3] and labels[0] != labels[1], (labels, turns)
    print(f'PASS: native diarization: {len(turns)} turns, two repeatable cluster labels at four synthetic midpoints')


if __name__ == '__main__':
    main()
