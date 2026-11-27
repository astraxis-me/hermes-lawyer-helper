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


def _rm_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _parse_yaml_blocks(text: str) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    key: str | None = None
    buf: list[str] = []
    for line in text.splitlines(keepends=True):
        match = re.match(r'^([A-Za-z0-9_-]+):', line)
        if match:
            if key is not None:
                blocks.append((key, ''.join(buf)))
            key = match.group(1)
            buf = [line]
        elif key is not None:
            buf.append(line)
    if key is not None:
        blocks.append((key, ''.join(buf)))
    return blocks


def _merge_manifest(src_manifest: Path, existing_manifest: Path) -> str:
    src_text = src_manifest.read_text(encoding='utf-8')
    if not existing_manifest.is_file():
        return src_text
    src_blocks = _parse_yaml_blocks(src_text)
    old_blocks = _parse_yaml_blocks(existing_manifest.read_text(encoding='utf-8'))
    old_map = dict(old_blocks)
    src_keys = {k for k, _ in src_blocks}
    merged: list[str] = []
    for key, block in src_blocks:
        chosen = old_map['name'] if key == 'name' and 'name' in old_map else block
        merged.append(chosen if chosen.endswith('\n') else chosen + '\n')
    for key, block in old_blocks:
        if key not in src_keys:
            merged.append(block if block.endswith('\n') else block + '\n')
    return ''.join(merged)


def sync_distribution(
    root: Path, profile: Path, *, keep_backup: bool = False
) -> tuple[Path | None, Path | None]:
    """Обновить файлы дистрибутива в профиле, сохраняя SOUL.md, конфиги и метаданные источника."""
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
        return None, None
    dist_dst = profile / 'distribution.yaml'
    if dist_dst.is_symlink():
        raise ValueError(f'distribution.yaml — символическая ссылка, отказываюсь: {dist_dst}')
    pid = os.getpid()
    stage = skills_dir / f'.{SKILL}.stage.{pid}'
    skill_backup = skills_dir / f'.{SKILL}.prev.{pid}'
    dist_backup = profile / f'.distribution.yaml.prev.{pid}'
    dist_tmp = profile / f'.distribution.yaml.tmp.{pid}'
    for stale in (stage, skill_backup, dist_backup, dist_tmp):
        _rm_path(stale)
    had_skill = skill.exists()
    had_dist = dist_dst.is_file()
    swapped_skill = False
    try:
        shutil.copytree(src_skill, stage, symlinks=False)
        if had_dist:
            shutil.copy2(dist_dst, dist_backup)
        merged_manifest = _merge_manifest(root / 'distribution.yaml', dist_dst)
        if had_skill:
            os.replace(skill, skill_backup)
            swapped_skill = True
        os.replace(stage, skill)
        dist_tmp.write_text(merged_manifest, encoding='utf-8')
        os.replace(dist_tmp, dist_dst)
        if not keep_backup:
            _rm_path(skill_backup)
            _rm_path(dist_backup)
            return None, None
        return (skill_backup if had_skill else None, dist_backup if had_dist else None)
    except BaseException:
        if swapped_skill and skill_backup.exists():
            _rm_path(skill)
            os.replace(skill_backup, skill)
        if had_dist and dist_backup.exists():
            os.replace(dist_backup, dist_dst)
        _rm_path(dist_backup)
        raise
    finally:
        _rm_path(stage)
        _rm_path(dist_tmp)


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
        skill_backup = None
        dist_backup = None
        venv_backup = None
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
            skill_backup, dist_backup = sync_distribution(ROOT, profile, keep_backup=True)
        skill = profile / 'skills' / SKILL
        runtime = profile / '.assistant-venv'
        try:
            if not (skill / LAUNCHER).is_file():
                raise ValueError('Hermes не положил файлы помощника в ожидаемое место: ' + str(skill))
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
                if runtime.is_dir() and not runtime.is_symlink() and py.exists():
                    venv_backup = profile / f'.assistant-venv.prev.{os.getpid()}'
                    _rm_path(venv_backup)
                    print(f'Сохраняю прежнее окружение для отката и собираю новое: {runtime}')
                    os.replace(runtime, venv_backup)
                elif runtime.exists() or runtime.is_symlink():
                    print(f'Пересобираю незавершённое или устаревшее окружение: {runtime}')
                    _rm_path(runtime)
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
        except BaseException:
            restored = False
            if venv_backup is not None and venv_backup.exists():
                _rm_path(runtime)
                os.replace(venv_backup, runtime)
                restored = True
            elif args.reuse_existing and runtime.exists() and not (runtime / '.ready').is_file():
                _rm_path(runtime)
            if skill_backup is not None and skill_backup.exists():
                _rm_path(skill)
                os.replace(skill_backup, skill)
                restored = True
            if dist_backup is not None and dist_backup.exists():
                os.replace(dist_backup, profile / 'distribution.yaml')
                restored = True
            if restored:
                print('hermes-assistant: обновление не удалось, прежние файлы и окружение восстановлены.',
                      file=sys.stderr)
            raise
        for leftover in (venv_backup, skill_backup, dist_backup):
            if leftover is not None:
                _rm_path(leftover)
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
