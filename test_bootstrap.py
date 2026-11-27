"""Regression tests for bootstrap.py, assistant launcher, and install.sh."""
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

ROOT = Path(__file__).resolve().parent
LAUNCHER_SRC = ROOT / 'skills' / 'hermes-assistant' / 'assistant'


def _write_dist(root: Path, version: str, *, lock_text: str, marker_file: str | None = None) -> None:
    skill_dir = root / 'skills' / 'hermes-assistant'
    skill_dir.mkdir(parents=True, exist_ok=True)
    (root / 'distribution.yaml').write_text(
        f'name: hermes-assistant\nversion: "{version}"\n', encoding='utf-8'
    )
    (root / 'SOUL.md.template').write_text(f'# SOUL {version}\n', encoding='utf-8')
    shutil.copy2(LAUNCHER_SRC, skill_dir / 'assistant')
    os.chmod(skill_dir / 'assistant', 0o755)
    (skill_dir / 'requirements.lock').write_text(lock_text, encoding='utf-8')
    if marker_file:
        (skill_dir / marker_file).write_text(version + '\n', encoding='utf-8')


def _seed_v1_profile(home: Path, models_dir: Path, *, lock_text: str = 'pkg==1.0\n') -> Path:
    import hashlib

    profile = home / 'profiles' / 'hermes-assistant'
    skill = profile / 'skills' / 'hermes-assistant'
    runtime = profile / '.assistant-venv'
    py_dir = runtime / 'bin'
    skill.mkdir(parents=True, exist_ok=True)
    py_dir.mkdir(parents=True, exist_ok=True)

    (profile / 'distribution.yaml').write_text(
        'name: hermes-assistant\nversion: "0.2.2"\n', encoding='utf-8'
    )
    shutil.copy2(LAUNCHER_SRC, skill / 'assistant')
    os.chmod(skill / 'assistant', 0o755)
    (skill / 'requirements.lock').write_text(lock_text, encoding='utf-8')
    (skill / 'v1.txt').write_text('v1\n', encoding='utf-8')

    py = py_dir / 'python'
    py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding='utf-8')
    os.chmod(py, 0o755)
    lock_hash = hashlib.sha256(lock_text.encode('utf-8')).hexdigest()
    (runtime / '.ready').write_text(lock_hash + '\n', encoding='utf-8')
    (runtime / 'v1-venv.txt').write_text('v1-venv\n', encoding='utf-8')
    (profile / '.models-path').write_text(str(models_dir.resolve()) + '\n', encoding='utf-8')
    return profile


def _bootstrap_runner_code() -> str:
    return r"""
import os, pathlib, platform, shutil, signal, subprocess, sys, time

sys.path.insert(0, os.environ['BOOT_REPO'])
sys.platform = 'linux'
platform.machine = lambda: 'x86_64'
platform.python_implementation = lambda: 'CPython'

import bootstrap

real_run = subprocess.run
real_write_json = bootstrap._write_json_atomic
real_rm_path = bootstrap._rm_path
real_copyfileobj = shutil.copyfileobj


def fake_run(cmd, *args, **kwargs):
    cmd_list = [str(c) for c in cmd]
    if len(cmd_list) >= 4 and cmd_list[1:4] == ['-I', '-m', 'venv']:
        venv_dir = pathlib.Path(cmd_list[4])
        bin_dir = venv_dir / 'bin'
        bin_dir.mkdir(parents=True, exist_ok=True)
        py = bin_dir / 'python'
        py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding='utf-8')
        os.chmod(py, 0o755)
        (venv_dir / 'v2-venv.txt').write_text('v2-venv\n', encoding='utf-8')
        hold = os.environ.get('TEST_HOLD_AT')
        if hold == 'venv':
            flag = pathlib.Path(os.environ['TEST_READY_FLAG'])
            flag.write_text('locked\n', encoding='utf-8')
            go = os.environ.get('TEST_PROCEED_FLAG')
            while go and not pathlib.Path(go).exists():
                time.sleep(0.05)
        return subprocess.CompletedProcess(cmd, 0)
    if len(cmd_list) >= 4 and cmd_list[1:4] == ['-I', '-m', 'pip']:
        if os.environ.get('TEST_FAIL_PIP') == '1' and 'install' in cmd_list:
            raise subprocess.CalledProcessError(1, cmd_list)
        return subprocess.CompletedProcess(cmd, 0)
    if len(cmd_list) >= 3 and cmd_list[1:3] == ['profile', 'install']:
        src = pathlib.Path(cmd_list[3])
        name = cmd_list[cmd_list.index('--name') + 1]
        home = pathlib.Path(kwargs.get('env', {}).get('HERMES_HOME') or os.environ['HERMES_HOME'])
        prof = home / 'profiles' / name
        (prof / 'skills').mkdir(parents=True, exist_ok=True)
        if os.environ.get('TEST_FAIL_HERMES_PARTIAL') == '1':
            (prof / 'partial.txt').write_text('partial\n', encoding='utf-8')
            raise subprocess.CalledProcessError(1, cmd_list)
        shutil_dst = prof / 'skills' / 'hermes-assistant'
        import shutil
        if os.environ.get('TEST_HOLD_AT') == 'fresh_hermes':
            (prof / 'skills' / 'partial-dir').mkdir(parents=True, exist_ok=True)
            (prof / 'skills' / 'partial-dir' / 'half.txt').write_text('half\n', encoding='utf-8')
            pathlib.Path(os.environ['TEST_READY_FLAG']).write_text('fresh_hermes\n', encoding='utf-8')
            go = os.environ.get('TEST_PROCEED_FLAG')
            while not (go and pathlib.Path(go).exists()):
                time.sleep(0.05)
        shutil.copytree(src / 'skills' / 'hermes-assistant', shutil_dst)
        shutil.copy2(src / 'distribution.yaml', prof / 'distribution.yaml')
        return subprocess.CompletedProcess(cmd, 0)
    return real_run(cmd, *args, **kwargs)


def wrapped_write_json(path, data):
    hold = os.environ.get('TEST_HOLD_AT')
    if hold == 'before_commit' and data.get('state') == 'committed':
        pathlib.Path(os.environ['TEST_READY_FLAG']).write_text('before_commit\n', encoding='utf-8')
        go = os.environ.get('TEST_PROCEED_FLAG')
        while not (go and pathlib.Path(go).exists()):
            time.sleep(0.05)
    real_write_json(path, data)
    if hold == 'after_commit' and data.get('state') == 'committed':
        pathlib.Path(os.environ['TEST_READY_FLAG']).write_text('after_commit\n', encoding='utf-8')
        go = os.environ.get('TEST_PROCEED_FLAG')
        while not (go and pathlib.Path(go).exists()):
            time.sleep(0.05)


def wrapped_copyfileobj(fsrc, fdst, *args, **kwargs):
    hold = os.environ.get('TEST_HOLD_AT')
    dst_name = getattr(fdst, 'name', '')
    if (
        (hold == 'dist_backup_open' and '.distribution.yaml.backup-tmp.' in str(dst_name))
        or (hold == 'models_backup_open' and '.models-path.backup-tmp.' in str(dst_name))
    ):
        pathlib.Path(os.environ['TEST_READY_FLAG']).write_text(str(dst_name), encoding='utf-8')
        go = os.environ.get('TEST_PROCEED_FLAG')
        while not (go and pathlib.Path(go).exists()):
            time.sleep(0.05)
    return real_copyfileobj(fsrc, fdst, *args, **kwargs)


subprocess.run = fake_run
bootstrap._write_json_atomic = wrapped_write_json
shutil.copyfileobj = wrapped_copyfileobj

if os.environ.get('TEST_FAIL_MODELS_OPEN') == '1':
    orig_open = pathlib.Path.open
    def failing_open(self, mode='r', *args, **kwargs):
        if '.models-path.tmp.' in self.name and 'x' in mode:
            raise OSError('simulated models-path write failure')
        return orig_open(self, mode, *args, **kwargs)
    pathlib.Path.open = failing_open

if os.environ.get('TEST_FAIL_SOUL_WRITE') == '1':
    import errno as _errno
    orig_open_soul = pathlib.Path.open
    class _PartialWriter:
        def __init__(self, fh):
            self._fh = fh
        def write(self, data):
            self._fh.write(data[:7])
            self._fh.flush()
            raise OSError(_errno.ENOSPC, 'No space left on device')
        def flush(self):
            self._fh.flush()
        def fileno(self):
            return self._fh.fileno()
        def __enter__(self):
            self._fh.__enter__()
            return self
        def __exit__(self, *a):
            return self._fh.__exit__(*a)
    def failing_soul_open(self, mode='r', *args, **kwargs):
        fh = orig_open_soul(self, mode, *args, **kwargs)
        if '.SOUL.md.tmp.' in self.name and 'x' in mode:
            return _PartialWriter(fh)
        return fh
    pathlib.Path.open = failing_soul_open

if os.environ.get('TEST_FAIL_SYNC') == '1':
    def failing_sync(*a, **kw):
        raise ValueError('simulated early sync failure')
    bootstrap.sync_distribution = failing_sync

bootstrap.ROOT = pathlib.Path(os.path.abspath(os.environ['BOOT_ROOT']))
sys.argv = ['bootstrap.py', *sys.argv[1:]]
bootstrap.main()
"""


