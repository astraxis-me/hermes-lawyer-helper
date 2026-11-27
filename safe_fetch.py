"""Dirfd-pinned ancestor-safe downloads and archive extraction for install.sh."""
from __future__ import annotations

import argparse
import errno
import hashlib
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tarfile

_O_DIRECTORY = getattr(os, 'O_DIRECTORY', 0)
_O_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_O_CLOEXEC = getattr(os, 'O_CLOEXEC', 0)
_O_ANCESTOR = getattr(os, 'O_SEARCH', getattr(os, 'O_PATH', os.O_RDONLY))


def _check_raw_path(path: Path) -> Path:
    raw = os.path.expanduser(str(path))
    if any(ch in raw for ch in ('\n', '\r', '\x00')):
        raise ValueError(f'путь содержит недопустимые символы: {path}')
    if '..' in Path(raw).parts:
        raise ValueError(f'путь не должен содержать «..»: {path}')
    return Path(os.path.abspath(raw))


def open_dir_pinned(path: Path, *, create_missing: bool = False, mode: int = 0o700) -> tuple[int, os.stat_result]:
    """Walk path from '/' using O_NOFOLLOW|O_DIRECTORY at every component and return (dir_fd, fstat)."""
    abs_path = _check_raw_path(path)
    parts = abs_path.parts
    if not parts or parts[0] != '/':
        raise ValueError(f'ожидается абсолютный путь: {path}')
    cur_fd = os.open('/', _O_ANCESTOR | _O_DIRECTORY | _O_CLOEXEC)
    uid = os.getuid()
    try:
        for idx, part in enumerate(parts[1:], 1):
            is_leaf = idx == len(parts) - 1
            open_mode = os.O_RDONLY if is_leaf else _O_ANCESTOR
            created = False
            try:
                next_fd = os.open(part, open_mode | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=cur_fd)
            except FileNotFoundError:
                if not create_missing:
                    raise ValueError(f'каталог не существует: {path}') from None
                try:
                    os.mkdir(part, mode, dir_fd=cur_fd)
                    created = True
                except FileExistsError:
                    pass
                try:
                    next_fd = os.open(part, open_mode | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=cur_fd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise ValueError(
                            f'обнаружена символическая ссылка или не-каталог на пути {path}: {part}'
                        ) from exc
                    raise
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ValueError(
                        f'обнаружена символическая ссылка или не-каталог на пути {path}: {part}'
                    ) from exc
                raise

            try:
                st = os.fstat(next_fd)
            except BaseException:
                os.close(next_fd)
                raise
            if not stat.S_ISDIR(st.st_mode):
                os.close(next_fd)
                raise ValueError(f'элемент пути не является каталогом: {part}')
            if (is_leaf or created) and st.st_uid != uid:
                os.close(next_fd)
                raise ValueError(f'каталог принадлежит другому пользователю (uid={st.st_uid}): {path}')
            if not is_leaf and st.st_uid not in (0, uid):
                os.close(next_fd)
                raise ValueError(f'предок пути принадлежит чужому пользователю (uid={st.st_uid}): {part}')
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd, os.fstat(cur_fd)
    except BaseException:
        os.close(cur_fd)
        raise


def _check_dest_entry(dir_fd: int, name: str, label: Path) -> None:
    if not name or name in ('.', '..') or '/' in name or '\\' in name or '\x00' in name:
        raise ValueError(f'некорректное имя файла назначения: {label}')
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f'целевой путь является символической ссылкой, отказываюсь: {label}')
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f'целевой путь не является обычным файлом: {label}')


