#!/usr/bin/env bash
# Цифровой помощник Hermes 0.2.5 — установщик для Linux x86-64 (Ubuntu/Debian).
#
#   curl -fsSL https://raw.githubusercontent.com/astraxis-me/hermes-lawyer-helper/v0.2.5/install.sh | bash
# или
#   git clone --branch v0.2.5 https://github.com/astraxis-me/hermes-lawyer-helper.git && cd hermes-lawyer-helper && ./install.sh
#
# Что делает: ставит системные пакеты (apt, нужен sudo), Python 3.11 (через uv, если своего нет),
# скачивает модели речи (GigaAM-v4 + разметка голосов, ~495 МБ) и проверяет их SHA-256, ставит профиль Hermes «hermes-assistant»
# рядом с вашим основным (основной профиль не трогает) и запускает самопроверку.
# Можно запускать повторно: готовое пропускается. Ключи и пароли не нужны.
set -euo pipefail

REPO_URL="${HERMES_ASSISTANT_REPO:-https://github.com/astraxis-me/hermes-lawyer-helper.git}"
REPO_REF="${HERMES_ASSISTANT_REF:-v0.2.5}"
REPO_COMMIT="${HERMES_ASSISTANT_COMMIT:-}"
UV_VERSION="0.13.10"
UV_URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz"
UV_SHA256="bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c"
PROFILE_NAME="hermes-assistant"
MODELS_DIR="${HERMES_ASSISTANT_MODELS:-${XDG_DATA_HOME:-$HOME/.local/share}/hermes-assistant/models}"
HF_BASE="${HF_ENDPOINT:-https://huggingface.co}"
GIGAAM_REV="9fe3ebf50c9e0cce5eed60d546938632238b6a96"
WHISPER_REV="536b0662742c02347bc0e980a01041f333bce120"
SEG_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
SEG_SHA="24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
EMB_NAME="3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
EMB_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/$EMB_NAME"
SKIP_APT=0; SKIP_MODELS=0; SKIP_HERMES=0; SKIP_TEST=0; WITH_WHISPER=0
EXPORT_DIR=""
DOWNLOAD_TMP=""
DOWNLOAD_ARC=""
SEG_TMPDIR=""

cleanup_export() {
    if [ -n "$DOWNLOAD_TMP" ] && { [ -e "$DOWNLOAD_TMP" ] || [ -L "$DOWNLOAD_TMP" ]; }; then
        rm -f "$DOWNLOAD_TMP"
    fi
    if [ -n "$DOWNLOAD_ARC" ] && { [ -e "$DOWNLOAD_ARC" ] || [ -L "$DOWNLOAD_ARC" ]; }; then
        rm -f "$DOWNLOAD_ARC"
    fi
    if [ -n "$SEG_TMPDIR" ] && [ -d "$SEG_TMPDIR" ]; then
        rm -rf "$SEG_TMPDIR"
    fi
    if [ -n "$EXPORT_DIR" ] && [ -d "$EXPORT_DIR" ]; then
        rm -rf "$EXPORT_DIR"
    fi
}
trap cleanup_export EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '\033[33m[!] %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[31m[ошибка] %s\033[0m\n' "$*" >&2; exit 1; }

usage() {
    cat << 'USAGE'
Использование: install.sh [параметры]
  --models-dir ПУТЬ   куда класть модели речи (по умолчанию ~/.local/share/hermes-assistant/models)
  --with-whisper      дополнительно скачать запасную модель Whisper small (~484 МБ)
  --skip-apt          не ставить системные пакеты (всё уже есть)
  --skip-models       не скачивать модели (расшифровка речи не заработает, OCR — да)
  --no-hermes         не ставить профиль Hermes (только окружение и проверка; для тестов)
  --skip-test         не запускать самопроверку
  -h, --help          эта справка
USAGE
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --models-dir) [ "$#" -ge 2 ] && [ -n "$2" ] || die "--models-dir требует непустой путь"; MODELS_DIR="$2"; shift 2 ;;
        --with-whisper) WITH_WHISPER=1; shift ;;
        --skip-apt) SKIP_APT=1; shift ;;
        --skip-models) SKIP_MODELS=1; shift ;;
        --no-hermes) SKIP_HERMES=1; shift ;;
        --skip-test) SKIP_TEST=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "неизвестный параметр: $1" ;;
    esac
done
[ -n "$MODELS_DIR" ] || die "Каталог моделей не может быть пустым."

