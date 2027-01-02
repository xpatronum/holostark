"""Shared text parsing and enrollment prompts, independent of audio backends."""

import re

PHRASES = [
    "Сегодня я проверяю, как хорошо микрофон слышит мой голос.",
    "Открой окно и посмотри, какая сейчас погода за городом.",
    "Через несколько минут мы продолжим работу над нашим проектом.",
    "Завтра утром я собираюсь поехать в центр и встретиться с друзьями.",
    "Я хочу услышать музыку и немного отдохнуть после работы.",
    "Посмотри, сколько времени осталось до начала нашего совещания.",
    "Как только стемнеет, в доме зажгутся все лампы.",
    "Прочитай мне последние сообщения и напомни о планах на вечер.",
]


def words(text):
    return re.findall(r"[^\W_]+", text.casefold().replace("ё", "е"))


def is_call(text, name=None):
    tokens = words(text)
    if name is not None:
        prefix = words(name)
        return bool(prefix and tokens[:len(prefix)] == prefix)
    # Also recognize the console persona in typed display shortcuts.
    return bool(tokens and tokens[0] in {"джарвис", "джервис", "джарвес", "jarvis"})
