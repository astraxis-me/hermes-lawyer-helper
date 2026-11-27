"""Установка «Цифрового помощника Hermes» отдельным профилем Hermes (рядом с default; --force не используется).

Install the local Hermes Assistant distribution as a NEW named Hermes profile
under the normal Hermes root (~/.hermes by default). The default profile and
other profiles are never modified.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys

ROOT = Path(os.path.abspath(__file__)).parent
SKILL = 'hermes-assistant'
LAUNCHER = 'assistant'
TXN_FILE = '.upgrade-txn.json'


class _Terminated(BaseException):
    def __init__(self, signum: int):
        super().__init__(f'прервано сигналом {signum}')
        self.signum = signum


def _check_no_symlink_ancestors(path: Path, *, allow_missing: bool = False) -> Path:
    raw = os.path.expanduser(str(path))
    if any(ch in raw for ch in ('\n', '\r', '\x00')):
        raise ValueError(f'путь содержит недопустимые символы: {path}')
    if '..' in Path(raw).parts:
        raise ValueError(f'путь не должен содержать «..»: {path}')
    abs_path = Path(os.path.abspath(raw))
    parts = abs_path.parts
    if not parts or parts[0] != '/':
        raise ValueError(f'ожидается абсолютный путь: {path}')
    cur = Path('/')
    for idx, part in enumerate(parts):
        if idx > 0:
            cur = cur / part
        if not cur.exists() and not cur.is_symlink():
            if allow_missing:
                return abs_path
            raise ValueError(f'путь не существует: {cur}')
        st = cur.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f'путь или его предок является символической ссылкой, отказываюсь: {cur}')
        is_leaf = idx == len(parts) - 1
        if not is_leaf and not stat.S_ISDIR(st.st_mode):
            raise ValueError(f'предок пути не является каталогом: {cur}')
        if is_leaf and not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
            raise ValueError(f'недопустимый тип файла: {cur}')
    return abs_path


def hermes_root():
    """Корень Hermes: HERMES_HOME (если это не каталог профиля) или ~/.hermes."""
    native = (Path.home() / ('.hermes' + os.environ.get('HERMES_DATA_DIR_SUFFIX', ''))).resolve()
    raw = os.environ.get('HERMES_HOME', '')
    if not raw:
        return native, False
    home = Path(raw)
    if not home.is_absolute():
        raise ValueError('HERMES_HOME должен быть абсолютным путём')
    _check_no_symlink_ancestors(home, allow_missing=True)
    home = Path(os.path.abspath(raw))
    if len(home.parts) >= 3 and home.parent.name == 'profiles':
        # Запущено внутри профиля (<root>/profiles/<name>): корень — каталог над «profiles».
        return home.parent.parent, True
    return home, True


def _rm_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_copy(src: Path, dst: Path, tmp: Path) -> None:
    _rm_path(tmp)
    with src.open('rb') as src_fh, tmp.open('xb') as dst_fh:
        shutil.copyfileobj(src_fh, dst_fh)
        dst_fh.flush()
        os.fsync(dst_fh.fileno())
    shutil.copystat(src, tmp)
    os.replace(tmp, dst)
    _fsync_dir(dst.parent)


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.parent / f'{path.name}.tmp.{os.getpid()}'
    _rm_path(tmp)
    with tmp.open('x', encoding='utf-8') as fh:
        fh.write(json.dumps(data, sort_keys=True) + '\n')
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def _safe_name(name: object) -> str | None:
    if not isinstance(name, str) or not name or name in ('.', '..'):
        return None
    if '/' in name or '\\' in name or '\x00' in name:
        return None
    return name


def _safe_backup_name(name: object, prefix: str) -> str | None:
    safe = _safe_name(name)
    if safe is None or '.tmp.' in safe:
        return None
    if not re.fullmatch(rf'{re.escape(prefix)}\.prev\.[0-9]+', safe):
        return None
    return safe


def _validate_source_tree(root: Path, *, check_soul: bool = False) -> None:
    """Проверить отсутствие ссылок и спецфайлов в каталоге дистрибутива и всех его предках."""
    _check_no_symlink_ancestors(root)
    dist_src = root / 'distribution.yaml'
    _check_no_symlink_ancestors(dist_src)
    if not dist_src.is_file():
        raise ValueError(f'недопустимый distribution.yaml в дистрибутиве: {dist_src}')
    if check_soul:
        soul_src = root / 'SOUL.md.template'
        _check_no_symlink_ancestors(soul_src)
        if not soul_src.is_file():
            raise ValueError(f'недопустимый SOUL.md.template в дистрибутиве: {soul_src}')
    skills_root = root / 'skills'
    _check_no_symlink_ancestors(skills_root)
    if not skills_root.is_dir():
        raise ValueError(f'недопустимый каталог skills в дистрибутиве: {skills_root}')
    src_skill = skills_root / SKILL
    _check_no_symlink_ancestors(src_skill)
    if not src_skill.is_dir():
        raise ValueError(f'недопустимый каталог навыка в дистрибутиве: {src_skill}')

    trees_to_scan = [skills_root]
    for extra in ('docs', 'references'):
        candidate = root / extra
        if candidate.exists() or candidate.is_symlink():
            _check_no_symlink_ancestors(candidate)
            if candidate.is_dir():
                trees_to_scan.append(candidate)

    for tree in trees_to_scan:
        for dirpath, dirnames, filenames in os.walk(tree, followlinks=False):
            base = Path(dirpath)
            for entry_name in (*dirnames, *filenames):
                entry = base / entry_name
                st = entry.lstat()
                if stat.S_ISLNK(st.st_mode) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                    raise ValueError(f'исходный набор содержит ссылку или спецфайл: {entry}')


def _copy_tree_safe(src: Path, dst: Path) -> None:
    if src.is_symlink() or not src.is_dir():
        raise ValueError(f'исходный каталог содержит ссылку или не является каталогом: {src}')
    dst.mkdir(mode=0o755)
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        rel = Path(dirpath).relative_to(src)
        target_dir = dst / rel
        for dname in dirnames:
            s_dir = Path(dirpath) / dname
            st = s_dir.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise ValueError(f'исходный набор содержит ссылку или спецфайл: {s_dir}')
            (target_dir / dname).mkdir(mode=0o755)
        for fname in filenames:
            s_file = Path(dirpath) / fname
            st = s_file.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise ValueError(f'исходный набор содержит ссылку или спецфайл: {s_file}')
            shutil.copy2(s_file, target_dir / fname, follow_symlinks=False)


def _validate_profile_paths(profile: Path, *, check_models: bool = False) -> None:
    """Проверить каталог профиля и ключевые пути до блокировки, восстановления и записи."""
    if profile.is_symlink() or not profile.is_dir():
        raise ValueError(f'каталог профиля повреждён или является ссылкой: {profile}')
    skills_dir = profile / 'skills'
    if skills_dir.is_symlink():
        raise ValueError(f'каталог skills — символическая ссылка, отказываюсь: {skills_dir}')
    if skills_dir.exists() and not skills_dir.is_dir():
        raise ValueError(f'каталог skills повреждён: {skills_dir}')
    skill = skills_dir / SKILL
    if skill.is_symlink():
        raise ValueError(f'каталог навыка — символическая ссылка, отказываюсь: {skill}')
    dist_dst = profile / 'distribution.yaml'
    if dist_dst.is_symlink():
        raise ValueError(f'distribution.yaml — символическая ссылка, отказываюсь: {dist_dst}')
    if dist_dst.exists() and not dist_dst.is_file():
        raise ValueError(f'distribution.yaml не является обычным файлом: {dist_dst}')
    models_path = profile / '.models-path'
    if models_path.is_symlink():
        raise ValueError(f'.models-path — символическая ссылка, отказываюсь: {models_path}')
    if check_models and models_path.exists() and not models_path.is_file():
        raise ValueError(f'.models-path не является обычным файлом: {models_path}')
    soul = profile / 'SOUL.md'
    if soul.is_symlink():
        raise ValueError(f'SOUL.md — символическая ссылка, отказываюсь: {soul}')
    if soul.exists() and not soul.is_file():
        raise ValueError(f'SOUL.md не является обычным файлом: {soul}')
    runtime = profile / '.assistant-venv'
    if runtime.is_symlink():
        raise ValueError(f'.assistant-venv — символическая ссылка, отказываюсь: {runtime}')
    txn_path = profile / TXN_FILE
    if txn_path.is_symlink():
        raise ValueError(f'{TXN_FILE} — символическая ссылка, отказываюсь: {txn_path}')
    if txn_path.exists() and not txn_path.is_file():
        raise ValueError(f'{TXN_FILE} не является обычным файлом: {txn_path}')


def _acquire_profile_lock(lock_path: Path, profile_name: str) -> int:
    if lock_path.is_symlink():
        raise ValueError(f'файл блокировки — символическая ссылка, отказываюсь: {lock_path}')
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f'файл блокировки — символическая ссылка, отказываюсь: {lock_path}') from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f'файл блокировки не является обычным файлом: {lock_path}')
        if st.st_nlink != 1:
            raise ValueError(
                f'файл блокировки имеет жёсткие ссылки (nlink={st.st_nlink}), отказываюсь: {lock_path}'
            )
        if st.st_uid != os.getuid():
            raise ValueError(
                f'файл блокировки принадлежит другому пользователю (uid={st.st_uid}), отказываюсь: {lock_path}'
            )
        lst = lock_path.lstat()
        if (lst.st_dev, lst.st_ino) != (st.st_dev, st.st_ino):
            raise ValueError(f'файл блокировки был заменён во время открытия: {lock_path}')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(
                f'другое обновление или установка профиля «{profile_name}» уже выполняется (блокировка: {lock_path})'
            ) from exc
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, f'{os.getpid()}\n'.encode('ascii'))
        return fd
    except BaseException:
        os.close(fd)
        raise


def _release_profile_lock(fd: int | None) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        os.close(fd)


def _cleanup_stale_files(profile: Path, *, include_prev: bool = True) -> None:
    patterns = [
        '.distribution.yaml.tmp.*',
        '.distribution.yaml.backup-tmp.*',
        '.distribution.yaml.prev.*.tmp.*',
        '.models-path.tmp.*',
        '.models-path.backup-tmp.*',
        '.models-path.prev.*.tmp.*',
        '.SOUL.md.tmp.*',
        f'{TXN_FILE}.tmp.*',
    ]
    if include_prev:
        patterns.extend([
            '.assistant-venv.prev.*',
            '.distribution.yaml.prev.*',
            '.models-path.prev.*',
        ])
    for pattern in patterns:
        for stale in profile.glob(pattern):
            _rm_path(stale)
    skills_dir = profile / 'skills'
    if skills_dir.is_dir() and not skills_dir.is_symlink():
        skill_patterns = [f'.{SKILL}.stage.*']
        if include_prev:
            skill_patterns.append(f'.{SKILL}.prev.*')
        for pattern in skill_patterns:
            for stale in skills_dir.glob(pattern):
                _rm_path(stale)


def _has_orphaned_prev(profile: Path) -> bool:
    for pattern in ('.assistant-venv.prev.*', '.distribution.yaml.prev.*', '.models-path.prev.*'):
        for entry in profile.glob(pattern):
            if '.tmp.' not in entry.name:
                return True
    skills_dir = profile / 'skills'
    if skills_dir.is_dir() and not skills_dir.is_symlink():
        for entry in skills_dir.glob(f'.{SKILL}.prev.*'):
            if '.tmp.' not in entry.name:
                return True
    return False


def _parse_valid_txn(txn_path: Path) -> dict:
    if txn_path.is_symlink() or not txn_path.is_file():
        raise ValueError(f'повреждённый журнал обновления {txn_path}; автоматический откат отменён')
    try:
        parsed = json.loads(txn_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(
            f'повреждённый журнал обновления {txn_path}; автоматический откат отменён, проверьте профиль вручную'
        ) from exc
    expected_keys = {
        'version', 'pid', 'state',
        'had_skill', 'had_dist', 'had_venv', 'had_models_path', 'had_soul',
        'skill_backup', 'dist_backup', 'venv_backup', 'models_backup',
    }
    if type(parsed) is not dict or set(parsed.keys()) != expected_keys:
        raise ValueError(f'повреждённый журнал обновления {txn_path}; автоматический откат отменён')
    version = parsed['version']
    if type(version) is not int or version != 1:
        raise ValueError(f'неподдерживаемая версия журнала {txn_path}; автоматический откат отменён')
    state = parsed['state']
    if type(state) is not str or state not in ('in_progress', 'committed'):
        raise ValueError(f'некорректный статус журнала {txn_path}; автоматический откат отменён')
    pid = parsed['pid']
    if type(pid) is not int or pid <= 0:
        raise ValueError(f'некорректный pid в журнале {txn_path}; автоматический откат отменён')
    for flag_key in ('had_skill', 'had_dist', 'had_venv', 'had_models_path', 'had_soul'):
        if type(parsed[flag_key]) is not bool:
            raise ValueError(f'некорректное поле {flag_key} в журнале {txn_path}; автоматический откат отменён')
    expected_backups = {
        'skill_backup': f'.{SKILL}.prev.{pid}',
        'dist_backup': f'.distribution.yaml.prev.{pid}',
        'venv_backup': f'.assistant-venv.prev.{pid}',
        'models_backup': f'.models-path.prev.{pid}',
    }
    for key, expected in expected_backups.items():
        if type(parsed[key]) is not str or parsed[key] != expected:
            raise ValueError(f'некорректное имя backup {key} в журнале {txn_path}; автоматический откат отменён')
    return parsed


def _parse_valid_fresh_txn(txn_path: Path, profile_name: str) -> dict:
    if txn_path.is_symlink() or not txn_path.is_file():
        raise ValueError(f'повреждённый журнал первичной установки {txn_path}; восстановление отменено')
    try:
        parsed = json.loads(txn_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'повреждённый журнал первичной установки {txn_path}; восстановление отменено') from exc
    expected_keys = {'version', 'kind', 'pid', 'profile', 'state'}
    if type(parsed) is not dict or set(parsed.keys()) != expected_keys:
        raise ValueError(f'повреждённый журнал первичной установки {txn_path}; восстановление отменено')
    if type(parsed['version']) is not int or parsed['version'] != 1:
        raise ValueError(f'неподдерживаемая версия журнала {txn_path}')
    if type(parsed['kind']) is not str or parsed['kind'] != 'fresh_install':
        raise ValueError(f'некорректный тип журнала {txn_path}')
    if type(parsed['pid']) is not int or parsed['pid'] <= 0:
        raise ValueError(f'некорректный pid в журнале {txn_path}')
    if type(parsed['profile']) is not str or parsed['profile'] != profile_name:
        raise ValueError(f'некорректное имя профиля в журнале {txn_path}')
    if type(parsed['state']) is not str or parsed['state'] not in ('in_progress', 'committed'):
        raise ValueError(f'некорректный статус журнала {txn_path}')
    return parsed


def _rollback_from_txn(profile: Path, txn: dict) -> bool:
    skills_dir = profile / 'skills'
    skill = skills_dir / SKILL
    runtime = profile / '.assistant-venv'
    dist_dst = profile / 'distribution.yaml'
    models_path = profile / '.models-path'
    soul_path = profile / 'SOUL.md'
    restored = False

    models_backup_name = _safe_backup_name(txn.get('models_backup'), '.models-path')
    models_backup = (profile / models_backup_name) if models_backup_name else None
    if models_backup is not None and (models_backup.exists() or models_backup.is_symlink()) and not models_path.is_symlink():
        if not models_backup.is_symlink():
            os.replace(models_backup, models_path)
            restored = True
    elif txn.get('had_models_path') is False and models_path.exists() and not models_path.is_symlink():
        _rm_path(models_path)
        restored = True

    if txn.get('had_soul') is False and soul_path.exists() and not soul_path.is_symlink():
        _rm_path(soul_path)
        restored = True

    venv_backup_name = _safe_backup_name(txn.get('venv_backup'), '.assistant-venv')
    venv_backup = (profile / venv_backup_name) if venv_backup_name else None
    if venv_backup is not None and venv_backup.exists() and not venv_backup.is_symlink() and not runtime.is_symlink():
        _rm_path(runtime)
        os.replace(venv_backup, runtime)
        restored = True
    elif txn.get('had_venv') is False and runtime.exists() and not runtime.is_symlink():
        _rm_path(runtime)
        restored = True

    skill_backup_name = _safe_backup_name(txn.get('skill_backup'), f'.{SKILL}')
    skill_backup = (skills_dir / skill_backup_name) if (
        skill_backup_name and skills_dir.is_dir() and not skills_dir.is_symlink()
    ) else None
    if skill_backup is not None and skill_backup.exists() and not skill_backup.is_symlink() and not skill.is_symlink():
        _rm_path(skill)
        os.replace(skill_backup, skill)
        restored = True
    elif txn.get('had_skill') is False and skill.exists() and not skill.is_symlink():
        _rm_path(skill)
        restored = True

    dist_backup_name = _safe_backup_name(txn.get('dist_backup'), '.distribution.yaml')
    dist_backup = (profile / dist_backup_name) if dist_backup_name else None
    if dist_backup is not None and dist_backup.exists() and not dist_backup.is_symlink() and not dist_dst.is_symlink():
        os.replace(dist_backup, dist_dst)
        restored = True
    elif txn.get('had_dist') is False and dist_dst.exists() and not dist_dst.is_symlink():
        _rm_path(dist_dst)
        restored = True

    return restored


def _recover_orphaned_backups(profile: Path) -> None:
    """Восстановить резервные копии строго по валидному журналу транзакции и убрать временные хвосты."""
    _validate_profile_paths(profile)
    txn_path = profile / TXN_FILE
    if txn_path.exists() or txn_path.is_symlink():
        txn = _parse_valid_txn(txn_path)
        if txn['state'] == 'committed':
            _cleanup_stale_files(profile, include_prev=True)
            _rm_path(txn_path)
            return
        restored = _rollback_from_txn(profile, txn)
        if restored:
            print(f'Восстановлено прежнее состояние после прерванного обновления: {profile}')
        _cleanup_stale_files(profile, include_prev=True)
        _rm_path(txn_path)
        return

    if _has_orphaned_prev(profile):
        raise ValueError(
            f'обнаружены резервные копии без журнала транзакции {TXN_FILE}; '
            f'автоматическое восстановление отменено, проверьте профиль вручную: {profile}'
        )
    _cleanup_stale_files(profile, include_prev=False)


def _recover_fresh_install(profiles_dir: Path, profile: Path, name: str) -> bool:
    fresh_txn_path = profiles_dir / f'.{name}.install-txn.json'
    if not (fresh_txn_path.exists() or fresh_txn_path.is_symlink()):
        return False
    txn = _parse_valid_fresh_txn(fresh_txn_path, name)
    if txn['state'] == 'committed':
        _rm_path(fresh_txn_path)
        return False
    if profile.is_symlink():
        raise ValueError(f'каталог профиля — символическая ссылка, отказываюсь: {profile}')
    if profile.exists():
        _rm_path(profile)
        print(f'Удалён незавершённый профиль после прерванной первичной установки: {profile}')
    _rm_path(fresh_txn_path)
    return True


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
    _validate_source_tree(root)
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
    dist_backup_tmp = profile / f'.distribution.yaml.backup-tmp.{pid}'
    dist_tmp = profile / f'.distribution.yaml.tmp.{pid}'
    for stale in (stage, skill_backup, dist_backup, dist_backup_tmp, dist_tmp):
        _rm_path(stale)
    had_skill = skill.exists()
    had_dist = dist_dst.is_file()
    swapped_skill = False
    try:
        _copy_tree_safe(src_skill, stage)
        if had_dist:
            _atomic_copy(dist_dst, dist_backup, dist_backup_tmp)
        merged_manifest = _merge_manifest(root / 'distribution.yaml', dist_dst)
        if had_skill:
            os.replace(skill, skill_backup)
            swapped_skill = True
        os.replace(stage, skill)
        with dist_tmp.open('x', encoding='utf-8') as out:
            out.write(merged_manifest)
            out.flush()
            os.fsync(out.fileno())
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
        _rm_path(dist_backup_tmp)
        _rm_path(dist_tmp)


def _check_target_profile(
    profiles_dir: Path, profile: Path, *, reuse_existing: bool, check_models: bool,
    allow_fresh_txn_dir: bool = False,
) -> None:
    _check_no_symlink_ancestors(profiles_dir, allow_missing=True)
    if profiles_dir.is_symlink():
        raise ValueError('каталог profiles — символическая ссылка, отказываюсь')
    if profiles_dir.exists() and not profiles_dir.is_dir():
        raise ValueError(f'каталог profiles повреждён: {profiles_dir}')
    if profile.is_symlink():
        raise ValueError(f'каталог профиля — символическая ссылка, отказываюсь: {profile}')
    exists = profile.exists()
    if reuse_existing:
        if not exists:
            if allow_fresh_txn_dir:
                return
            raise ValueError(f'профиль не найден: {profile}')
        _validate_profile_paths(profile, check_models=check_models)
    else:
        if exists and not allow_fresh_txn_dir:
            raise ValueError(
                f'профиль уже существует: {profile} (другое имя: --name; достроить окружение: --reuse-existing)'
            )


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
        profiles_dir = home / 'profiles'
        profile = profiles_dir / args.name
        fresh_txn_path = profiles_dir / f'.{args.name}.install-txn.json'
        has_fresh_txn = fresh_txn_path.exists() or fresh_txn_path.is_symlink()
        _check_target_profile(
            profiles_dir, profile, reuse_existing=args.reuse_existing,
            check_models=args.models_dir is not None, allow_fresh_txn_dir=has_fresh_txn,
        )
        if args.wheelhouse is not None and not args.wheelhouse.is_dir():
            raise ValueError('wheelhouse должен быть существующим каталогом')
        resolved_models_dir = None
        if args.models_dir is not None:
            models_abs = _check_no_symlink_ancestors(args.models_dir, allow_missing=False)
            if not models_abs.is_dir():
                raise ValueError(f'каталог моделей не найден или не является каталогом: {models_abs}')
            if models_abs.lstat().st_uid != os.getuid():
                raise ValueError(f'каталог моделей принадлежит другому пользователю: {models_abs}')
            resolved_models_dir = str(models_abs)
        _validate_source_tree(ROOT, check_soul=args.activate_soul)
        template = (ROOT / 'SOUL.md.template').read_bytes() if args.activate_soul else None

        profiles_dir.mkdir(parents=True, exist_ok=True)
        lock_path = profiles_dir / f'.{args.name}.bootstrap.lock'
        lock_fd = _acquire_profile_lock(lock_path, args.name)

        prev_handlers = {}
        handled_sigs = [sig for sig in (getattr(signal, 'SIGTERM', None), getattr(signal, 'SIGHUP', None))
                        if sig is not None]

        def _on_term(signum, _frame):
            raise _Terminated(signum)

        for sig in handled_sigs:
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _on_term)

        skill_backup = None
        dist_backup = None
        venv_backup = None
        models_backup = None
        models_tmp = None
        models_backup_tmp = None
        soul_tmp = None
        txn_path = None
        txn_data = None
        fresh_txn_data = None
        fresh_install_active = False
        skill = profile / 'skills' / SKILL
        runtime = profile / '.assistant-venv'
        try:
            recovered_fresh = _recover_fresh_install(profiles_dir, profile, args.name)
            effective_reuse = args.reuse_existing and not recovered_fresh
            _check_target_profile(
                profiles_dir, profile, reuse_existing=effective_reuse, check_models=args.models_dir is not None
            )
            pid = os.getpid()
            if effective_reuse:
                _recover_orphaned_backups(profile)

            try:
                if not effective_reuse:
                    fresh_txn_data = {
                        'version': 1,
                        'kind': 'fresh_install',
                        'pid': pid,
                        'profile': args.name,
                        'state': 'in_progress',
                    }
                    _write_json_atomic(fresh_txn_path, fresh_txn_data)
                    fresh_install_active = True
                    hermes = os.environ.get('HERMES_ASSISTANT_HERMES', 'hermes')
                    env = dict(os.environ)
                    if explicit:
                        env['HERMES_HOME'] = str(home)
                    install = [hermes, 'profile', 'install', str(ROOT), '--name', args.name]
                    if args.yes:
                        install.append('--yes')
                    subprocess.run(install, env=env, check=True)
                    _validate_profile_paths(profile, check_models=args.models_dir is not None)
                else:
                    txn_path = profile / TXN_FILE
                    txn_data = {
                        'version': 1,
                        'pid': pid,
                        'state': 'in_progress',
                        'had_skill': skill.exists(),
                        'had_dist': (profile / 'distribution.yaml').is_file(),
                        'had_venv': runtime.exists(),
                        'had_models_path': (profile / '.models-path').exists(),
                        'had_soul': (profile / 'SOUL.md').exists(),
                        'skill_backup': f'.{SKILL}.prev.{pid}',
                        'dist_backup': f'.distribution.yaml.prev.{pid}',
                        'venv_backup': f'.assistant-venv.prev.{pid}',
                        'models_backup': f'.models-path.prev.{pid}',
                    }
                    _write_json_atomic(txn_path, txn_data)
                    skill_backup, dist_backup = sync_distribution(ROOT, profile, keep_backup=True)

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
                    if runtime.is_symlink():
                        raise ValueError(f'.assistant-venv — символическая ссылка, отказываюсь: {runtime}')
                    if runtime.exists():
                        venv_backup = profile / f'.assistant-venv.prev.{os.getpid()}'
                        _rm_path(venv_backup)
                        print(f'Сохраняю прежнее окружение для отката и собираю новое: {runtime}')
                        os.replace(runtime, venv_backup)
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
                    with ready_marker.open('w', encoding='utf-8') as fh:
                        fh.write(lock_hash + '\n')
                        fh.flush()
                        os.fsync(fh.fileno())
                if resolved_models_dir is not None:
                    models_path = profile / '.models-path'
                    if models_path.is_symlink():
                        raise ValueError(f'.models-path — символическая ссылка, отказываюсь: {models_path}')
                    if models_path.is_file():
                        models_backup = profile / f'.models-path.prev.{os.getpid()}'
                        models_backup_tmp = profile / f'.models-path.backup-tmp.{os.getpid()}'
                        _atomic_copy(models_path, models_backup, models_backup_tmp)
                        models_backup_tmp = None
                    elif models_path.exists():
                        raise ValueError(f'.models-path не является обычным файлом: {models_path}')
                    models_tmp = profile / f'.models-path.tmp.{os.getpid()}'
                    _rm_path(models_tmp)
                    with models_tmp.open('x', encoding='utf-8') as out:
                        out.write(resolved_models_dir + '\n')
                        out.flush()
                        os.fsync(out.fileno())
                    os.replace(models_tmp, models_path)
                    models_tmp = None
                if template is not None:
                    soul = profile / 'SOUL.md'
                    if soul.is_symlink():
                        raise ValueError(f'SOUL.md — символическая ссылка, отказываюсь: {soul}')
                    if soul.exists():
                        if not soul.is_file():
                            raise ValueError(f'SOUL.md не является обычным файлом: {soul}')
                        print(f'SOUL.md уже есть, не трогаю: {soul}')
                    else:
                        soul_tmp = profile / f'.SOUL.md.tmp.{os.getpid()}'
                        _rm_path(soul_tmp)
                        with soul_tmp.open('xb') as out:
                            out.write(template)
                            out.flush()
                            os.fsync(out.fileno())
                        try:
                            os.link(soul_tmp, soul)
                        except FileExistsError:
                            print(f'SOUL.md уже есть, не трогаю: {soul}')
                        except OSError as exc:
                            if exc.errno not in (errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM):
                                raise
                            if soul.exists():
                                print(f'SOUL.md уже есть, не трогаю: {soul}')
                            else:
                                os.replace(soul_tmp, soul)
                        _rm_path(soul_tmp)
                        soul_tmp = None
                        _fsync_dir(profile)
                if fresh_install_active and fresh_txn_data is not None:
                    for sig in (*handled_sigs, signal.SIGINT):
                        signal.signal(sig, signal.SIG_IGN)
                    fresh_txn_data['state'] = 'committed'
                    _write_json_atomic(fresh_txn_path, fresh_txn_data)
                if txn_data is not None and txn_path is not None:
                    for sig in (*handled_sigs, signal.SIGINT):
                        signal.signal(sig, signal.SIG_IGN)
                    txn_data['state'] = 'committed'
                    _write_json_atomic(txn_path, txn_data)
            except BaseException:
                for sig in (*handled_sigs, signal.SIGINT):
                    signal.signal(sig, signal.SIG_IGN)
                restored = False
                if models_tmp is not None:
                    _rm_path(models_tmp)
                if models_backup_tmp is not None:
                    _rm_path(models_backup_tmp)
                if soul_tmp is not None:
                    _rm_path(soul_tmp)
                if fresh_install_active:
                    if profile.exists() and not profile.is_symlink():
                        _rm_path(profile)
                        print('hermes-assistant: установка не удалась, незавершённый профиль удалён.',
                              file=sys.stderr)
                    _rm_path(fresh_txn_path)
                elif txn_data is not None:
                    restored = _rollback_from_txn(profile, txn_data)
                    _cleanup_stale_files(profile)
                    if txn_path is not None:
                        _rm_path(txn_path)
                if restored:
                    print('hermes-assistant: обновление не удалось, прежние файлы и окружение восстановлены.',
                          file=sys.stderr)
                raise
            for leftover in (venv_backup, skill_backup, dist_backup, models_backup):
                if leftover is not None:
                    _rm_path(leftover)
            if txn_path is not None:
                _rm_path(txn_path)
            if fresh_install_active:
                _rm_path(fresh_txn_path)
            print(f'Цифровой помощник Hermes установлен: {skill / LAUNCHER}')
        finally:
            for sig, prev in prev_handlers.items():
                signal.signal(sig, prev)
            _release_profile_lock(lock_fd)
    except _Terminated as exc:
        print(f'hermes-assistant: {exc}', file=sys.stderr)
        sys.exit(128 + exc.signum)
    except KeyboardInterrupt:
        print('hermes-assistant: прервано пользователем.', file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'hermes-assistant: {exc}\n')


if __name__ == '__main__':
    main()