export PATH="$HOME/.local/bin:$PATH"
SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi

# ---------------------------------------------------------------- 1. система
say "1/7 Проверяю систему"
[ "$(uname -s)" = "Linux" ] || die "Сборка работает только на Linux (у вас: $(uname -s)). Нужен сервер с Ubuntu или Debian."
[ "$(uname -m)" = "x86_64" ] || die "Нужна архитектура x86-64 (у вас: $(uname -m))."
if command -v ldd >/dev/null 2>&1; then
    glibc="$(ldd --version 2>&1 | head -n1 | grep -Eo '[0-9]+\.[0-9]+$' || true)"
    if [ -n "$glibc" ]; then
        gmaj="${glibc%%.*}"; gmin="${glibc##*.}"
        if [ "$gmaj" -lt 2 ] || { [ "$gmaj" -eq 2 ] && [ "$gmin" -lt 28 ]; }; then
            die "Слишком старая glibc $glibc (нужна 2.28+). Обновите систему."
        fi
        info "Linux x86-64, glibc $glibc — подходит."
    fi
fi
if [ "$SKIP_HERMES" -eq 0 ]; then
    command -v hermes >/dev/null 2>&1 \
        || die "Команда hermes не найдена в PATH. Сначала установите Hermes Agent (hermes-agent.nousresearch.com) и откройте новый терминал."
    info "Hermes найден: $(command -v hermes)"
fi

# ---------------------------------------------------------------- 2. исходники
say "2/7 Нахожу файлы помощника"
SRC=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    here="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
    if [ -f "$here/distribution.yaml" ]; then SRC="$here"; fi
fi
if [ -z "$SRC" ]; then
    command -v git >/dev/null 2>&1 || NEED_GIT=1
    if [ "${NEED_GIT:-0}" -eq 1 ]; then
        [ "$SKIP_APT" -eq 0 ] || die "Нужен git (apt install git)."
        command -v apt-get >/dev/null 2>&1 || die "Нужен git."
        if [ -n "$SUDO" ] && ! command -v sudo >/dev/null 2>&1; then
            die "Нужен sudo или root. Выполните под root: apt-get install -y git ca-certificates"
        fi
        info "Ставлю git"
        $SUDO apt-get update -qq && $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git ca-certificates
    fi
    cache="${XDG_CACHE_HOME:-$HOME/.cache}/hermes-assistant/src"
    if [ -d "$cache/.git" ]; then
        info "Обновляю $cache ($REPO_REF)"
        git -C "$cache" remote set-url origin "$REPO_URL"
    else
        mkdir -p "$cache"
        info "Клонирую $REPO_URL ($REPO_REF)"
        git -C "$cache" init -q
        git -C "$cache" remote add origin "$REPO_URL"
    fi
    git -C "$cache" fetch --quiet --depth 1 origin "$REPO_REF"
    git -C "$cache" checkout --quiet --detach FETCH_HEAD
    SRC="$cache"
fi
if [ -n "$REPO_COMMIT" ]; then
    command -v git >/dev/null 2>&1 || die "Задан HERMES_ASSISTANT_COMMIT=$REPO_COMMIT, но git не найден."
    actual_commit="$(git -C "$SRC" rev-parse HEAD 2>/dev/null || true)"
    [ -n "$actual_commit" ] || die "Задан HERMES_ASSISTANT_COMMIT=$REPO_COMMIT, но в $SRC нет git-репозитория для проверки."
    [ "$actual_commit" = "$REPO_COMMIT" ] || die "Коммит в $SRC ($actual_commit) не совпал с ожидаемым $REPO_COMMIT."
    dirty="$(git -C "$SRC" status --porcelain 2>/dev/null || true)"
    [ -z "$dirty" ] || die "В $SRC есть незакоммиченные изменения; при заданном HERMES_ASSISTANT_COMMIT рабочее дерево должно быть чистым."
    hidden_flags="$(git -C "$SRC" ls-files -v 2>/dev/null | LC_ALL=C grep -E '^[a-zS] ' || true)"
    [ -z "$hidden_flags" ] || die "В $SRC есть файлы с флагами assume-unchanged или skip-worktree; при заданном HERMES_ASSISTANT_COMMIT рабочее дерево должно быть чистым."
    EXPORT_DIR="$(mktemp -d)"
    chmod 0700 "$EXPORT_DIR"
    git -C "$SRC" archive --format=tar "$REPO_COMMIT" | tar -xf - -C "$EXPORT_DIR" \
        || die "Не удалось экспортировать закреплённый коммит $REPO_COMMIT из $SRC."
    SRC="$EXPORT_DIR"