def _hash_fd(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    with os.fdopen(os.dup(fd), 'rb') as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _create_temp_fd(dir_fd: int, prefix: str) -> tuple[int, str]:
    for _ in range(16):
        name = f'{prefix}.{os.getpid()}.{secrets.token_hex(6)}'
        try:
            fd = os.open(
                name,
                os.O_CREAT | os.O_EXCL | os.O_RDWR | _O_NOFOLLOW | _O_CLOEXEC,
                0o600,
                dir_fd=dir_fd,
            )
            return fd, name
        except FileExistsError:
            continue
    raise OSError('не удалось создать уникальный временный файл')


def _curl_into_fd(url: str, tmp_fd: int, *, progress: bool) -> None:
    import time

    bar = '--progress-bar' if progress else '-sS'
    cmd = ['curl', '-fL', bar, url]
    last_exc: subprocess.CalledProcessError | None = None
    for attempt in range(4):
        os.ftruncate(tmp_fd, 0)
        os.lseek(tmp_fd, 0, os.SEEK_SET)
        try:
            subprocess.run(cmd, stdout=tmp_fd, check=True)
            last_exc = None
            break
        except subprocess.CalledProcessError as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(1 if url.startswith('file://') else 3)
    if last_exc is not None:
        raise last_exc
    os.fsync(tmp_fd)
    fst = os.fstat(tmp_fd)
    if not stat.S_ISREG(fst.st_mode) or fst.st_nlink != 1 or fst.st_uid != os.getuid():
        raise ValueError('временный файл загрузки повреждён или подменён')


def _verify_same_dir(dir_path: Path, expected_st: os.stat_result) -> None:
    recheck_fd, recheck_st = open_dir_pinned(dir_path, create_missing=False)
    os.close(recheck_fd)
    if (recheck_st.st_dev, recheck_st.st_ino) != (expected_st.st_dev, expected_st.st_ino):
        raise ValueError(f'каталог назначения был подменён во время операции: {dir_path}')


def download_file(url: str, dest: Path, expected_sha: str | None = None, *, progress: bool = False) -> None:
    dir_fd, pinned_st = open_dir_pinned(dest.parent, create_missing=True, mode=0o700)
    tmp_fd = None
    tmp_name = None
    try:
        _check_dest_entry(dir_fd, dest.name, dest)
        tmp_fd, tmp_name = _create_temp_fd(dir_fd, '.download')
        _curl_into_fd(url, tmp_fd, progress=progress)
        if expected_sha:
            actual_sha = _hash_fd(tmp_fd)
            if actual_sha != expected_sha:
                raise ValueError(f'Контрольная сумма загруженного файла не совпала: {dest}')
        os.close(tmp_fd)
        tmp_fd = None
        _verify_same_dir(dest.parent, pinned_st)
        _check_dest_entry(dir_fd, dest.name, dest)
        os.replace(tmp_name, dest.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_name = None
        os.fsync(dir_fd)
    finally:
        if tmp_fd is not None:
            os.close(tmp_fd)
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)


def extract_segmentation(
    url: str, models_dir: Path, archive_sha: str, model_sha: str, *, progress: bool = False
) -> None:
    models_fd, models_st = open_dir_pinned(models_dir, create_missing=True, mode=0o700)
    arc_fd = None
    arc_name = None
    seg_fd = None
    model_tmp_fd = None
    model_tmp_name = None
    lic_tmp_fd = None
    lic_tmp_name = None
    sub_name = 'sherpa-onnx-pyannote-segmentation-3-0'
    try:
        arc_fd, arc_name = _create_temp_fd(models_fd, '.seg-archive')
        _curl_into_fd(url, arc_fd, progress=progress)
        if _hash_fd(arc_fd) != archive_sha:
            raise ValueError('Контрольная сумма архива segmentation не совпала.')
        os.lseek(arc_fd, 0, os.SEEK_SET)
        model_bytes = None
        license_bytes = None
        with os.fdopen(os.dup(arc_fd), 'rb') as arc_fh:
            with tarfile.open(fileobj=arc_fh, mode='r:bz2') as tf:
                for member in tf.getmembers():
                    parts = Path(member.name).parts
                    if member.name.startswith('/') or '..' in parts:
                        raise ValueError(f'недопустимый путь в архиве segmentation: {member.name}')
                    if member.issym() or member.islnk():
                        raise ValueError(f'архив segmentation содержит запрещённую ссылку: {member.name}')
                    if member.name == f'{sub_name}/model.onnx':
                        if not member.isreg():
                            raise ValueError('model.onnx в архиве не является обычным файлом')
                        extracted = tf.extractfile(member)
                        assert extracted is not None
                        model_bytes = extracted.read()
                    elif member.name == f'{sub_name}/LICENSE':
                        if not member.isreg():
                            raise ValueError('LICENSE в архиве не является обычным файлом')
                        extracted = tf.extractfile(member)
                        assert extracted is not None
                        license_bytes = extracted.read()
        if model_bytes is None:
            raise ValueError('в архиве segmentation отсутствует model.onnx')
        if hashlib.sha256(model_bytes).hexdigest() != model_sha:
            raise ValueError('Контрольная сумма распакованной модели segmentation не совпала.')

        try:
            seg_fd = os.open(sub_name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=models_fd)
        except FileNotFoundError:
            os.mkdir(sub_name, 0o700, dir_fd=models_fd)
            seg_fd = os.open(sub_name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC, dir_fd=models_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ValueError(f'каталог segmentation является ссылкой или повреждён: {models_dir / sub_name}') from exc
            raise
        seg_st = os.fstat(seg_fd)
        if not stat.S_ISDIR(seg_st.st_mode) or seg_st.st_uid != os.getuid():
            raise ValueError(f'недопустимый каталог segmentation: {models_dir / sub_name}')

        _check_dest_entry(seg_fd, 'model.onnx', models_dir / sub_name / 'model.onnx')
        model_tmp_fd, model_tmp_name = _create_temp_fd(seg_fd, '.model.onnx.tmp')
        with os.fdopen(model_tmp_fd, 'wb') as out:
            model_tmp_fd = None
            out.write(model_bytes)
            out.flush()
            os.fsync(out.fileno())

        if license_bytes is not None:
            _check_dest_entry(seg_fd, 'LICENSE', models_dir / sub_name / 'LICENSE')
            lic_tmp_fd, lic_tmp_name = _create_temp_fd(seg_fd, '.LICENSE.tmp')
            with os.fdopen(lic_tmp_fd, 'wb') as out:
                lic_tmp_fd = None
                out.write(license_bytes)
                out.flush()
                os.fsync(out.fileno())

        _verify_same_dir(models_dir, models_st)
        _verify_same_dir(models_dir / sub_name, seg_st)
        _check_dest_entry(seg_fd, 'model.onnx', models_dir / sub_name / 'model.onnx')
        os.replace(model_tmp_name, 'model.onnx', src_dir_fd=seg_fd, dst_dir_fd=seg_fd)
        model_tmp_name = None
        if lic_tmp_name is not None:
            _check_dest_entry(seg_fd, 'LICENSE', models_dir / sub_name / 'LICENSE')
            os.replace(lic_tmp_name, 'LICENSE', src_dir_fd=seg_fd, dst_dir_fd=seg_fd)
            lic_tmp_name = None
        os.fsync(seg_fd)
    finally:
        if model_tmp_fd is not None:
            os.close(model_tmp_fd)
        if lic_tmp_fd is not None:
            os.close(lic_tmp_fd)
        if seg_fd is not None:
            for leftover in (model_tmp_name, lic_tmp_name):
                if leftover is not None:
                    try:
                        os.unlink(leftover, dir_fd=seg_fd)
                    except OSError:
                        pass
            os.close(seg_fd)
        if arc_fd is not None:
            os.close(arc_fd)
        if arc_name is not None:
            try:
                os.unlink(arc_name, dir_fd=models_fd)
            except OSError:
                pass
        os.close(models_fd)


def ensure_dir(path: Path) -> None:
    fd, st = open_dir_pinned(path, create_missing=True, mode=0o700)
    try:
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--progress', action='store_true')
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_dl = sub.add_parser('download')
    p_dl.add_argument('url')
    p_dl.add_argument('dest', type=Path)
    p_dl.add_argument('expected_sha', nargs='?', default='')

    p_seg = sub.add_parser('extract-seg')
    p_seg.add_argument('url')
    p_seg.add_argument('models_dir', type=Path)
    p_seg.add_argument('archive_sha')
    p_seg.add_argument('model_sha')

    p_dir = sub.add_parser('ensure-dir')
    p_dir.add_argument('path', type=Path)

    args = parser.parse_args()
    try:
        if args.cmd == 'download':
            download_file(args.url, args.dest, args.expected_sha or None, progress=args.progress)
        elif args.cmd == 'extract-seg':
            extract_segmentation(args.url, args.models_dir, args.archive_sha, args.model_sha, progress=args.progress)
        elif args.cmd == 'ensure-dir':
            ensure_dir(args.path)
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        print(f'safe_fetch: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
