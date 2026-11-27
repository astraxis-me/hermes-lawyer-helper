"""Установка «Цифрового помощника Hermes» отдельным профилем Hermes (рядом с default; --force не используется).

Install the local Hermes Assistant distribution as a NEW named Hermes profile
under the normal Hermes root (~/.hermes by default). The default profile and
other profiles are never modified.
"""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
SKILL = 'hermes-assistant'
LAUNCHER = 'assistant'


def hermes_root():
    """Корень Hermes: HERMES_HOME (если это не каталог профиля) или ~/.hermes."""
    native = (Path.home() / ('.hermes' + os.environ.get('HERMES_DATA_DIR_SUFFIX', ''))).resolve()
    raw = os.environ.get('HERMES_HOME', '')
    if not raw:
        return native, False
    home = Path(raw)
    if not home.is_absolute():
        raise ValueError('HERMES_HOME должен быть абсолютным путём')
    home = home.resolve()
    if len(home.parts) >= 3 and home.parent.name == 'profiles':
        # Запущено внутри профиля (<root>/profiles/<name>): корень — каталог над «profiles».
        return home.parent.parent, True
    return home, True


def sync_distribution(root: Path, profile: Path) -> None:
    """Обновить файлы дистрибутива в профиле, не затрагивая SOUL.md и пользовательские данные."""
    if profile.is_symlink() or not profile.is_dir():
        raise ValueError(f'каталог профиля повреждён или является ссылкой: {profile}')
    src_skill = root / 'skills' / SKILL
    if not (src_skill / LAUNCHER).is_file():
        raise ValueError(f'в дистрибутиве отсутствует лаунчер: {src_skill / LAUNCHER}')
    skills_dir = profile / 'skills'
    if skills_dir.is_symlink():
        raise ValueError(f'каталог skills — символическая ссылка, отказываюсь: {skills_dir}')
    skills_dir.mkdir(mode=0o755, exist_ok=True)
    skill = skills_dir / SKILL
    if skill.is_symlink():
        raise ValueError(f'каталог навыка — символическая ссылка, отказываюсь: {skill}')
    if skill.exists() and src_skill.resolve() == skill.resolve():
        return
    pid = os.getpid()
    stage = skills_dir / f'.{SKILL}.stage.{pid}'
    backup = skills_dir / f'.{SKILL}.prev.{pid}'
    for stale in (stage, backup):
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
        elif stale.exists() or stale.is_symlink():
            stale.unlink()
    try:
        shutil.copytree(src_skill, stage, symlinks=False)
        had_skill = skill.exists()
        if had_skill:
            os.replace(skill, backup)
        try:
            os.replace(stage, skill)
        except OSError:
            if had_skill and backup.exists() and not skill.exists():
                os.replace(backup, skill)
            raise
        if had_skill and backup.exists():
            shutil.rmtree(backup)
    finally:
        if stage.is_dir() and not stage.is_symlink():
            shutil.rmtree(stage, ignore_errors=True)
        elif stage.exists() or stage.is_symlink():
            stage.unlink(missing_ok=True)
    dist_dst = profile / 'distribution.yaml'
    if dist_dst.is_symlink():
        raise ValueError(f'distribution.yaml — символическая ссылка, отказываюсь: {dist_dst}')
    dist_tmp = profile / f'.distribution.yaml.tmp.{pid}'
    try:
        shutil.copy2(root / 'distribution.yaml', dist_tmp)
        os.replace(dist_tmp, dist_dst)
    finally:
        dist_tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', default='hermes-assistant', help='имя нового профиля (по умолчанию hermes-assistant)')
    parser.add_argument('--activate-soul', action='store_true', help='скопировать SOUL.md.template в SOUL.md нового профиля')
    parser.add_argument('--yes', action='store_true', help='не спрашивать подтверждение у hermes profile install')
    parser.add_argument('--wheelhouse', type=Path, help='ставить зависимости офлайн из этого каталога')
    parser.add_argument('--models-dir', type=Path, help='каталог с моделями речи (запоминается для лаунчера)')
    parser.add_argument('--reuse-existing', action='store_true',
                        help='профиль уже установлен: не вызывать hermes profile install, только достроить окружение')
    parser.add_argument('--print-root', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.print_root:
            print(hermes_root()[0])
            return
        if (platform.python_implementation() != 'CPython' or sys.version_info[:2] != (3, 11)
                or sys.platform != 'linux' or platform.machine() != 'x86_64'):
            raise ValueError('нужен CPython 3.11 на Linux x86-64 (glibc)')
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', args.name) or args.name == 'default':
            raise ValueError('имя профиля: строчные буквы, цифры и дефисы, не «default»')
        home, explicit = hermes_root()
        if (home / 'profiles').is_symlink():
            raise ValueError('каталог profiles — символическая ссылка, отказываюсь')
        profile = home / 'profiles' / args.name
        exists = profile.exists() or profile.is_symlink()
        if exists and not args.reuse_existing:
            raise ValueError(f'профиль уже существует: {profile} (другое имя: --name; достроить окружение: --reuse-existing)')
        if args.reuse_existing and not exists:
            raise ValueError(f'профиль не найден: {profile}')
        if args.wheelhouse is not None and not args.wheelhouse.is_dir():
            raise ValueError('wheelhouse должен быть существующим каталогом')
        template = (ROOT / 'SOUL.md.template').read_bytes() if args.activate_soul else None
        if not (ROOT / 'distribution.yaml').is_file():
            raise ValueError('запускайте из распакованного дистрибутива (distribution.yaml в корне)')
        if not args.reuse_existing:
            hermes = os.environ.get('HERMES_ASSISTANT_HERMES', 'hermes')
            env = dict(os.environ)
            if explicit:
                env['HERMES_HOME'] = str(home)
            install = [hermes, 'profile', 'install', str(ROOT), '--name', args.name]
            if args.yes:
                install.append('--yes')
            subprocess.run(install, env=env, check=True)
        else:
            sync_distribution(ROOT, profile)
        skill = profile / 'skills' / SKILL
        if not (skill / LAUNCHER).is_file():
            raise ValueError('Hermes не положил файлы помощника в ожидаемое место: ' + str(skill))
        runtime = profile / '.assistant-venv'
        lockfile = skill / 'requirements.lock'
        lock_hash = hashlib.sha256(lockfile.read_bytes()).hexdigest()
        ready_marker = runtime / '.ready'
        py = runtime / 'bin' / 'python'
        marker_text = None
        if ready_marker.is_file():
            try:
                marker_text = ready_marker.read_text(encoding='utf-8').strip()
            except (OSError, UnicodeDecodeError):
                marker_text = None
        venv_ready = (
            py.exists()
            and os.access(py, os.X_OK)
            and marker_text == lock_hash
        )
        if venv_ready:
            print(f'Окружение уже есть: {runtime}')
        else:
            if runtime.exists() or runtime.is_symlink():
                print(f'Пересобираю незавершённое или устаревшее окружение: {runtime}')
                if runtime.is_dir() and not runtime.is_symlink():
                    shutil.rmtree(runtime)
                else:
                    runtime.unlink()
            runtime.mkdir(mode=0o700, exist_ok=True)
            subprocess.run([sys.executable, '-I', '-m', 'venv', runtime], check=True)
            pip = [py, '-I', '-m', 'pip', '--isolated', '--no-cache-dir', '--disable-pip-version-check']
            source = (['--no-index', '--find-links', str(args.wheelhouse.resolve())] if args.wheelhouse else
                      ['--index-url', 'https://pypi.org/simple',
                       '--extra-index-url', 'https://download.pytorch.org/whl/cpu'])
            pip_env = {**os.environ, 'PIP_CONFIG_FILE': os.devnull}
            subprocess.run([*pip, 'install', '--require-hashes', '--only-binary=:all:', *source,
                            '-r', lockfile], env=pip_env, check=True)
            subprocess.run([*pip, 'check'], env=pip_env, check=True)
            ready_marker.write_text(lock_hash + '\n', encoding='utf-8')
        if args.models_dir is not None:
            (profile / '.models-path').write_text(str(args.models_dir.resolve()) + '\n', encoding='utf-8')
        if template is not None:
            soul = profile / 'SOUL.md'
            if soul.exists():
                print(f'SOUL.md уже есть, не трогаю: {soul}')
            else:
                with soul.open('xb') as out:
                    out.write(template)
        print(f'Цифровой помощник Hermes установлен: {skill / LAUNCHER}')
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'hermes-assistant: {exc}\n')


if __name__ == '__main__':
    main()