fi
if [ ! -f "$SRC/distribution.yaml" ] || [ ! -f "$SRC/models.sha256" ]; then die "В $SRC нет файлов помощника."; fi
info "Файлы: $SRC"

# ---------------------------------------------------------------- 3. apt
say "3/7 Системные пакеты (Tesseract rus+eng, Poppler, FFmpeg, libsndfile1)"
PKGS="tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng poppler-utils ffmpeg libsndfile1 fonts-dejavu-core bzip2 curl ca-certificates"
if [ "$SKIP_APT" -eq 1 ]; then
    info "Пропускаю (--skip-apt)"
else
    command -v apt-get >/dev/null 2>&1 \
        || die "Не нашёл apt-get. Поставьте вручную: tesseract (языки rus, eng), poppler-utils, ffmpeg, bzip2, curl — и запустите с --skip-apt."
    missing=""
    for p in $PKGS; do
        [ "$(dpkg-query -W -f='${Status}\n' "$p" 2>/dev/null || true)" = "install ok installed" ] || missing="$missing $p"
    done
    if [ -z "$missing" ]; then
        info "Всё уже установлено."
    else
        info "Нужно доустановить:$missing"
        if [ -n "$SUDO" ] && ! command -v sudo >/dev/null 2>&1; then
            die "Нужен sudo или root. Выполните под root: apt-get install -y$missing"
        fi
        # shellcheck disable=SC2086
        $SUDO apt-get update -qq
        # shellcheck disable=SC2086
        $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $missing
    fi
fi
for c in tesseract pdfinfo pdftotext pdftoppm pdfunite ffmpeg curl; do
    command -v "$c" >/dev/null 2>&1 || die "Не найдена команда $c."
done
tesseract --list-langs 2>/dev/null | grep -qx rus || die "У Tesseract нет языка rus (пакет tesseract-ocr-rus)."
tesseract --list-langs 2>/dev/null | grep -qx eng || die "У Tesseract нет языка eng (пакет tesseract-ocr-eng)."
tv="$(tesseract --version 2>&1 | head -n1 | grep -Eo '[0-9]+\.[0-9.]+' | head -n1 || true)"
case "$tv" in
    5.*|"") info "Tesseract ${tv:-?}: ок." ;;
    *) warn "Tesseract $tv старее 5-й версии: сборка рассчитана на 5.x, качество русского текста может быть хуже." ;;
esac

# ---------------------------------------------------------------- 4. python 3.11
say "4/7 Python 3.11"
is_py311() {
    "$1" -c 'import sys, platform, venv, ensurepip; raise SystemExit(0 if (sys.version_info[:2] == (3, 11) and platform.python_implementation() == "CPython") else 1)' >/dev/null 2>&1
}
PY=""
if command -v python3.11 >/dev/null 2>&1 && is_py311 "$(command -v python3.11)"; then
    PY="$(command -v python3.11)"
    info "Системный python3.11: $PY"
fi
if [ -z "$PY" ]; then
    if ! command -v uv >/dev/null 2>&1; then
        info "Ставлю uv ${UV_VERSION} (релиз GitHub с проверкой SHA-256)"
        uv_tmp="$(mktemp -d)"
        curl -fLsS --retry 4 --retry-delay 3 -o "$uv_tmp/uv.tar.gz" "$UV_URL" \
            || { rm -rf "$uv_tmp"; die "Не удалось скачать uv ${UV_VERSION}."; }
        echo "$UV_SHA256  $uv_tmp/uv.tar.gz" | sha256sum -c --quiet - \
            || { rm -rf "$uv_tmp"; die "Контрольная сумма архива uv ${UV_VERSION} не совпала."; }
        tar -xzf "$uv_tmp/uv.tar.gz" -C "$uv_tmp"
        uv_bin="$(find "$uv_tmp" -type f -name uv | head -n1)"
        [ -n "$uv_bin" ] || { rm -rf "$uv_tmp"; die "В архиве uv не найден бинарник uv."; }
        mkdir -p "$HOME/.local/bin"
        install -m 0755 "$uv_bin" "$HOME/.local/bin/uv"
        rm -rf "$uv_tmp"
        export PATH="$HOME/.local/bin:$PATH"
    fi
    command -v uv >/dev/null 2>&1 || die "Не удалось поставить uv. Поставьте Python 3.11 вручную и запустите снова."
    info "Ставлю CPython 3.11 через uv (без PPA, в ваш домашний каталог)"
    uv python install 3.11 >/dev/null
    PY="$(uv python find 3.11)"
    is_py311 "$PY" || die "uv дал неподходящий Python: $PY"
    info "Python 3.11: $PY"
