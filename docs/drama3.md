# Fish Audio Drama 3 в HoloStark

[Voice Lab](http://127.0.0.1:8095/) синтезирует речь по исходной записи
голоса и её тексту. Выберите референс, введите фразу и нажмите **Синтезировать**
или Ctrl+Enter. Кнопка **Сравнить все** озвучит один текст с одинаковым seed
по всем активным записям. Задания, WAV и оценки сохраняются в `outputs/fish/drama3/`.
Ссылка с `?job=…` открывает конкретное сравнение.

Для [Drama 3](https://huggingface.co/fishaudio/drama-3) используется
[GGUF с основной частью в Q8 и экспертами Q4_K_S](https://huggingface.co/Jmica/Drama-3-GGUF).
[audio.cpp](https://github.com/0xShug0/audio.cpp/blob/7c0253d24a754f77484c2930a1b84e2e1435d3e8/docs/models/fish_drama3.md)
запускается отдельным процессом. Режим zero-shot использует референс без обучения.

## Запуск установленной службы

В WSL с установленной пользовательской службой выполните

```bash
systemctl --user start holostark-drama3
curl -fsS http://127.0.0.1:8095/health
journalctl --user -u holostark-drama3 -n 40
```

Для остановки обоих серверов выполните `systemctl --user stop holostark-drama3`.
Веса загружаются при первом запросе и выгружаются после примерно 10 минут
простоя. Время синтеза и RTF включают загрузку на холодном старте.
Состояние модели видно по полю `loaded` в
[`/v1/models`](http://127.0.0.1:18095/v1/models).

## Первая установка в WSL 2

Нужны Git, компилятор C++, CMake, CUDA Toolkit, Python с модулем venv и
pip с параметром `--python`. В этой конфигурации используются CUDA 12.8,
Python 3.12 и RTX 5090 Laptop.

### Свой голос

Референсы в репозиторий не входят. Для запуска достаточно одного WAV
с разрешённым к использованию голосом и точной расшифровки. Поместите
запись в формате PCM длительностью до 30 секунд в `data/voice/0011.wav`.
В той же папке создайте `train.jsonl`. Каждая строка описывает одну запись.
Замените текст примера словами из вашей записи.

```json
{"audio":"0011.wav","text":"Система готова к работе.","language":"russian","speaker":"my_voice"}
```

Идентификатор совпадает с цифровым именем файла без расширения. Укажите
от одного до десяти идентификаторов через запятую в `DRAMA3_REFERENCES`.
Для сравнения выберите записи на одном языке, `russian` или `english`.
Без параметров служба читает `data/jarvis_ru/corpus_v1/train.jsonl`
и выбирает `0011,0012,0015`. Для проверки произношения можно добавить
`validation.jsonl` с полями `audio` и `text`. Все WAV должны находиться
внутри папки данных. В интерфейсе ассистента выбор можно задать
переменной `HOLOSTARK_DRAMA3_VOICE`. По умолчанию ассистент берёт первый
идентификатор из `DRAMA3_REFERENCES` в собственном окружении или `0011`.

Для запуска с одним образцом выполните из корня репозитория

```bash
scripts/setup_drama3.sh
DRAMA3_DATASET="$PWD/data/voice" DRAMA3_REFERENCES=0011 scripts/run_drama3.sh
```

Скрипт установки собирает сервер и CLI, создаёт окружение
`.models/audio.cpp/venv`, скачивает GGUF (22,9 ГиБ) и проверяет SHA-256.
Для создания окружения установщик берёт `python3` из `PATH`. Другой интерпретатор
можно указать в `DRAMA3_PYTHON`. Для другой архитектуры GPU задайте
`DRAMA3_CUDA_ARCH` перед сборкой. По умолчанию используется `120`.
Если уже работает другая большая модель, освободите GPU.

### Служба systemd

После `scripts/setup_drama3.sh` остановите ручной запуск, если он ещё работает.
Установщик определит корень репозитория и запишет его в локальный файл службы.
Если вы правили файл службы вручную, сохраните свои настройки перед его заменой.

```bash
python3 scripts/install_services.py holostark-drama3
systemctl --user daemon-reload
```

Для набора из примера выполните `systemctl --user edit holostark-drama3`
и сохраните в открывшемся редакторе отдельные настройки службы

```ini
[Service]
Environment=DRAMA3_DATASET=data/voice
Environment=DRAMA3_REFERENCES=0011
```

Запустите службу командой `systemctl --user start holostark-drama3`.
После переноса проекта повторите установку службы и `daemon-reload`, затем
выполните `systemctl --user restart holostark-drama3`. Настройки из `systemctl edit` сохранятся.

Whisper нужен только для проверки произношения. Модель запускается на CPU.
WER и CER оценивают совпадение текста, сходство тембра оценивается на слух.
Если локальных весов Whisper нет, скачайте их и перезапустите службу

```bash
.models/audio.cpp/venv/bin/hf download Systran/faster-whisper-large-v3 \
  --revision edaa852ec7e145841d8ffdb056a99866b5f0a478 \
  --local-dir .models/ASR--faster-whisper-large-v3
```

## API

[Документация HoloStark](http://127.0.0.1:8095/docs) описывает очередь заданий
и выдачу готового WAV 44,1 кГц. Синхронный запрос сохраняется в истории UI.

```bash
curl --fail-with-body http://127.0.0.1:8095/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"drama-3","voice":"0011","input":"Добрый вечер, сэр. [pause=400] Всё готово.","seed":3407}' \
  -o jarvis.wav
```

Метка `[pause=400]` добавляет 400 мс тишины между двумя отдельными генерациями.
Естественные паузы по краям сохраняются. Модель сама интерпретирует
`[sighs]` и `[laughs]`. Для проверки трёх референсов с Whisper отправьте
запрос, указав свои идентификаторы в `checkpoints`.

```bash
curl -fsS http://127.0.0.1:8095/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"checkpoints":["0011","0012","0015"],"prompt_ids":["novel-1"],"seed":3407,"analyze":true}'
```

Поле `id` подставьте в `GET /api/jobs/{id}` или `http://127.0.0.1:8095/?job={id}`.
Для прямого доступа к потоку audio.cpp используйте локальный порт 18095.
Запросы к этому порту обходят историю, обработку точных пауз и оценку HoloStark.

```bash
curl -NfsS http://127.0.0.1:18095/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"drama-3","voice":"0011","input":"Сэр, все системы в норме.","response_format":"pcm","stream_format":"sse","seed":3407}'
```

Оба сервера слушают только 127.0.0.1. Порты задаются переменными
`DRAMA3_PORT` и `DRAMA3_NATIVE_PORT`. Переменная `DRAMA3_REFERENCES`
задаёт список записей через запятую, первая выбирается по умолчанию.
`DRAMA3_CPU_LAYERS` указывает, сколько из 40 слоёв экспертов разместить на CPU
(по умолчанию 22).
При нехватке видеопамяти увеличьте значение и перезапустите службу.
