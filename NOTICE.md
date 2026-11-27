# Сторонние компоненты и благодарности

«Цифровой помощник Hermes» — не новая разработка, а сборка и установщик для существующих открытых проектов.
Ничего из перечисленного ниже в этом репозитории не содержится: всё скачивается или устанавливается на машину пользователя
из официальных источников. Лицензии указаны по данным самих проектов на момент подготовки (ноябрь 2026); проверяйте актуальные тексты.

## Программы и библиотеки

| Компонент | Для чего | Лицензия | Источник |
| --- | --- | --- | --- |
| Hermes Agent (Nous Research) | агент, в который ставится профиль | MIT | https://github.com/NousResearch/hermes-agent |
| GigaAM-v4 (`modeling_gigaam.py`, код модели) | основной движок расшифровки речи | MIT | https://huggingface.co/ai-sage/GigaAM-v4 |
| PyTorch и torchaudio | среда выполнения GigaAM-v4 на CPU | BSD-3-Clause | https://pytorch.org/ |
| Transformers (Hugging Face) | загрузка и запуск GigaAM-v4 | Apache-2.0 | https://github.com/huggingface/transformers |
| faster-whisper (SYSTRAN) | запасной движок расшифровки речи | MIT | https://github.com/SYSTRAN/faster-whisper |
| CTranslate2 | движок для faster-whisper | MIT | https://github.com/OpenNMT/CTranslate2 |
| sherpa-onnx (k2-fsa) | разметка голосов (диаризация) | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| ONNX Runtime | движок для sherpa-onnx | MIT | https://github.com/microsoft/onnxruntime |
| Tesseract OCR | распознавание текста | Apache-2.0 | https://github.com/tesseract-ocr/tesseract |
| Tesseract language data (rus, eng) | языковые модели OCR | Apache-2.0 | https://github.com/tesseract-ocr/tessdata |
| Poppler | работа с PDF (`pdfinfo`, `pdftotext`, `pdftoppm`, `pdfunite`) | GPL-2.0-or-later / GPL-3.0 | https://poppler.freedesktop.org/ |
| FFmpeg | преобразование звука и видео | LGPL-2.1+ или GPL-2.0+ (зависит от сборки) | https://ffmpeg.org/legal.html |
| uv (Astral) | установка CPython 3.11 при необходимости | Apache-2.0 или MIT | https://github.com/astral-sh/uv |
| Python-зависимости из `requirements.lock` (NumPy, Pillow, huggingface-hub, tokenizers и др.) | окружение | см. лицензии пакетов на PyPI | https://pypi.org |

Poppler и FFmpeg вызываются как отдельные программы из пакетов дистрибутива и не включены в репозиторий.

## Модели речи (скачиваются отдельно, в репозитории нет)

| Модель | Источник | Лицензия по данным источника |
| --- | --- | --- |
| GigaAM-v4 (Salute / ai-sage), ревизия `rnnt` (коммит `9fe3ebf50c9e0cce5eed60d546938632238b6a96`) | https://huggingface.co/ai-sage/GigaAM-v4 | MIT (LICENSE в репозитории модели) |
| Whisper small (OpenAI), в формате CTranslate2 *(опционально)* | https://huggingface.co/Systran/faster-whisper-small (ревизия 536b066) | MIT (карточка модели) |
| pyannote segmentation 3.0, ONNX | https://github.com/k2-fsa/sherpa-onnx/releases (speaker-segmentation-models) | MIT (CNRS); оригинальный чекпойнт на Hugging Face закрыт, используется публичный ONNX из sherpa-onnx |
| 3D-Speaker ERes2Net (base, 16 кГц), ONNX | https://github.com/k2-fsa/sherpa-onnx/releases (speaker-recongition-models) | Apache-2.0 для исходного чекпойнта по ответу сопровождающего (https://github.com/modelscope/3D-Speaker/issues/268); происхождение и состав уведомлений именно этого преобразованного ONNX-файла не подтверждены |

Подробнее и с контрольными суммами — в `skills/hermes-assistant/speech/README.md` и `models.sha256`.
**Не размещайте эти веса в этом репозитории**, пока не проверено происхождение и не сохранены лицензионные уведомления.

## Ответственность

Сборка предоставляется «как есть», без гарантий точности распознавания. Результат нужно сверять с оригиналом.
Упоминание проектов не означает, что их авторы связаны с этой сборкой или одобряют её.