fi

# ---------------------------------------------------------------- 5. модели
say "5/7 Модели речи (GigaAM-v4 + разметка голосов, ~495 МБ, один раз)"
reject_symlink() {
    [ ! -L "$1" ] || die "Путь является символической ссылкой, отказываюсь: $1"
}
manifest_sha() {
    awk -v r="$1" '$2 == r { print $1; exit }' "$2"
}
download() { # url dest [expected_sha]
    local url="$1" dest="$2" expected_sha="${3:-}"
    local dest_dir
    dest_dir="$(dirname "$dest")"
    reject_symlink "$MODELS_DIR"
    reject_symlink "$dest_dir"
    mkdir -p "$dest_dir"
    reject_symlink "$dest_dir"
    reject_symlink "$dest"
    if [ -e "$dest" ] && [ ! -f "$dest" ]; then
        die "Целевой путь не является обычным файлом: $dest"
    fi
    local bar="-sS"
    if [ -t 2 ]; then bar="--progress-bar"; fi
    local tmp
    tmp="$(mktemp "$dest_dir/.download.XXXXXX")"
    chmod 0600 "$tmp"
    DOWNLOAD_TMP="$tmp"
    if ! curl -fL --retry 4 --retry-delay 3 "$bar" -o "$tmp" "$url"; then
        rm -f "$tmp"
        DOWNLOAD_TMP=""
        return 1
    fi
    if [ -L "$tmp" ] || [ ! -f "$tmp" ]; then
        rm -f "$tmp"
        DOWNLOAD_TMP=""
        die "Временный файл загрузки повреждён или заменён ссылкой: $tmp"
    fi
    if [ -n "$expected_sha" ]; then
        if ! printf '%s  %s\n' "$expected_sha" "$tmp" | sha256sum -c --quiet -; then
            rm -f "$tmp"
            DOWNLOAD_TMP=""
            die "Контрольная сумма загруженного файла не совпала: $dest"
        fi
    fi
    reject_symlink "$dest"
    mv -f "$tmp" "$dest"
    DOWNLOAD_TMP=""
}
model_file_ok() {
    local rel="$1" manifest="${2:-$SRC/models.sha256}"
    [ ! -L "$MODELS_DIR/$rel" ] && [ -s "$MODELS_DIR/$rel" ] || return 1
    (cd "$MODELS_DIR" && awk -v r="$rel" '$2 == r { print }' "$manifest" | sha256sum -c --quiet >/dev/null 2>&1)
}
models_ok() { (cd "$MODELS_DIR" 2>/dev/null && sha256sum -c --quiet "$SRC/models.sha256" >/dev/null 2>&1); }
whisper_ok() { (cd "$MODELS_DIR" 2>/dev/null && sha256sum -c --quiet "$SRC/models-whisper.sha256" >/dev/null 2>&1); }
check_free_space() {
    local min_kb="$1" avail_kb
    reject_symlink "$MODELS_DIR"
    avail_kb="$(df -Pk "$(dirname "$MODELS_DIR")" 2>/dev/null | awk 'NR==2{print $4}' || true)"
    if [ -z "$avail_kb" ]; then mkdir -p "$MODELS_DIR"; avail_kb="$(df -Pk "$MODELS_DIR" | awk 'NR==2{print $4}')"; fi
    [ "${avail_kb:-0}" -ge "$min_kb" ] || die "Мало места на диске (нужно ~$((min_kb/1000)) МБ, свободно $((avail_kb/1024)) МБ)."
}
if [ "$SKIP_MODELS" -eq 1 ]; then
    info "Пропускаю (--skip-models). Расшифровка речи не заработает, пока модели не скачаны."
elif models_ok; then
    info "Модели уже на месте и проверены: $MODELS_DIR"
