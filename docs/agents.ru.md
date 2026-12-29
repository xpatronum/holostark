# Свой агент на Python

[Через терминал](#через-терминал) · [Telegram](#подключить-telegram) · [Доска](#через-интерфейс) · [Свой API](#поручить-настройку) · [EN](agents.md)

## Через терминал

На macOS или Linux установите [uv](https://docs.astral.sh/uv/getting-started/installation/) и откройте корень проекта. При первом запуске `uv` установит зависимости. Оба примера работают без Docker, модели и ключей. Если вы уже прошли пример с `queue` из [README](../README.md#build-your-first-agent), переходите к [Telegram](#подключить-telegram).

```sh
uv run --locked holostark-agent new queue
uv run --locked holostark-agent run queue
```

Первая команда создаёт папку `agents/queue/`. Вторая запускает проверку. Последняя строка вывода — `demo / queue · done · Hello from queue`.

```text
agents/queue/
├── agent.json    # {"run": "demo", "title": "queue"}
└── agent.py      # class Agent(LocalAgent)
```

Теперь посчитаем задания в очереди. Замените содержимое `agents/queue/agent.py` следующим кодом.

```python
from src.holostark.sdk import LocalAgent


class Agent(LocalAgent):
    def check(self) -> str:
        jobs = self.directory.glob("*.job")
        return f"pending={sum(job.is_file() for job in jobs)}"
```

```sh
touch agents/queue/build.job
uv run --locked holostark-agent run queue
```

```text
demo / queue · working · Check started
demo / queue · done · pending=1
```

[`LocalAgent`](../src/holostark/sdk/runtime.py) реализует [`IAgent`](../src/holostark/agent.py). Метод `check()` выполняет одну проверку и возвращает общедоступный отчёт длиной от 1 до 500 символов. SDK сохраняет результат и не даёт запустить две проверки одновременно. Регистрировать класс в исходниках HoloStark не нужно.

| Задача | Что использовать |
| --- | --- |
| Читать файлы, опрашивать API или ленту | [`LocalAgent.check()`](agents.md#connect-an-api) |
| Подключить сервис со своим планировщиком | [`IAgent`](agents.md#native-python-agents) с методами `run`, `status`, `pause`, `resume` |
| Показывать метрики без запуска работы | [`IMonitor.observe()`](agents.md#monitor-a-worker-or-an-external-result) |
| Публиковать состояние из скрипта на любом языке | [`holostark-agent update`](agents.md#connect-another-agent) |

## Подключить Telegram

Если вы уже создали `news` по инструкции из README или через форму, выполните только вторую команду.

```sh
uv run --locked holostark-agent new news --template telegram
uv run --locked holostark-agent run news
```

```text
demo / news · working · Check started
demo / news · working · Reading sample posts
demo / news · done · Telegram mode=sample posts=2 matches=1
```

В режиме `sample` агент читает три тестовых поста. Два относятся к выбранному каналу `@demo_news`, один из них содержит ключевое слово. Агент игнорирует пост из другого канала. Сеть и токен для этой проверки не нужны.

Для реальных постов нужен отдельный бот. [Добавьте его в нужные каналы](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get). Метод [`getUpdates`](https://core.telegram.org/bots/api#getupdates) читает общую очередь бота, включая обновления вне фильтра. Используйте один экземпляр агента и бота без webhook. Список каналов фильтрует входящие посты и не даёт доступа к архиву.

1. Вставьте токен в пустой файл `agents/news/bot.token`. Шаблон создаёт его с правами `0600`. Храните токен только у себя.
2. Замените содержимое `agents/news/channels.json`. Укажите каналы по `@username` или отрицательному числовому ID в кавычках. Фильтр ищет любое ключевое слово в тексте или подписи без учёта регистра. Пустой список слов пропускает все посты из выбранных каналов.

```json
{
  "mode": "live",
  "channels": ["@your_channel", "-1001234567890"],
  "keywords": ["python", "release"],
  "timeout_seconds": 5
}
```

3. Для одной проверки выполните `uv run --locked holostark-agent run news`. Для регулярной проверки оставьте следующую команду в открытом терминале. Интервал в секундах отсчитывается с конца проверки. Остановка — Ctrl+C.

```sh
uv run --locked holostark-agent run news --every 60
```

За раз агент читает до 100 обновлений. На доске видны только счётчики. Курсор и пары ID канала и сообщения для совпадений последней непустой порции сохраняются в `agents/news/.telegram.json`. Бот ничего не отправляет.

## Через интерфейс

```sh
uv run --locked holostark-agent board
```

Откройте ссылку из терминала. Если порт 8097 занят, добавьте `--port 8098`. Доска подхватит созданных агентов и покажет последние 16 событий каждого. Через форму можно создать агента из тех же шаблонов. ID задаёт имя папки, а `run` объединяет карточки в канале проекта. Каналы Telegram задаются отдельно в `channels.json`.

```sh
uv run --locked holostark-agent list
uv run --locked holostark-agent status queue
uv run --locked holostark-agent pause queue
uv run --locked holostark-agent resume queue
```

Пауза позволяет текущей проверке закончиться и сохраняется при перезапуске. Снятие с паузы разрешает следующую проверку. Для немедленного запуска используйте `run`.

## Поручить настройку

Передайте помощнику в редакторе адрес API, пример ответа без секретов, фильтр и ожидаемый результат.

> Создай локального агента `tickets` в канале проекта `ops`. Используй `GET /issues` с тайм-аутом 5 секунд. На ответе `{"items":[{"status":"open"},{"status":"closed"}]}` покажи `open=1`. Помести клиент в `client.py`, проверь на имитации API и покажи, где локально задать базовый URL и токен. Не включай в отчёт текст задач и ключи.

Для Telegram можно использовать готовый шаблон.

> Создай агента `releases` в канале проекта `studio` через `holostark-agent new` с шаблоном `telegram`. Нужны посты со словами «релиз» или «обновление». Показывай только счётчики. Проверь на тестовых данных и покажи, где указать мои каналы. Токен я добавлю локально.

Для своего API положите `client.py` рядом с `agent.py` и импортируйте клиент через `from .client import Client`. Выполняйте запросы внутри `check()`. Код запускается с правами вашего пользователя. Проверяйте его перед запуском. Флаг `--publish` управляет только [доставкой отчётов в общую рабочую область](agents.md#connect-local-agents-to-an-existing-workspace).
