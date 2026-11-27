# Цифровой помощник Hermes

> **Это не новая разработка.** Репозиторий — удобная «упаковка» уже существующих открытых инструментов
> ([GigaAM-v4](https://huggingface.co/ai-sage/GigaAM-v4), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx),
> [Tesseract](https://github.com/tesseract-ocr/tesseract), [Poppler](https://poppler.freedesktop.org/),
> [FFmpeg](https://ffmpeg.org/)). Здесь собраны скилл для [Hermes Agent](https://github.com/NousResearch/hermes-agent),
> тонкие обёртки и установщик, чтобы подключить расшифровку голоса и документов к Hermes одной командой.
> Все заслуги за распознавание — авторам этих проектов. Лицензии и источники — в [NOTICE.md](NOTICE.md).

**Статус: тестовая сборка 0.2.6, не готовый продукт.** Работает на Linux x86-64 (Ubuntu/Debian).
macOS и Windows не поддерживаются.

## Что умеет

- 🗣 расшифровывать речь из аудио и видео с пословными таймкодами и пунктуацией (**GigaAM-v4** на CPU — движок по умолчанию, до 30 с через `transcribe()` и автоматически `transcribe_longform(word_timestamps=True)` для длинных записей; **Whisper small** доступен как запасной `--engine whisper`);
- 👥 размечать запись по голосам: «Speaker 1», «Speaker 2» — без имён (sherpa-onnx);
- 📄 распознавать текст со сканов и фото документов в Markdown (Tesseract, русский + английский);
- 🔎 делать PDF с поисковым текстовым слоем (Tesseract + Poppler);
- 🎬 доставать звук из видео (FFmpeg).

Расшифровка и OCR идут **на вашем сервере**, ключи облачных сервисов для них не нужны.

## Установка (для тех, у кого Hermes Agent уже стоит на Linux-сервере)

Одной командой:

```bash
curl -fsSL https://raw.githubusercontent.com/astraxis-me/hermes-lawyer-helper/v0.2.6/install.sh | bash
```

Или через git (так можно сначала прочитать скрипт):

```bash
git clone --branch v0.2.6 https://github.com/astraxis-me/hermes-lawyer-helper.git
cd hermes-lawyer-helper
./install.sh
```

Нужны: Hermes Agent 0.23.4+ (команда `hermes` в PATH), sudo или root для `apt`, ~3,5 ГБ свободного места (окружение с PyTorch CPU + модели), интернет.

Что делает `install.sh` (можно запускать повторно — готовое пропускается):

1. проверяет систему (Linux, x86-64, glibc 2.28+);
2. ставит через `apt` недостающие пакеты: `tesseract-ocr` (+ `rus`, `eng`), `poppler-utils`, `ffmpeg`, `libsndfile1`, `fonts-dejavu-core`, `bzip2`, `curl`;
3. ищет Python 3.11; если нет — скачивает [uv](https://github.com/astral-sh/uv) (релиз с проверкой SHA-256) и ставит через него Python 3.11 в домашний каталог, без PPA и без замены системного Python;
4. скачивает модели речи (~495 МБ) и сверяет SHA-256 с `models.sha256`:
   - **GigaAM-v4** — [ai-sage/GigaAM-v4](https://huggingface.co/ai-sage/GigaAM-v4) (ревизия `rnnt`), ~469 МБ (с встроенной VAD-сегментацией);
   - разметка голосов — pyannote segmentation 3.0 в формате ONNX из релизов sherpa-onnx, ~7 МБ;
   - голосовые отпечатки — 3D-Speaker ERes2Net в формате ONNX из релизов sherpa-onnx, ~40 МБ;
   - при передаче `--with-whisper` дополнительно скачивает запасной [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) (~484 МБ, `models-whisper.sha256`);
5. ставит отдельный профиль Hermes **`hermes-assistant`** командой `hermes profile install` (рядом с вашим основным профилем, основной не меняется) и создаёт для него окружение Python с зависимостями (PyTorch CPU `2.9.1+cpu`, `transformers<5`, `faster-whisper`, `sherpa-onnx`), закреплёнными по хэшам;
6. запускает самопроверку: тесты OCR и речи и расшифровку синтетической записи двух голосов.

Параметры: `--models-dir ПУТЬ`, `--with-whisper`, `--skip-apt`, `--skip-models`, `--no-hermes`, `--skip-test`, `-h`.
Если Hugging Face недоступен с вашего сервера, укажите зеркало: `HF_ENDPOINT=https://зеркало bash install.sh`.

### Ручная установка (если не хотите запускать скрипт)

```bash
sudo apt install tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng poppler-utils ffmpeg libsndfile1 fonts-dejavu-core bzip2
git clone --branch v0.2.6 https://github.com/astraxis-me/hermes-lawyer-helper.git && cd hermes-lawyer-helper
python3.11 bootstrap.py --yes --activate-soul        # нужен именно CPython 3.11
```

Модели скачайте по ссылкам из [skills/hermes-assistant/speech/README.md](skills/hermes-assistant/speech/README.md)
и проверьте: `cd КАТАЛОГ_МОДЕЛЕЙ && sha256sum -c /путь/к/hermes-lawyer-helper/models.sha256`.
`hermes profile install <git-url>` без `bootstrap.py` положит в профиль только файлы скилла, окружения Python не будет.

## ✨ Как это работает после установки

*Короткий сценарий для повседневной работы — без ручного запуска скриптов.*

### 🧭 Вариант 1. Работать в отдельном профиле `hermes-assistant` *(сразу после установки)*

Профиль `hermes-assistant` — отдельный агент. Один раз настройте в нём модель для чата и запустите:

```bash
hermes -p hermes-assistant setup
hermes -p hermes-assistant chat
```

После этого передаёте агенту путь к файлу (или отправляете файл, если к профилю подключён бот) и пишете задачу обычным языком — агент сам вызовет нужный локальный инструмент:

- 🎙 **Транскрибация и диаризация (разметка по голосам):**
  *«Расшифруй запись `/home/user/meeting.mp3` и разбей по голосам»*
- 🎬 **Звук из видео:**
  *«Достань звук из `/home/user/session.mp4` и сделай расшифровку с таймкодами»*
- 📄 **Распознавание сканов и фото (OCR):**
  *«Сними текст со скана `/home/user/scan.pdf` и сделай PDF с текстовым слоем для поиска»*

### 🔗 Вариант 2. Пользоваться из вашего основного профиля

*По умолчанию профили в Hermes изолированы друг от друга, поэтому просто написать основному профилю «передай задачу новому» без дополнительной настройки не сработает.* Есть два рабочих способа:

1. **Подключить скилл в основной профиль** (например, чтобы всё работало в вашем привычном Telegram-боте) — добавьте внешний каталог навыков в `~/.hermes/config.yaml` (по [документации Hermes](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills)):

   ```yaml
   skills:
     external_dirs:
       - ~/.hermes/profiles/hermes-assistant/skills
   ```

   После этого основной агент сам увидит скилл `hermes-assistant` и сможет выполнять транскрибацию, диаризацию и OCR по тем же запросам. *(Эта схема в сборке на живом Hermes пока не проверялась.)*

2. **Делегировать задачи профилю `hermes-assistant`:** если у вас установлен плагин `advanced-delegation` (`profile_routes`), можно настроить маршрут на `hermes-assistant` и поручать расшифровку и OCR ему прямо из основного чата.

### 🛠 Ручной запуск из терминала (без чата)

```bash
kit="$HOME/.hermes/profiles/hermes-assistant/skills/hermes-assistant/assistant"
sh "$kit" ocr "$PWD/scan.pdf" --out-dir "$PWD/ocr-result" --lang rus+eng --pdf   # каталог результата — новый
ffmpeg -nostdin -v error -i input.mp3 -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le input.wav
models="$(sh "$kit" models-dir)"
( set -C; sh "$kit" speech "$PWD/input.wav" --model-dir "$models/gigaam-v4" \
  --segmentation-model "$models/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" \
  --embedding-model "$models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx" > "$PWD/transcript.json" )
```

Записи до 30 с распознаются через `transcribe()`, длиннее 30 с автоматически переключаются на `transcribe_longform(word_timestamps=True)` (принудительно для коротких — `--longform`).
Запасной движок Whisper small (если установлен с `--with-whisper`): `--engine whisper --whisper-model "$models/whisper-small"`.
Без разметки голосов: добавьте `--transcribe-only` и уберите флаги `--segmentation-model` и `--embedding-model`.
WAV должен быть моно, 16 кГц, PCM 16 бит. Результат речи — JSON со словами и таймкодами; OCR — `document.md` (и `document.pdf` с `--pdf`).
Коды завершения OCR: `0` успех, `3` частичный или пустой результат, `1` ошибка.

## Конфиденциальность

Скрипты расшифровки и OCR работают локально и сами ничего не отправляют. Но **Hermes — это агент с языковой моделью**:
если он потом читает расшифровку или текст документа и ваша модель облачная, содержимое уйдёт этому провайдеру.
Не отдавайте облачным моделям конфиденциальные документы и записи доверителей. Профиль и SOUL помощника просят агента
не пересылать данные без явного разрешения, но это инструкция для модели, а не техническая защита.

Распознавание ошибается. **Имена, даты, суммы, номера и отрицания всегда сверяйте с оригиналом.** Метки голосов — анонимные кластеры, не люди.

## Ограничения

- Linux x86-64, CPython 3.11, Hermes Agent 0.23.4+; Tesseract 5 желателен (на Ubuntu 22.04 в apt версия 4.x — будет предупреждение).
- GigaAM-v4 рассчитан в первую очередь на русскую речь; один вызов `transcribe()` ограничен 30 с (длинные записи автоматически идут через `transcribe_longform` с VAD). Для нерусских записей или как резерв используйте `--engine whisper`.
- Полная запись целиком читается в память; для очень длинных файлов делите их.
- Нет автообновления моделей и фонового автообновления скилла — для обновления повторно запустите `install.sh` нового тега.
- Одновременная установка/обновление одного и того же профиля блокируются (`flock`); при прерывании (`SIGTERM` или `SIGKILL` до записи отметки завершения транзакции) следующий запуск установщика откатывает профиль к прежнему состоянию (или целиком удаляет незавершённую первичную установку).
- Продукт **не предоставляет встроенной сетевой или файловой песочницы**: `speech.py` и `document_ocr.py` выполняются с правами текущего пользователя. Для работы с конфиденциальными материалами запускайте обработку в отдельной изолированной среде (read-only вне рабочего каталога, без ключей/секретов и с отключённым исходящим трафиком).
- Перед каждым запуском GigaAM-v4 `speech.py` проверяет отсутствие симлинков в предках пути модели, права `0700` на каталог и SHA-256 `modeling_gigaam.py` и конфигов.

## Обновление и удаление

```bash
# Обновить скилл до нового релиза (SOUL.md, config.yaml и модели сохраняются):
curl -fsSL https://raw.githubusercontent.com/astraxis-me/hermes-lawyer-helper/v0.2.6/install.sh | bash

hermes profile delete hermes-assistant        # удалить профиль вместе с окружением
rm -rf ~/.local/share/hermes-assistant        # удалить модели
```

## Офлайн-установка зависимостей

```bash
python3.11 -m pip download --index-url https://pypi.org/simple \
  --extra-index-url https://download.pytorch.org/whl/cpu --only-binary=:all: \
  --require-hashes -r skills/hermes-assistant/requirements.lock -d ./wheelhouse
python3.11 bootstrap.py --yes --activate-soul --wheelhouse /абсолютный/путь/wheelhouse
```

## Тесты

`TEST-REPORT.md` — что проверено на самом деле. Повторить: `sh "$kit" test`; полный приёмочный тест с моделями — `python3.11 test_install.py --models КАТАЛОГ_МОДЕЛЕЙ`
(нужен настоящий `hermes`).

## Лицензия

Собственные файлы репозитория (скрипты установки, обёртки, документация) — см. [LICENSE](LICENSE).
Сторонние инструменты и модели распространяются на своих условиях: [NOTICE.md](NOTICE.md).
Веса моделей в репозиторий не входят и не распространяются.