else
    check_free_space 3500000
    reject_symlink "$MODELS_DIR/gigaam-v4"
    mkdir -p "$MODELS_DIR/gigaam-v4"
    info "GigaAM-v4 (ai-sage/GigaAM-v4, ревизия rnnt ${GIGAAM_REV:0:7}), ~469 МБ"
    for f in config.json modeling_gigaam.py model.safetensors e2e_tokenizer.model raw_tokenizer.model vad.safetensors vad_config.json; do
        if ! model_file_ok "gigaam-v4/$f"; then
            reject_symlink "$MODELS_DIR/gigaam-v4/$f"
            rm -f "$MODELS_DIR/gigaam-v4/$f"
            download "$HF_BASE/ai-sage/GigaAM-v4/resolve/$GIGAAM_REV/$f" "$MODELS_DIR/gigaam-v4/$f" \
                "$(manifest_sha "gigaam-v4/$f" "$SRC/models.sha256")"
        fi
    done
    if ! model_file_ok "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"; then
        info "Модель разметки голосов (segmentation), ~7 МБ"
        seg_dir="$MODELS_DIR/sherpa-onnx-pyannote-segmentation-3-0"
        reject_symlink "$seg_dir"
        reject_symlink "$seg_dir/model.onnx"
        rm -f "$seg_dir/model.onnx"
        tmp_arc="$(mktemp "$MODELS_DIR/.seg-archive.XXXXXX")"
        DOWNLOAD_ARC="$tmp_arc"
        download "$SEG_URL" "$tmp_arc" "$SEG_SHA" || { rm -f "$tmp_arc"; DOWNLOAD_ARC=""; die "Не удалось скачать архив segmentation."; }
        SEG_TMPDIR="$(mktemp -d "$MODELS_DIR/.seg-extract.XXXXXX")"
        chmod 0700 "$SEG_TMPDIR"
        tar -xjf "$tmp_arc" -C "$SEG_TMPDIR" || { rm -f "$tmp_arc"; DOWNLOAD_ARC=""; die "Не удалось распаковать архив segmentation."; }
        rm -f "$tmp_arc"
        DOWNLOAD_ARC=""
        seg_sub="$SEG_TMPDIR/sherpa-onnx-pyannote-segmentation-3-0"
        seg_model="$seg_sub/model.onnx"
        [ ! -L "$seg_sub" ] && [ ! -L "$seg_model" ] && [ -f "$seg_model" ] \
            || die "Архив segmentation содержит некорректный путь модели."
        seg_model_sha="$(manifest_sha "sherpa-onnx-pyannote-segmentation-3-0/model.onnx" "$SRC/models.sha256")"
        printf '%s  %s\n' "$seg_model_sha" "$seg_model" | sha256sum -c --quiet - \
            || die "Контрольная сумма распакованной модели segmentation не совпала."
        mkdir -p "$seg_dir"
        reject_symlink "$seg_dir"
        reject_symlink "$seg_dir/model.onnx"
        mv -f "$seg_model" "$seg_dir/model.onnx"
        if [ ! -L "$seg_sub/LICENSE" ] && [ -f "$seg_sub/LICENSE" ] && [ ! -L "$seg_dir/LICENSE" ]; then
            mv -f "$seg_sub/LICENSE" "$seg_dir/LICENSE"
        fi
        rm -rf "$SEG_TMPDIR"
        SEG_TMPDIR=""
    fi
    if ! model_file_ok "$EMB_NAME"; then
        info "Модель голосовых отпечатков (embedding), ~40 МБ"
        reject_symlink "$MODELS_DIR/$EMB_NAME"
        rm -f "$MODELS_DIR/$EMB_NAME"
        download "$EMB_URL" "$MODELS_DIR/$EMB_NAME" "$(manifest_sha "$EMB_NAME" "$SRC/models.sha256")"
    fi
    if models_ok; then
        info "Контрольные суммы всех моделей совпали."
    else
        (cd "$MODELS_DIR" && { sha256sum -c "$SRC/models.sha256" || true; }) >&2
        die "Контрольные суммы моделей не совпали (файлы повреждены или заменены). Удалите $MODELS_DIR и запустите снова."
    fi
