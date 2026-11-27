"""Test the extracted release via the real Hermes CLI; dependencies are staged separately."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
NAME = 'assistant-test'


def run(*cmd, **kwargs):
    return subprocess.run(cmd, check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wheelhouse', type=Path, help='use staged wheels instead of PyPI')
    parser.add_argument('--leave-soul-unset', action='store_true', help='test the non-activation path')
    parser.add_argument('--models', type=Path, help='Run native speech with hash-verified models')
    parser.add_argument('--diarization-only', action='store_true')
    args = parser.parse_args()
    if args.diarization_only and args.models is None:
        parser.error('--diarization-only requires --models')
    with TemporaryDirectory(prefix='assistant smoke ', dir=os.environ.get('TMPDIR')) as tmp:
        work = Path(tmp)
        home = work / 'isolated hermes'
        fake_home = work / 'isolated user'
        fake_home.mkdir()
        other = home / 'profiles' / 'untouched'
        other.mkdir(parents=True)
        configs = [home / 'config.yaml', other / 'config.yaml']
        sentinel = b'# test sentinel\n{}\n'
        for cfg in configs:
            cfg.write_bytes(sentinel)
        hermes = os.environ.get('HERMES_ASSISTANT_HERMES', 'hermes')
        # Retain only tooling settings. The temporary HOME has no provider credentials.
        env = {key: os.environ[key] for key in ('PATH', 'LANG', 'HERMES_ASSISTANT_HERMES', 'OCR_TEST_FONT')
               if key in os.environ}
        env.update(HOME=str(fake_home), HERMES_HOME=str(home), TMPDIR=tmp,
                   PYTHONDONTWRITEBYTECODE='1')
        cmd = [sys.executable, ROOT / 'bootstrap.py', '--name', NAME, '--yes']
        if not args.leave_soul_unset:
            cmd.append('--activate-soul')
        if args.wheelhouse:
            cmd.extend(['--wheelhouse', args.wheelhouse.resolve()])
        run(*cmd, cwd=work, env=env)
        profile = home / 'profiles' / NAME
        soul = (ROOT / 'SOUL.md.template').read_bytes()
        soul_path = profile / 'SOUL.md'

        def check_soul():
            if args.leave_soul_unset:
                assert not soul_path.exists(), 'SOUL must be opt-in'
            else:
                assert soul_path.read_bytes() == soul

        check_soul()
        assert not (profile / 'config.yaml').exists(), 'kit must not ship/write profile config'
        listed = run(hermes, '-p', NAME, 'skills', 'list', '--enabled-only', env=env,
                     cwd=work, text=True, stdout=subprocess.PIPE).stdout
        assert 'hermes-assistant' in listed, listed
        dupe = subprocess.run(cmd, cwd=work, env=env, text=True, capture_output=True)
        assert dupe.returncode != 0 and 'уже существует' in dupe.stderr, dupe.stderr
        check_soul()
        assert not (profile / 'config.yaml').exists()
        assert all(cfg.read_bytes() == sentinel for cfg in configs)
        launcher = profile / 'skills/hermes-assistant/assistant'
        for subcommand in ('speech', 'ocr'):
            run('sh', launcher, subcommand, '--help', env=env, cwd=work,
                stdout=subprocess.DEVNULL)
        run('sh', launcher, 'test', env=env, cwd=work)
        if args.models:
            native_flags = ['--diarization-only'] if args.diarization_only else []
            run(sys.executable, ROOT / 'test_native.py', launcher, args.models.resolve(), *native_flags,
                cwd=work, env=env)
        soul_status = 'SOUL left unset' if args.leave_soul_unset else 'exact SOUL activation'
        print(f'PASS: actual distribution install, skill discovery, {soul_status}, collision rejection, unchanged configs, and installed workflows')


if __name__ == '__main__':
    main()