def _run_bootstrap(repo_root: Path, home: Path, args: list[str], extra_env: dict | None = None,
                   wait: bool = True):
    env = {k: os.environ[k] for k in ('PATH', 'LANG', 'TMPDIR') if k in os.environ}
    env.update(
        HOME=str(home.parent),
        HERMES_HOME=str(home),
        BOOT_REPO=str(ROOT),
        BOOT_ROOT=str(repo_root),
        PYTHONDONTWRITEBYTECODE='1',
    )
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, '-c', _bootstrap_runner_code(), *args]
    if wait:
        return subprocess.run(cmd, env=env, text=True, capture_output=True)
    return subprocess.Popen(cmd, env=env, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _wait_for(path: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError(f'timed out waiting for {path}')


class BootstrapSecurityAndRecoveryTests(unittest.TestCase):
    def test_profile_symlink_rejected_before_recovery(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            (home / 'profiles').mkdir(parents=True)
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==2.0\n', marker_file='v2.txt')

            victim = work / 'victim'
            (victim / 'skills' / '.hermes-assistant.prev.999').mkdir(parents=True)
            (victim / 'skills' / 'hermes-assistant').mkdir(parents=True)
            (victim / '.assistant-venv.prev.999').mkdir(parents=True)
            (victim / '.assistant-venv').mkdir(parents=True)
            (victim / 'skills' / '.hermes-assistant.prev.999' / 'keep.txt').write_text('backup', encoding='utf-8')
            (victim / 'skills' / 'hermes-assistant' / 'live.txt').write_text('live', encoding='utf-8')
            (victim / '.distribution.yaml.prev.999').write_text('old\n', encoding='utf-8')
            (victim / 'distribution.yaml').write_text('current\n', encoding='utf-8')
            (victim / 'sentinel.txt').write_text('untouched', encoding='utf-8')
            (victim / '.upgrade-txn.json').write_text('{"state":"in_progress"}\n', encoding='utf-8')

            (home / 'profiles' / 'hermes-assistant').symlink_to(victim)

            res = _run_bootstrap(dist, home, ['--yes', '--reuse-existing'])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('ссылка', res.stderr)
            self.assertTrue((victim / 'skills' / '.hermes-assistant.prev.999' / 'keep.txt').exists())
            self.assertEqual((victim / 'skills' / 'hermes-assistant' / 'live.txt').read_text(encoding='utf-8'), 'live')
            self.assertEqual((victim / 'distribution.yaml').read_text(encoding='utf-8'), 'current\n')
            self.assertTrue((victim / '.assistant-venv.prev.999').is_dir())
            self.assertTrue((victim / '.upgrade-txn.json').exists())
            self.assertEqual((victim / 'sentinel.txt').read_text(encoding='utf-8'), 'untouched')

            res_fresh = _run_bootstrap(dist, home, ['--yes'])
            self.assertNotEqual(res_fresh.returncode, 0)
            self.assertIn('ссылка', res_fresh.stderr)
            self.assertEqual((victim / 'sentinel.txt').read_text(encoding='utf-8'), 'untouched')

    def test_internal_symlinks_rejected_without_touching_targets(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==1.0\n')
            models_v1 = work / 'models-v1'
            models_v2 = work / 'models-v2'
            models_v1.mkdir()
            models_v2.mkdir()
            victim_file = work / 'victim_file.txt'
            victim_file.write_text('keep-me\n', encoding='utf-8')
            victim_dir = work / 'victim_dir'
            victim_dir.mkdir()
            (victim_dir / 'inside.txt').write_text('keep-dir\n', encoding='utf-8')

            for bad_name, make_symlink in [
                ('models_path', lambda p: (p / '.models-path').unlink() or (p / '.models-path').symlink_to(victim_file)),
                ('soul', lambda p: (p / 'SOUL.md').symlink_to(victim_file)),
                ('dist_yaml', lambda p: (p / 'distribution.yaml').unlink() or (p / 'distribution.yaml').symlink_to(victim_file)),
                ('skill', lambda p: shutil.rmtree(p / 'skills' / 'hermes-assistant') or (p / 'skills' / 'hermes-assistant').symlink_to(victim_dir)),
                ('skills_dir', lambda p: shutil.rmtree(p / 'skills') or (p / 'skills').symlink_to(victim_dir)),
                ('venv', lambda p: shutil.rmtree(p / '.assistant-venv') or (p / '.assistant-venv').symlink_to(victim_dir)),
                ('txn', lambda p: (p / '.upgrade-txn.json').symlink_to(victim_file)),
            ]:
                sub_home = work / f'home_{bad_name}'
                profile = _seed_v1_profile(sub_home, models_v1)
                make_symlink(profile)
                res = _run_bootstrap(dist, sub_home, ['--yes', '--reuse-existing', '--activate-soul', '--models-dir', str(models_v2)])
                self.assertNotEqual(res.returncode, 0, f'{bad_name} unexpectedly succeeded')
                self.assertIn('ссылка', res.stderr, bad_name)
                self.assertEqual(victim_file.read_text(encoding='utf-8'), 'keep-me\n')
                self.assertEqual((victim_dir / 'inside.txt').read_text(encoding='utf-8'), 'keep-dir\n')

            # Lockfile symlink must also be rejected
            lock_home = work / 'home_lock'
            _seed_v1_profile(lock_home, models_v1)
            (lock_home / 'profiles' / '.hermes-assistant.bootstrap.lock').symlink_to(victim_file)
            res = _run_bootstrap(dist, lock_home, ['--yes', '--reuse-existing'])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('ссылка', res.stderr)
            self.assertEqual(victim_file.read_text(encoding='utf-8'), 'keep-me\n')

    def test_concurrent_updates_blocked_by_exclusive_lock(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v1.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==2.0\n', marker_file='v2.txt')

            ready_flag = work / 'p1.ready'
            proceed_flag = work / 'p1.go'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing'],
                extra_env={
                    'TEST_HOLD_AT': 'venv',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                txn_before = (profile / '.upgrade-txn.json').read_text(encoding='utf-8')
                self.assertIn('"in_progress"', txn_before)
                prev_dirs = list(profile.glob('.assistant-venv.prev.*'))
                self.assertEqual(len(prev_dirs), 1)

                # Concurrent second update must fail immediately and NOT touch backups or txn
                p2 = _run_bootstrap(dist, home, ['--yes', '--reuse-existing'])
                self.assertNotEqual(p2.returncode, 0)
                self.assertIn('уже выполняется', p2.stderr)
                self.assertTrue((profile / '.upgrade-txn.json').exists())
                self.assertEqual((profile / '.upgrade-txn.json').read_text(encoding='utf-8'), txn_before)
                self.assertTrue(prev_dirs[0].exists())

                proceed_flag.write_text('go\n', encoding='utf-8')
                out1, err1 = p1.communicate(timeout=10)
                self.assertEqual(p1.returncode, 0, (out1 or '') + (err1 or ''))
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            self.assertFalse((profile / '.upgrade-txn.json').exists())
            self.assertTrue((profile / 'skills' / 'hermes-assistant' / 'v2.txt').exists())
            # Subsequent run after lock release succeeds
            p3 = _run_bootstrap(dist, home, ['--yes', '--reuse-existing'])
            self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)

    def test_sigkill_releases_profile_lock_for_next_run(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v1.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==2.0\n', marker_file='v2.txt')

            ready_flag = work / 'p1.ready'
            proceed_flag = work / 'p1.go'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing'],
                extra_env={
                    'TEST_HOLD_AT': 'venv',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            # OS flock must be released immediately on SIGKILL; next run acquires lock and recovers
            dist_v1 = work / 'dist_v1'
            _write_dist(dist_v1, '0.2.2', lock_text='pkg==1.0\n', marker_file='v1.txt')
            p2 = _run_bootstrap(dist_v1, home, ['--yes', '--reuse-existing'])
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            self.assertIn('Восстановлено прежнее состояние', p2.stdout)
            self.assertTrue((profile / 'skills' / 'hermes-assistant' / 'v1.txt').exists())
            self.assertTrue((profile / '.assistant-venv' / 'v1-venv.txt').exists())

    def test_late_sigkill_after_venv_ready_rolls_back_on_next_run(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v2 = work / 'models-v2'
            models_v1.mkdir()
            models_v2.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==2.0\n', marker_file='v2.txt')

            ready_flag = work / 'ready.flag'
            proceed_flag = work / 'proceed.flag'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing', '--activate-soul', '--models-dir', str(models_v2)],
                extra_env={
                    'TEST_HOLD_AT': 'before_commit',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                # .ready was ALREADY written, yet commit marker has not been written
                self.assertTrue((profile / '.assistant-venv' / '.ready').is_file())
                self.assertIn('"in_progress"', (profile / '.upgrade-txn.json').read_text(encoding='utf-8'))
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            # Assistant launcher must refuse to run while uncommitted journal exists
            launcher = profile / 'skills' / 'hermes-assistant' / 'assistant'
            blocked = subprocess.run(['sh', str(launcher), 'models-dir'], text=True, capture_output=True)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn('не завершено', blocked.stderr)

            # Next run with matching v1 (or any run) recovers v1 cleanly instead of keeping partial v2
            dist_v1 = work / 'dist_v1'
            _write_dist(dist_v1, '0.2.2', lock_text='pkg==1.0\n', marker_file='v1.txt')
            res2 = _run_bootstrap(dist_v1, home, ['--yes', '--reuse-existing'])
            self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
            self.assertIn('Восстановлено прежнее состояние', res2.stdout)
            self.assertTrue((profile / '.assistant-venv' / 'v1-venv.txt').exists())
            self.assertFalse((profile / '.assistant-venv' / 'v2-venv.txt').exists())
            self.assertEqual((profile / '.models-path').read_text(encoding='utf-8').strip(), str(models_v1.resolve()))
            self.assertFalse((profile / 'SOUL.md').exists())
            self.assertFalse((profile / '.upgrade-txn.json').exists())
            self.assertEqual(list(profile.glob('*.prev.*')), [])
            unblocked = subprocess.run(['sh', str(launcher), 'models-dir'], text=True, capture_output=True)
            self.assertEqual(unblocked.returncode, 0, unblocked.stderr)
            self.assertEqual(unblocked.stdout.strip(), str(models_v1.resolve()))

    def test_late_sigkill_when_venv_unchanged_still_rolls_back(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v1.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==1.0\n', marker_file='v2.txt')

            ready_flag = work / 'ready.flag'
            proceed_flag = work / 'proceed.flag'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing'],
                extra_env={
                    'TEST_HOLD_AT': 'before_commit',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            # Recover directly using bootstrap._recover_orphaned_backups and verify v1 is back
            dist_v1 = work / 'dist_v1'
            _write_dist(dist_v1, '0.2.2', lock_text='pkg==1.0\n', marker_file='v1.txt')
            res2 = _run_bootstrap(dist_v1, home, ['--yes', '--reuse-existing'])
            self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
            self.assertIn('Восстановлено прежнее состояние', res2.stdout)
            self.assertTrue((profile / 'skills' / 'hermes-assistant' / 'v1.txt').exists())
            self.assertFalse((profile / 'skills' / 'hermes-assistant' / 'v2.txt').exists())
            self.assertIn('0.2.2', (profile / 'distribution.yaml').read_text(encoding='utf-8'))

    def test_post_commit_sigkill_keeps_v2_and_cleans_leftovers(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v2 = work / 'models-v2'
            models_v1.mkdir()
            models_v2.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            dist = work / 'dist'
            _write_dist(dist, '0.2.3', lock_text='pkg==2.0\n', marker_file='v2.txt')

            ready_flag = work / 'ready.flag'
            proceed_flag = work / 'proceed.flag'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing', '--models-dir', str(models_v2)],
                extra_env={
                    'TEST_HOLD_AT': 'after_commit',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            # Assistant is allowed immediately after commit
            launcher = profile / 'skills' / 'hermes-assistant' / 'assistant'
            ok = subprocess.run(['sh', str(launcher), 'models-dir'], text=True, capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(ok.stdout.strip(), str(models_v2.resolve()))

            # Next run cleans up leftovers without rolling back v2
            res2 = _run_bootstrap(dist, home, ['--yes', '--reuse-existing'])
            self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
            self.assertNotIn('Восстановлено прежнее состояние', res2.stdout)
            self.assertTrue((profile / 'skills' / 'hermes-assistant' / 'v2.txt').exists())
            self.assertTrue((profile / '.assistant-venv' / 'v2-venv.txt').exists())
            self.assertFalse((profile / '.upgrade-txn.json').exists())
            self.assertEqual(list(profile.glob('*.prev.*')), [])

    def test_sigterm_and_late_models_failure_and_legacy_recovery(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            # 1. SIGTERM mid-upgrade
            home1 = work / 'h1'
            models1 = work / 'm1'
            models1.mkdir()
            prof1 = _seed_v1_profile(home1, models1, lock_text='pkg==1.0\n')
            dist2 = work / 'dist2'
            _write_dist(dist2, '0.2.3', lock_text='pkg==2.0\n', marker_file='v2.txt')

            rflag = work / 'term.ready'
            pflag = work / 'term.go'
            proc = _run_bootstrap(
                dist2, home1, ['--yes', '--reuse-existing'],
                extra_env={'TEST_HOLD_AT': 'venv', 'TEST_READY_FLAG': str(rflag), 'TEST_PROCEED_FLAG': str(pflag)},
                wait=False,
            )
            _wait_for(rflag)
            proc.terminate()
            out, err = proc.communicate(timeout=10)
            self.assertEqual(proc.returncode, 128 + signal.SIGTERM, (out or '') + (err or ''))
            self.assertTrue((prof1 / 'skills' / 'hermes-assistant' / 'v1.txt').exists())
            self.assertTrue((prof1 / '.assistant-venv' / 'v1-venv.txt').exists())
            self.assertFalse((prof1 / '.upgrade-txn.json').exists())

            # 2. Late failure writing .models-path
            home2 = work / 'h2'
            prof2 = _seed_v1_profile(home2, models1, lock_text='pkg==1.0\n')
            res_fail = _run_bootstrap(
                dist2, home2, ['--yes', '--reuse-existing', '--models-dir', str(models1)],
                extra_env={'TEST_FAIL_MODELS_OPEN': '1'},
            )
            self.assertNotEqual(res_fail.returncode, 0)
            self.assertTrue((prof2 / 'skills' / 'hermes-assistant' / 'v1.txt').exists())
            self.assertTrue((prof2 / '.assistant-venv' / 'v1-venv.txt').exists())
            self.assertEqual((prof2 / '.models-path').read_text(encoding='utf-8').strip(), str(models1.resolve()))
            self.assertFalse((prof2 / '.upgrade-txn.json').exists())

            # 3. Legacy crash without .upgrade-txn.json must FAIL SAFE and not restore unverified .prev.*
            home3 = work / 'h3'
            prof3 = _seed_v1_profile(home3, models1, lock_text='pkg==1.0\n')
            (prof3 / '.assistant-venv').rename(prof3 / '.assistant-venv.prev.777')
            (prof3 / '.assistant-venv').mkdir()
            (prof3 / 'skills' / 'hermes-assistant').rename(prof3 / 'skills' / '.hermes-assistant.prev.777')
            (prof3 / 'skills' / 'hermes-assistant').mkdir()
            (prof3 / 'distribution.yaml').rename(prof3 / '.distribution.yaml.prev.777')
            (prof3 / 'distribution.yaml').write_text('name: hermes-assistant\nversion: "0.2.2"\n', encoding='utf-8')
            dist1 = work / 'dist1'
            _write_dist(dist1, '0.2.2', lock_text='pkg==1.0\n', marker_file='v1.txt')
            res_leg = _run_bootstrap(dist1, home3, ['--yes', '--reuse-existing'])
            self.assertNotEqual(res_leg.returncode, 0)
            self.assertIn('без журнала транзакции', res_leg.stderr)
            self.assertIn('0.2.2', (prof3 / 'distribution.yaml').read_text(encoding='utf-8'))

    def test_sigkill_during_dist_backup_open_preserves_manifest(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v1.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            orig_manifest = (profile / 'distribution.yaml').read_text(encoding='utf-8')
            dist = work / 'dist'
            _write_dist(dist, '0.2.4', lock_text='pkg==1.0\n', marker_file='v2.txt')

            ready_flag = work / 'dist_open.ready'
            proceed_flag = work / 'dist_open.go'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing'],
                extra_env={
                    'TEST_HOLD_AT': 'dist_backup_open',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                tmp_path = Path(ready_flag.read_text(encoding='utf-8').strip())
                self.assertTrue(tmp_path.exists())
                self.assertEqual(tmp_path.stat().st_size, 0)
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            dist_v1 = work / 'dist_v1'
            _write_dist(dist_v1, '0.2.2', lock_text='pkg==1.0\n', marker_file='v1.txt')
            res2 = _run_bootstrap(dist_v1, home, ['--yes', '--reuse-existing'])
            self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
            self.assertEqual((profile / 'distribution.yaml').read_text(encoding='utf-8'), orig_manifest)
            self.assertEqual(list(profile.glob('*.backup-tmp.*')), [])
            self.assertEqual(list(profile.glob('*.tmp.*')), [])
            self.assertFalse((profile / '.upgrade-txn.json').exists())

    def test_sigkill_during_models_backup_open_preserves_models_path(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models_v1 = work / 'models-v1'
            models_v2 = work / 'models-v2'
            models_v1.mkdir()
            models_v2.mkdir()
            profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
            orig_manifest = (profile / 'distribution.yaml').read_text(encoding='utf-8')
            orig_models = (profile / '.models-path').read_text(encoding='utf-8')
            dist = work / 'dist'
            _write_dist(dist, '0.2.4', lock_text='pkg==2.0\n', marker_file='v2.txt')

            ready_flag = work / 'models_open.ready'
            proceed_flag = work / 'models_open.go'
            p1 = _run_bootstrap(
                dist, home, ['--yes', '--reuse-existing', '--models-dir', str(models_v2)],
                extra_env={
                    'TEST_HOLD_AT': 'models_backup_open',
                    'TEST_READY_FLAG': str(ready_flag),
                    'TEST_PROCEED_FLAG': str(proceed_flag),
                },
                wait=False,
            )
            try:
                _wait_for(ready_flag)
                tmp_path = Path(ready_flag.read_text(encoding='utf-8').strip())
                self.assertTrue(tmp_path.exists())
                self.assertEqual(tmp_path.stat().st_size, 0)
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            dist_v1 = work / 'dist_v1'
            _write_dist(dist_v1, '0.2.2', lock_text='pkg==1.0\n', marker_file='v1.txt')
            res2 = _run_bootstrap(dist_v1, home, ['--yes', '--reuse-existing'])
            self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
            self.assertIn('Восстановлено прежнее состояние', res2.stdout)
            self.assertEqual((profile / '.models-path').read_text(encoding='utf-8'), orig_models)
            self.assertEqual((profile / 'distribution.yaml').read_text(encoding='utf-8'), orig_manifest)
            self.assertTrue((profile / 'skills' / 'hermes-assistant' / 'v1.txt').exists())
            self.assertFalse((profile / 'skills' / 'hermes-assistant' / 'v2.txt').exists())
            self.assertTrue((profile / '.assistant-venv' / 'v1-venv.txt').exists())
            self.assertFalse((profile / '.assistant-venv' / 'v2-venv.txt').exists())
            self.assertEqual(list(profile.glob('*.backup-tmp.*')), [])
            self.assertEqual(list(profile.glob('*.tmp.*')), [])
            self.assertFalse((profile / '.upgrade-txn.json').exists())

    def test_recovery_ignores_newer_tmp_files_in_favor_of_published_backups(self):
        sys.path.insert(0, str(ROOT))
        import bootstrap

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            models_v1 = work / 'models-v1'
            models_v1.mkdir()

            for mode in ('with_txn', 'malformed_txn', 'legacy_no_txn'):
                home = work / f'home_{mode}'
                profile = _seed_v1_profile(home, models_v1, lock_text='pkg==1.0\n')
                orig_manifest = (profile / 'distribution.yaml').read_text(encoding='utf-8')
                orig_models = (profile / '.models-path').read_text(encoding='utf-8')

                # Move real v1 state to published .prev.100 backups (older mtime) and plant broken live state
                old_ns = 1_700_000_000_000_000_000
                new_ns = 1_800_000_000_000_000_000

                venv_prev = profile / '.assistant-venv.prev.100'
                (profile / '.assistant-venv').rename(venv_prev)
                (profile / '.assistant-venv').mkdir()
                skill_prev = profile / 'skills' / '.hermes-assistant.prev.100'
                (profile / 'skills' / 'hermes-assistant').rename(skill_prev)
                (profile / 'skills' / 'hermes-assistant').mkdir()
                dist_prev = profile / '.distribution.yaml.prev.100'
                (profile / 'distribution.yaml').rename(dist_prev)
                (profile / 'distribution.yaml').write_text('broken\n', encoding='utf-8')
                models_prev = profile / '.models-path.prev.100'
                (profile / '.models-path').rename(models_prev)
                (profile / '.models-path').write_text('/broken/models\n', encoding='utf-8')

                for p in (venv_prev, skill_prev, dist_prev, models_prev):
                    os.utime(p, ns=(old_ns, old_ns))

                # Create empty/corrupt tmp files with strictly newer mtime_ns
                tmp_candidates = [
                    profile / '.distribution.yaml.prev.200.tmp.200',
                    profile / '.distribution.yaml.backup-tmp.200',
                    profile / '.distribution.yaml.tmp.200',
                    profile / '.models-path.prev.200.tmp.200',
                    profile / '.models-path.backup-tmp.200',
                    profile / '.models-path.tmp.200',
                ]
                for tp in tmp_candidates:
                    tp.write_bytes(b'')
                    os.utime(tp, ns=(new_ns, new_ns))

                venv_tmp_dir = profile / '.assistant-venv.prev.200.tmp.200'
                venv_tmp_dir.mkdir()
                os.utime(venv_tmp_dir, ns=(new_ns, new_ns))
                skill_tmp_dir = profile / 'skills' / '.hermes-assistant.prev.200.tmp.200'
                skill_tmp_dir.mkdir()
                os.utime(skill_tmp_dir, ns=(new_ns, new_ns))

                if mode == 'with_txn':
                    stale_prev = profile / '.distribution.yaml.prev.999'
                    stale_prev.write_text('stale-unrelated\n', encoding='utf-8')
                    os.utime(stale_prev, ns=(new_ns, new_ns))
                    (profile / '.upgrade-txn.json').write_text(
                        json.dumps({
                            'version': 1,
                            'pid': 100,
                            'state': 'in_progress',
                            'had_skill': True,
                            'had_dist': True,
                            'had_venv': True,
                            'had_models_path': True,
                            'had_soul': False,
                            'skill_backup': '.hermes-assistant.prev.100',
                            'dist_backup': '.distribution.yaml.prev.100',
                            'venv_backup': '.assistant-venv.prev.100',
                            'models_backup': '.models-path.prev.100',
                        }) + '\n',
                        encoding='utf-8',
                    )
                elif mode == 'malformed_txn':
                    (profile / '.upgrade-txn.json').write_text(
                        json.dumps({
                            'version': 1,
                            'pid': 200,
                            'state': 'in_progress',
                            'had_skill': True,
                            'had_dist': True,
                            'had_venv': True,
                            'had_models_path': True,
                            'had_soul': False,
                            'skill_backup': '.hermes-assistant.prev.200.tmp.200',
                            'dist_backup': '.distribution.yaml.prev.200.tmp.200',
                            'venv_backup': '.assistant-venv.prev.200.tmp.200',
                            'models_backup': '.models-path.prev.200.tmp.200',
                        }) + '\n',
                        encoding='utf-8',
                    )

                if mode in ('malformed_txn', 'legacy_no_txn'):
                    with self.assertRaises(ValueError):
                        bootstrap._recover_orphaned_backups(profile)
                    self.assertEqual((profile / 'distribution.yaml').read_text(encoding='utf-8'), 'broken\n', mode)
                    self.assertEqual((profile / '.models-path').read_text(encoding='utf-8'), '/broken/models\n', mode)
                    continue

                bootstrap._recover_orphaned_backups(profile)

                self.assertEqual((profile / 'distribution.yaml').read_text(encoding='utf-8'), orig_manifest, mode)
                self.assertEqual((profile / '.models-path').read_text(encoding='utf-8'), orig_models, mode)
                self.assertTrue((profile / '.assistant-venv' / 'v1-venv.txt').exists(), mode)
                self.assertTrue((profile / 'skills' / 'hermes-assistant' / 'v1.txt').exists(), mode)
                self.assertEqual(list(profile.glob('*.prev.*')), [], mode)
                self.assertEqual(list(profile.glob('*.tmp.*')), [], mode)
                self.assertEqual(list(profile.glob('*.backup-tmp.*')), [], mode)
                self.assertEqual(list((profile / 'skills').glob('.*.prev.*')), [], mode)
                self.assertFalse((profile / '.upgrade-txn.json').exists(), mode)

    def test_early_failure_preserves_invalid_or_unready_runtime(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            models1 = work / 'm1'
            models1.mkdir()
            dist = work / 'dist'
            _write_dist(dist, '0.2.5', lock_text='pkg==2.0\n', marker_file='v2.txt')

            # 1. Existing .assistant-venv is a regular file + pip fails
            h1 = work / 'h1'
            p1 = _seed_v1_profile(h1, models1)
            shutil.rmtree(p1 / '.assistant-venv')
            (p1 / '.assistant-venv').write_text('original runtime file\n', encoding='utf-8')
            r1 = _run_bootstrap(dist, h1, ['--yes', '--reuse-existing'], extra_env={'TEST_FAIL_PIP': '1'})
            self.assertNotEqual(r1.returncode, 0)
            self.assertTrue((p1 / '.assistant-venv').is_file())
            self.assertEqual((p1 / '.assistant-venv').read_text(encoding='utf-8'), 'original runtime file\n')

            # 2. Existing .assistant-venv is a dir without bin/python + pip fails
            h2 = work / 'h2'
            p2 = _seed_v1_profile(h2, models1)
            (p2 / '.assistant-venv' / 'bin' / 'python').unlink()
            r2 = _run_bootstrap(dist, h2, ['--yes', '--reuse-existing'], extra_env={'TEST_FAIL_PIP': '1'})
            self.assertNotEqual(r2.returncode, 0)
            self.assertTrue((p2 / '.assistant-venv' / 'v1-venv.txt').exists())

            # 3. Existing .assistant-venv has no .ready + early sync_distribution failure
            h3 = work / 'h3'
            p3 = _seed_v1_profile(h3, models1)
            (p3 / '.assistant-venv' / '.ready').unlink()
            r3 = _run_bootstrap(dist, h3, ['--yes', '--reuse-existing'], extra_env={'TEST_FAIL_SYNC': '1'})
            self.assertNotEqual(r3.returncode, 0)
            self.assertTrue((p3 / '.assistant-venv' / 'v1-venv.txt').exists())

    def test_malformed_and_arbitrary_txn_journal_fails_safe(self):
        sys.path.insert(0, str(ROOT))
        import bootstrap

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            models1 = work / 'm1'
            models1.mkdir()

            # 1. Arbitrary basename (config.yaml) in venv_backup must be rejected, config.yaml untouched
            h1 = work / 'h1'
            p1 = _seed_v1_profile(h1, models1)
            (p1 / 'config.yaml').write_text('keep: true\n', encoding='utf-8')
            (p1 / '.upgrade-txn.json').write_text(
                json.dumps({
                    'version': 1, 'pid': 123, 'state': 'in_progress',
                    'had_skill': True, 'had_dist': True, 'had_venv': True,
                    'had_models_path': True, 'had_soul': False,
                    'skill_backup': '.hermes-assistant.prev.123',
                    'dist_backup': '.distribution.yaml.prev.123',
                    'venv_backup': 'config.yaml',
                    'models_backup': '.models-path.prev.123',
                }), encoding='utf-8',
            )
            with self.assertRaises(ValueError):
                bootstrap._recover_orphaned_backups(p1)
            self.assertEqual((p1 / 'config.yaml').read_text(encoding='utf-8'), 'keep: true\n')

            # 2. Empty/partial in_progress txn with stale .prev.999 must not overwrite manifest
            h2 = work / 'h2'
            p2 = _seed_v1_profile(h2, models1)
            orig_dist = (p2 / 'distribution.yaml').read_text(encoding='utf-8')
            (p2 / '.distribution.yaml.prev.999').write_text('stale\n', encoding='utf-8')
            (p2 / '.upgrade-txn.json').write_text('{"state": "in_progress"}\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                bootstrap._recover_orphaned_backups(p2)
            self.assertEqual((p2 / 'distribution.yaml').read_text(encoding='utf-8'), orig_dist)

            # 3. Directory at .upgrade-txn.json or SOUL.md must be rejected before lock/mutation
            dist = work / 'dist'
            _write_dist(dist, '0.2.5', lock_text='pkg==1.0\n')
            for bad_dir in ('.upgrade-txn.json', 'SOUL.md'):
                hx = work / f'h_{bad_dir}'
                px = _seed_v1_profile(hx, models1)
                (px / bad_dir).mkdir()
                rx = _run_bootstrap(dist, hx, ['--yes', '--reuse-existing', '--activate-soul'])
                self.assertNotEqual(rx.returncode, 0)
                self.assertIn('обычным файлом', rx.stderr)

    def test_reentrant_sigkill_mid_recovery_preserves_unready_runtime(self):
        sys.path.insert(0, str(ROOT))
        import bootstrap

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models1 = work / 'm1'
            models1.mkdir()
            profile = _seed_v1_profile(home, models1)
            # Old runtime lacks .ready and was backed up before crash
            (profile / '.assistant-venv' / '.ready').unlink()
            (profile / '.assistant-venv').rename(profile / '.assistant-venv.prev.123')
            (profile / '.assistant-venv').mkdir()
            (profile / '.upgrade-txn.json').write_text(
                json.dumps({
                    'version': 1, 'pid': 123, 'state': 'in_progress',
                    'had_skill': True, 'had_dist': True, 'had_venv': True,
                    'had_models_path': True, 'had_soul': False,
                    'skill_backup': '.hermes-assistant.prev.123',
                    'dist_backup': '.distribution.yaml.prev.123',
                    'venv_backup': '.assistant-venv.prev.123',
                    'models_backup': '.models-path.prev.123',
                }) + '\n', encoding='utf-8',
            )
            # First recovery restores runtime, but simulates SIGKILL before txn removal
            restored = bootstrap._rollback_from_txn(profile, bootstrap._parse_valid_txn(profile / '.upgrade-txn.json'))
            self.assertTrue(restored)
            self.assertTrue((profile / '.assistant-venv' / 'v1-venv.txt').exists())
            # Second recovery sees the same txn + unready runtime; must NOT delete restored runtime!
            bootstrap._recover_orphaned_backups(profile)
            self.assertTrue((profile / '.assistant-venv' / 'v1-venv.txt').exists())
            self.assertFalse((profile / '.upgrade-txn.json').exists())

    def test_lockfile_hardlink_rejected_without_truncating_target(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            models1 = work / 'm1'
            models1.mkdir()
            _seed_v1_profile(home, models1)
            dist = work / 'dist'
            _write_dist(dist, '0.2.5', lock_text='pkg==1.0\n')
            outside = work / 'outside.txt'
            outside.write_text('outside sentinel\n', encoding='utf-8')
            lock_path = home / 'profiles' / '.hermes-assistant.bootstrap.lock'
            os.link(outside, lock_path)

            res = _run_bootstrap(dist, home, ['--yes', '--reuse-existing'])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('жёсткие ссылки', res.stderr)
            self.assertEqual(outside.read_text(encoding='utf-8'), 'outside sentinel\n')

    def test_fresh_install_failure_cleans_up_partial_profile_and_atomic_soul(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            dist = work / 'dist'
            _write_dist(dist, '0.2.5', lock_text='pkg==1.0\n')

            for idx, env_flag in enumerate(('TEST_FAIL_HERMES_PARTIAL', 'TEST_FAIL_PIP', 'TEST_FAIL_SOUL_WRITE')):
                home = work / f'home_{idx}'
                res = _run_bootstrap(
                    dist, home, ['--yes', '--activate-soul'],
                    extra_env={env_flag: '1'},
                )
                self.assertNotEqual(res.returncode, 0, env_flag)
                self.assertFalse((home / 'profiles' / 'hermes-assistant').exists(), env_flag)

            # Retry cleanly after failure succeeds without manual cleanup
            home_ok = work / 'home_0'
            ok = _run_bootstrap(dist, home_ok, ['--yes', '--activate-soul'])
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertTrue((home_ok / 'profiles' / 'hermes-assistant' / 'SOUL.md').is_file())
            self.assertFalse((home_ok / 'profiles' / 'hermes-assistant' / '.upgrade-txn.json').exists())

    def test_models_dir_newline_rejected(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            dist = work / 'dist'
            _write_dist(dist, '0.2.5', lock_text='pkg==1.0\n')
            home = work / 'hermes'
            res = _run_bootstrap(dist, home, ['--yes', '--models-dir', str(work / 'bad\nmodels')])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('недопустимые символы', res.stderr)

    def test_sync_distribution_rejects_source_symlink(self):
        sys.path.insert(0, str(ROOT))
        import bootstrap

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            dist = work / 'dist'
            _write_dist(dist, '0.2.5', lock_text='pkg==1.0\n')
            secret = work / 'secret.txt'
            secret.write_text('SYNTHETIC-PRIVATE\n', encoding='utf-8')
            (dist / 'skills' / 'hermes-assistant' / 'leaked.txt').symlink_to(secret)
            home = work / 'hermes'
            m1 = work / 'm1'
            m1.mkdir()
            profile = _seed_v1_profile(home, m1)
            with self.assertRaisesRegex(ValueError, 'ссылку'):
                bootstrap.sync_distribution(dist, profile)
            self.assertFalse((profile / 'skills' / 'hermes-assistant' / 'leaked.txt').exists())

    def test_launcher_rejects_nested_committed_json(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            home = work / 'hermes'
            m1 = work / 'm1'
            m1.mkdir()
            profile = _seed_v1_profile(home, m1)
            launcher = profile / 'skills' / 'hermes-assistant' / 'assistant'
            (profile / '.upgrade-txn.json').write_text(
                '{"state": "in_progress", "nested": {"state": "committed"}}\n', encoding='utf-8'
            )
            bad = subprocess.run(['sh', str(launcher), 'models-dir'], text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('не завершено', bad.stderr)

            (profile / '.upgrade-txn.json').write_text('{"state": "committed"}\n', encoding='utf-8')
            good = subprocess.run(['sh', str(launcher), 'models-dir'], text=True, capture_output=True)
            self.assertEqual(good.returncode, 0, good.stderr)

    def test_a1_fresh_install_sigkill_before_and_after_hermes_recovers_and_succeeds(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            dist = work / 'dist'
            _write_dist(dist, '0.2.6', lock_text='pkg==1.0\n', marker_file='v2.txt')

            # 1. SIGKILL mid-hermes profile install (leaves partial skills/ + .install-txn.json)
            h1 = work / 'h1'
            r1 = work / 'h1.ready'
            g1 = work / 'h1.go'
            p1 = _run_bootstrap(
                dist, h1, ['--yes', '--activate-soul'],
                extra_env={'TEST_HOLD_AT': 'fresh_hermes', 'TEST_READY_FLAG': str(r1), 'TEST_PROCEED_FLAG': str(g1)},
                wait=False,
            )
            try:
                _wait_for(r1)
                p1.kill()
                p1.wait(timeout=5)
            finally:
                if p1.poll() is None:
                    p1.kill()
                    p1.wait()
                if p1.stderr is not None:
                    p1.stderr.close()

            prof1 = h1 / 'profiles' / 'hermes-assistant'
            self.assertTrue((prof1 / 'skills' / 'partial-dir').exists())
            self.assertTrue((h1 / 'profiles' / '.hermes-assistant.install-txn.json').exists())
            # Re-running fresh install recovers by wiping entire partial profile (incl. skills/) and finishes rc=0
            res1 = _run_bootstrap(dist, h1, ['--yes', '--activate-soul'])
            self.assertEqual(res1.returncode, 0, res1.stdout + res1.stderr)
            self.assertFalse((prof1 / 'skills' / 'partial-dir').exists())
            self.assertTrue((prof1 / 'skills' / 'hermes-assistant' / 'v2.txt').exists())
            self.assertTrue((prof1 / 'SOUL.md').is_file())
            self.assertFalse((h1 / 'profiles' / '.hermes-assistant.install-txn.json').exists())

            # 2. SIGKILL mid-venv during fresh install; launcher refuses while in_progress; --reuse-existing also recovers cleanly
            h2 = work / 'h2'
            r2 = work / 'h2.ready'
            g2 = work / 'h2.go'
            p2 = _run_bootstrap(
                dist, h2, ['--yes', '--activate-soul'],
                extra_env={'TEST_HOLD_AT': 'venv', 'TEST_READY_FLAG': str(r2), 'TEST_PROCEED_FLAG': str(g2)},
                wait=False,
            )
            try:
                _wait_for(r2)
                p2.kill()
                p2.wait(timeout=5)
            finally:
                if p2.poll() is None:
                    p2.kill()
                    p2.wait()
                if p2.stderr is not None:
                    p2.stderr.close()

            prof2 = h2 / 'profiles' / 'hermes-assistant'
            (prof2 / '.assistant-venv' / '.ready').write_text('fake\n', encoding='utf-8')
            launcher2 = prof2 / 'skills' / 'hermes-assistant' / 'assistant'
            blocked = subprocess.run(['sh', str(launcher2), 'models-dir'], text=True, capture_output=True)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn('не завершено', blocked.stderr)
            res2 = _run_bootstrap(dist, h2, ['--yes', '--activate-soul', '--reuse-existing'])
            self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
            self.assertTrue((prof2 / 'skills' / 'hermes-assistant' / 'v2.txt').exists())
            self.assertFalse((h2 / 'profiles' / '.hermes-assistant.install-txn.json').exists())

    def test_a2_source_tree_ancestor_and_docs_symlinks_rejected(self):
        sys.path.insert(0, str(ROOT))
        import bootstrap

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            m1 = work / 'm1'
            m1.mkdir()
            secret = work / 'secret.txt'
            secret.write_text('SYNTHETIC-SECRET\n', encoding='utf-8')

            # 1. dist/skills is a symlink to external tree containing hermes-assistant
            ext_skills = work / 'ext_skills'
            _write_dist(work / 'ext_root', '0.2.6', lock_text='pkg==1.0\n')
            shutil.move(str(work / 'ext_root' / 'skills'), str(ext_skills))
            (ext_skills / 'hermes-assistant' / 'leaked.txt').write_text('SYNTHETIC-SECRET\n', encoding='utf-8')
            d1 = work / 'd1'
            d1.mkdir()
            (d1 / 'distribution.yaml').write_text('name: hermes-assistant\nversion: "0.2.6"\n', encoding='utf-8')
            (d1 / 'SOUL.md.template').write_text('# SOUL\n', encoding='utf-8')
            (d1 / 'skills').symlink_to(ext_skills)
            p1 = _seed_v1_profile(work / 'h1', m1)
            with self.assertRaisesRegex(ValueError, 'ссылк'):
                bootstrap.sync_distribution(d1, p1)
            self.assertFalse((p1 / 'skills' / 'hermes-assistant' / 'leaked.txt').exists())

            # 2. dist/docs/leak is a symlink
            d2 = work / 'd2'
            _write_dist(d2, '0.2.6', lock_text='pkg==1.0\n')
            (d2 / 'docs').mkdir()
            (d2 / 'docs' / 'leak.md').symlink_to(secret)
            p2 = _seed_v1_profile(work / 'h2', m1)
            with self.assertRaisesRegex(ValueError, 'ссылк'):
                bootstrap.sync_distribution(d2, p2)

            # 3. Symlink ancestor above dist/
            real_parent = work / 'real_parent'
            _write_dist(real_parent / 'dist', '0.2.6', lock_text='pkg==1.0\n')
            sym_parent = work / 'sym_parent'
            sym_parent.symlink_to(real_parent)
            res3 = _run_bootstrap(sym_parent / 'dist', work / 'h3', ['--yes'])
            self.assertNotEqual(res3.returncode, 0)
            self.assertIn('ссылк', res3.stderr)

    def test_a3_no_journal_prev_999_fails_safe_without_overwriting_manifest(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            m1 = work / 'm1'
            m1.mkdir()
            home = work / 'h'
            profile = _seed_v1_profile(home, m1)
            orig_dist = (profile / 'distribution.yaml').read_text(encoding='utf-8')
            (profile / '.assistant-venv' / '.ready').unlink()
            (profile / '.distribution.yaml.prev.999').write_text('STALE\n', encoding='utf-8')
            dist = work / 'dist'
            _write_dist(dist, '0.2.6', lock_text='pkg==1.0\n')

            res = _run_bootstrap(dist, home, ['--yes', '--reuse-existing'])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('без журнала транзакции', res.stderr)
            self.assertEqual((profile / 'distribution.yaml').read_text(encoding='utf-8'), orig_dist)

    def test_a4_txn_schema_rejects_bool_float_version_and_extra_keys(self):
        sys.path.insert(0, str(ROOT))
        import bootstrap

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            m1 = work / 'm1'
            m1.mkdir()
            base_txn = {
                'version': 1, 'pid': 123, 'state': 'in_progress',
                'had_skill': True, 'had_dist': True, 'had_venv': True,
                'had_models_path': True, 'had_soul': False,
                'skill_backup': '.hermes-assistant.prev.123',
                'dist_backup': '.distribution.yaml.prev.123',
                'venv_backup': '.assistant-venv.prev.123',
                'models_backup': '.models-path.prev.123',
            }
            bad_variants = [
                {**base_txn, 'version': True},
                {**base_txn, 'version': 1.0},
                {**base_txn, 'pid': True},
                {**base_txn, 'had_dist': 1},
                {**base_txn, 'extra': 'nope'},
            ]
            for idx, bad in enumerate(bad_variants):
                home = work / f'h_{idx}'
                profile = _seed_v1_profile(home, m1)
                orig_dist = (profile / 'distribution.yaml').read_text(encoding='utf-8')
                (profile / '.distribution.yaml.prev.123').write_text('STALE\n', encoding='utf-8')
                (profile / '.upgrade-txn.json').write_text(json.dumps(bad) + '\n', encoding='utf-8')
                with self.assertRaises(ValueError, msg=repr(bad)):
                    bootstrap._recover_orphaned_backups(profile)
                self.assertEqual((profile / 'distribution.yaml').read_text(encoding='utf-8'), orig_dist)

    def test_a5_missing_models_dir_rejected_by_bootstrap_and_launcher(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            dist = work / 'dist'
            _write_dist(dist, '0.2.6', lock_text='pkg==1.0\n')
            home = work / 'hermes'
            missing = work / 'does-not-exist'

            res = _run_bootstrap(dist, home, ['--yes', '--models-dir', str(missing)])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('не существует', res.stderr)

            m1 = work / 'm1'
            m1.mkdir()
            prof = _seed_v1_profile(home, m1)
            launcher = prof / 'skills' / 'hermes-assistant' / 'assistant'
            env_bad = {**os.environ, 'HERMES_ASSISTANT_MODELS': str(missing)}
            r_env = subprocess.run(['sh', str(launcher), 'models-dir'], env=env_bad, text=True, capture_output=True)
            self.assertNotEqual(r_env.returncode, 0)
            self.assertIn('не найден', r_env.stderr)

            shutil.rmtree(m1)
            env_clean = {k: v for k, v in os.environ.items() if k != 'HERMES_ASSISTANT_MODELS'}
            r_file = subprocess.run(['sh', str(launcher), 'models-dir'], env=env_clean, text=True, capture_output=True)
            self.assertNotEqual(r_file.returncode, 0)
            self.assertIn('не найден', r_file.stderr)


class InstallShCommitPinAndSymlinkTests(unittest.TestCase):
    def _make_fake_bin(self, fake_bin: Path) -> None:
        fake_bin.mkdir(parents=True, exist_ok=True)
        scripts = {
            'uname': '#!/bin/sh\ncase "${1:-}" in -s) echo Linux;; -m) echo x86_64;; *) echo Linux;; esac\n',
            'ldd': '#!/bin/sh\necho "ldd (GNU libc) 2.41"\n',
            'tesseract': '#!/bin/sh\nif [ "${1:-}" = "--list-langs" ]; then printf "List of available languages (2):\\neng\\nrus\\n"; else echo "tesseract 5.5.0"; fi\n',
            'pdfinfo': '#!/bin/sh\nexit 0\n',
            'pdftotext': '#!/bin/sh\nexit 0\n',
            'pdftoppm': '#!/bin/sh\nexit 0\n',
            'pdfunite': '#!/bin/sh\nexit 0\n',
            'ffmpeg': '#!/bin/sh\nexit 0\n',
            'curl': '#!/bin/sh\nexit 0\n',
            'hermes': '#!/bin/sh\nexit 0\n',
        }
        for name, body in scripts.items():
            p = fake_bin / name
            p.write_text(body, encoding='utf-8')
            os.chmod(p, 0o755)
        py311 = shutil.which('python3.11')
        self.assertIsNotNone(py311, 'python3.11 is required for install.sh tests')
        (fake_bin / 'python3.11').symlink_to(py311)

    def _init_repo_copy(self, repo: Path) -> str:
        repo.mkdir(parents=True, exist_ok=True)
        for name in ('install.sh', 'bootstrap.py', 'distribution.yaml', 'models.sha256', 'SOUL.md.template'):
            shutil.copy2(ROOT / name, repo / name)
        skills_dst = repo / 'skills' / 'hermes-assistant'
        skills_dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LAUNCHER_SRC, skills_dst / 'assistant')
        os.chmod(skills_dst / 'assistant', 0o755)
        subprocess.run(['git', '-C', str(repo), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(repo), 'config', 'user.email', 'test@example.com'], check=True)
        subprocess.run(['git', '-C', str(repo), 'config', 'user.name', 'Test'], check=True)
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(repo), 'commit', '-q', '-m', 'init'], check=True)
        return subprocess.run(
            ['git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True, text=True, stdout=subprocess.PIPE
        ).stdout.strip()

    def test_commit_pin_rejects_hidden_flags_and_exports_clean_archive(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            fake_bin = work / 'bin'
            self._make_fake_bin(fake_bin)
            repo = work / 'repo'
            sha = self._init_repo_copy(repo)
            home = work / 'hermes_home'
            home.mkdir()
            tmpdir = work / 'tmp'
            tmpdir.mkdir()

            env = {
                'PATH': f'{fake_bin}:/usr/bin:/bin',
                'HOME': str(work),
                'HERMES_HOME': str(home),
                'TMPDIR': str(tmpdir),
                'LC_ALL': 'en_US.UTF-8',
                'HERMES_ASSISTANT_COMMIT': sha,
            }
            cmd = ['bash', str(repo / 'install.sh'), '--skip-apt', '--skip-models', '--no-hermes', '--skip-test']

            # 1. Clean repo succeeds under UTF-8 locale and cleans EXPORT_DIR
            ok = subprocess.run(cmd, env=env, text=True, capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertNotIn(str(repo), ok.stdout.split('Файлы: ')[1].splitlines()[0])
            self.assertEqual(list(tmpdir.iterdir()), [])

            # 2. Wrong commit rejected
            bad_sha_env = {**env, 'HERMES_ASSISTANT_COMMIT': '0' * 40}
            bad_sha = subprocess.run(cmd, env=bad_sha_env, text=True, capture_output=True)
            self.assertNotEqual(bad_sha.returncode, 0)
            self.assertIn('не совпал', bad_sha.stderr)

            # 3. Modified tracked file rejected
            orig_dist = (repo / 'distribution.yaml').read_text(encoding='utf-8')
            (repo / 'distribution.yaml').write_text(orig_dist + '# dirty\n', encoding='utf-8')
            dirty = subprocess.run(cmd, env=env, text=True, capture_output=True)
            self.assertNotEqual(dirty.returncode, 0)
            self.assertIn('незакоммиченные изменения', dirty.stderr)

            # 4. assume-unchanged hides dirty file from git status, must still be rejected!
            subprocess.run(['git', '-C', str(repo), 'update-index', '--assume-unchanged', 'distribution.yaml'], check=True)
            hidden_au = subprocess.run(cmd, env=env, text=True, capture_output=True)
            self.assertNotEqual(hidden_au.returncode, 0)
            self.assertIn('assume-unchanged', hidden_au.stderr)
            subprocess.run(['git', '-C', str(repo), 'update-index', '--no-assume-unchanged', 'distribution.yaml'], check=True)

            # 5. skip-worktree hides dirty file from git status, must still be rejected!
            subprocess.run(['git', '-C', str(repo), 'update-index', '--skip-worktree', 'distribution.yaml'], check=True)
            hidden_sw = subprocess.run(cmd, env=env, text=True, capture_output=True)
            self.assertNotEqual(hidden_sw.returncode, 0)
            self.assertIn('skip-worktree', hidden_sw.stderr)
            subprocess.run(['git', '-C', str(repo), 'update-index', '--no-skip-worktree', 'distribution.yaml'], check=True)
            (repo / 'distribution.yaml').write_text(orig_dist, encoding='utf-8')

            # 6. Untracked file rejected
            (repo / 'evil.txt').write_text('x\n', encoding='utf-8')
            untracked = subprocess.run(cmd, env=env, text=True, capture_output=True)
            self.assertNotEqual(untracked.returncode, 0)
            self.assertIn('незакоммиченные изменения', untracked.stderr)

    def test_install_sh_rejects_profile_symlink_early(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            fake_bin = work / 'bin'
            self._make_fake_bin(fake_bin)
            home = work / 'hermes_home'
            (home / 'profiles').mkdir(parents=True)
            victim = work / 'victim'
            victim.mkdir()
            (victim / 'keep.txt').write_text('untouched\n', encoding='utf-8')
            (home / 'profiles' / 'hermes-assistant').symlink_to(victim)

            env = {
                'PATH': f'{fake_bin}:/usr/bin:/bin',
                'HOME': str(work),
                'HERMES_HOME': str(home),
                'LC_ALL': 'en_US.UTF-8',
            }
            res = subprocess.run(
                ['bash', str(ROOT / 'install.sh'), '--skip-apt', '--skip-models', '--skip-test'],
                env=env, text=True, capture_output=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('символической ссылкой', res.stderr)
            self.assertEqual((victim / 'keep.txt').read_text(encoding='utf-8'), 'untouched\n')

    def test_install_sh_download_rejects_part_symlink_and_hardlink(self):
        import hashlib

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            models_dir = work / 'models'
            models_dir.mkdir()
            src_payload = work / 'payload.bin'
            src_payload.write_bytes(b'expected-model-bytes\n')
            expected_sha = hashlib.sha256(src_payload.read_bytes()).hexdigest()

            sentinel_sym = work / 'sentinel_sym.txt'
            sentinel_sym.write_text('outside sentinel\n', encoding='utf-8')
            sentinel_hard = work / 'sentinel_hard.txt'
            sentinel_hard.write_text('outside sentinel\n', encoding='utf-8')

            dest = models_dir / 'sub' / 'model.bin'
            dest.parent.mkdir()
            # Plant old-style .part symlink AND hardlink
            (models_dir / 'sub' / 'model.bin.part').symlink_to(sentinel_sym)
            (models_dir / 'sub' / 'hard.bin.part').hardlink_to(sentinel_hard)

            # Extract manifest_sha() and download() from install.sh and run with real bash + curl file:// URL
            install_lines = (ROOT / 'install.sh').read_text(encoding='utf-8').splitlines()
            start_idx = next(i for i, l in enumerate(install_lines) if l.startswith('manifest_sha()'))
            end_idx = next(i for i, l in enumerate(install_lines) if l.startswith('model_file_ok()'))
            funcs = '\n'.join(install_lines[start_idx:end_idx])
            script = (
                'set -euo pipefail\n'
                'die() { printf "%s\\n" "$*" >&2; exit 1; }\n'
                f'PY="{sys.executable}"\n'
                f'SRC="{ROOT}"\n'
                f'MODELS_DIR="{models_dir}"\n'
                f'{funcs}\n'
                f'download "file://{src_payload}" "{dest}" "{expected_sha}"\n'
                f'download "file://{src_payload}" "{models_dir / "sub" / "hard.bin"}" "{expected_sha}"\n'
            )
            res = subprocess.run(['bash', '-c', script], text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertEqual(sentinel_sym.read_text(encoding='utf-8'), 'outside sentinel\n')
            self.assertEqual(sentinel_hard.read_text(encoding='utf-8'), 'outside sentinel\n')
            self.assertEqual(dest.read_bytes(), b'expected-model-bytes\n')
            self.assertFalse(dest.is_symlink())

            # Symlink at final destination must be rejected without modifying target
            sym_dest = models_dir / 'sub' / 'sym_dest.bin'
            sym_dest.symlink_to(sentinel_sym)
            bad_script = (
                'set -euo pipefail\n'
                'die() { printf "%s\\n" "$*" >&2; exit 1; }\n'
                f'PY="{sys.executable}"\n'
                f'SRC="{ROOT}"\n'
                f'MODELS_DIR="{models_dir}"\n'
                f'{funcs}\n'
                f'download "file://{src_payload}" "{sym_dest}" "{expected_sha}"\n'
            )
            bad_res = subprocess.run(['bash', '-c', bad_script], text=True, capture_output=True)
            self.assertNotEqual(bad_res.returncode, 0)
            self.assertIn('ссылкой', bad_res.stderr)
            self.assertEqual(sentinel_sym.read_text(encoding='utf-8'), 'outside sentinel\n')

            # SHA mismatch before publish must fail and leave dest absent
            wrong_dest = models_dir / 'sub' / 'wrong.bin'
            sha_script = (
                'set -euo pipefail\n'
                'die() { printf "%s\\n" "$*" >&2; exit 1; }\n'
                f'PY="{sys.executable}"\n'
                f'SRC="{ROOT}"\n'
                f'MODELS_DIR="{models_dir}"\n'
                f'{funcs}\n'
                f'download "file://{src_payload}" "{wrong_dest}" "{"0" * 64}"\n'
            )
            sha_res = subprocess.run(['bash', '-c', sha_script], text=True, capture_output=True)
            self.assertNotEqual(sha_res.returncode, 0)
            self.assertIn('Контрольная сумма', sha_res.stderr)
            self.assertFalse(wrong_dest.exists())
            self.assertEqual(list((models_dir / 'sub').glob('.download.*')), [])

    def test_b1_download_rejects_symlink_ancestor_above_models_dir(self):
        import hashlib

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            real_base = work / 'real_base'
            real_base.mkdir()
            sym_base = work / 'sym_base'
            sym_base.symlink_to(real_base)
            payload = work / 'payload.bin'
            payload.write_bytes(b'abc\n')
            sha = hashlib.sha256(b'abc\n').hexdigest()

            target = sym_base / 'models' / 'sub' / 'file.bin'
            res = subprocess.run(
                [sys.executable, str(ROOT / 'safe_fetch.py'), 'download', f'file://{payload}', str(target), sha],
                text=True, capture_output=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('ссылк', res.stderr)
            self.assertFalse((real_base / 'models').exists())

    def test_b2_download_parent_swap_race_detected_and_blocked(self):
        import hashlib

        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            models_dir = work / 'models'
            models_dir.mkdir()
            evil_dir = work / 'evil'
            evil_dir.mkdir()
            swapped_old = work / 'swapped_old'
            fake_bin = work / 'fake_bin'
            fake_bin.mkdir()

            payload = b'valid-model-payload\n'
            sha = hashlib.sha256(payload).hexdigest()
            payload_file = work / 'payload.bin'
            payload_file.write_bytes(payload)

            fake_curl = fake_bin / 'curl'
            fake_curl.write_text(
                f'#!/bin/sh\n'
                f'mv "{models_dir}" "{swapped_old}"\n'
                f'mv "{evil_dir}" "{models_dir}"\n'
                f'cat "{payload_file}"\n',
                encoding='utf-8',
            )
            os.chmod(fake_curl, 0o755)

            env = {**os.environ, 'PATH': f'{fake_bin}:/usr/bin:/bin'}
            dest = models_dir / 'model.bin'
            res = subprocess.run(
                [sys.executable, str(ROOT / 'safe_fetch.py'), 'download', 'https://example.invalid/m', str(dest), sha],
                env=env, text=True, capture_output=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('подменён', res.stderr)
            self.assertEqual(list(models_dir.iterdir()), [])
            self.assertEqual(list(swapped_old.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