fi
if [ "$SKIP_MODELS" -eq 0 ] && [ "$WITH_WHISPER" -eq 1 ]; then
    if whisper_ok; then
        info "Запасная модель Whisper small уже на месте и проверена."
    else
        check_free_space 1000000
        reject_symlink "$MODELS_DIR/whisper-small"
        mkdir -p "$MODELS_DIR/whisper-small"
        info "Запасная модель Whisper small (Systran/faster-whisper-small, ревизия ${WHISPER_REV:0:7}), ~484 МБ"
        for f in config.json tokenizer.json vocabulary.txt model.bin; do
            if ! model_file_ok "whisper-small/$f" "$SRC/models-whisper.sha256"; then
                reject_symlink "$MODELS_DIR/whisper-small/$f"
                rm -f "$MODELS_DIR/whisper-small/$f"
                download "$HF_BASE/Systran/faster-whisper-small/resolve/$WHISPER_REV/$f" "$MODELS_DIR/whisper-small/$f" \
                    "$(manifest_sha "whisper-small/$f" "$SRC/models-whisper.sha256")"
            fi
        done
        if whisper_ok; then
            info "Контрольные суммы Whisper small совпали."
        else
            (cd "$MODELS_DIR" && { sha256sum -c "$SRC/models-whisper.sha256" || true; }) >&2
            die "Контрольные суммы Whisper small не совпали."
        fi
    fi
fi

# ---------------------------------------------------------------- 6. профиль
say "6/7 Профиль Hermes «${PROFILE_NAME}» (основной профиль не меняется)"
if [ "$SKIP_HERMES" -eq 1 ]; then
    info "Пропускаю установку профиля (--no-hermes)."
    KIT=""
else
    ROOT_HOME="$("$PY" "$SRC/bootstrap.py" --print-root)"
    if [ -L "$ROOT_HOME/profiles" ] || [ -L "$ROOT_HOME/profiles/$PROFILE_NAME" ]; then
        die "Каталог профиля является символической ссылкой, отказываюсь."
    fi
    args=(--yes --activate-soul --models-dir "$MODELS_DIR")
    if [ -e "$ROOT_HOME/profiles/$PROFILE_NAME" ]; then
        info "Профиль уже есть — обновляю файлы помощника и проверяю окружение (SOUL и конфиги не трогаю)."
        args+=(--reuse-existing)
    fi
    "$PY" "$SRC/bootstrap.py" "${args[@]}"
    KIT="$ROOT_HOME/profiles/$PROFILE_NAME/skills/hermes-assistant/assistant"
    [ -f "$KIT" ] || die "Не нашёл установленный лаунчер: $KIT"
fi

# ---------------------------------------------------------------- 7. проверка
say "7/7 Самопроверка"
if [ "$SKIP_TEST" -eq 1 ]; then
    info "Пропускаю (--skip-test)."
elif [ -z "$KIT" ]; then
    info "Без профиля Hermes проверка не запускается."
else
    export OCR_TEST_FONT="${OCR_TEST_FONT:-/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf}"
    sh "$KIT" test
    info "OCR и юнит-тесты речи прошли."
    ff_filters="$(ffmpeg -hide_banner -filters 2>/dev/null || true)"
    if [ "$SKIP_MODELS" -eq 0 ] && printf '%s' "$ff_filters" | grep -q flite; then
        info "Проверяю расшифровку на синтетической записи двух голосов (1–3 минуты на CPU)…"
        "$PY" "$SRC/test_native.py" "$KIT" "$MODELS_DIR"
    else
        warn "Проверку речи на модели пропускаю (нет моделей или в FFmpeg нет фильтра flite). Проверьте вручную на своей записи."
    fi
fi

if [ "$SKIP_HERMES" -eq 1 ]; then
    cat << DONE

Готово. Окружение подготовлено без установки профиля Hermes (--no-hermes).
Модели лежат здесь: $MODELS_DIR
DONE
else
    cat << DONE

Готово. Цифровой помощник Hermes установлен как профиль «${PROFILE_NAME}».

Как пользоваться:
  1. Один раз настройте модель для чата в новом профиле:  hermes -p $PROFILE_NAME setup
  2. Запустите чат:                                       hermes -p $PROFILE_NAME chat
  3. Напишите, например: «Расшифруй запись /путь/к/файлу.mp3» или «Распознай текст со скана /путь/к/файлу.pdf».
Подробности — в README.md. Модели лежат здесь: $MODELS_DIR

⚠️ Расшифровка и OCR идут на вашем сервере. Но если вы затем отдадите текст облачной модели
в чате Hermes, он уйдёт на внешний сервис. Документы и записи доверителей в облако не отправляйте.
Имена, даты и суммы всегда сверяйте с оригиналом.
DONE
fi
