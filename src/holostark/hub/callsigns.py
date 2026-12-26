"""Presentation identities for one mission. Storage keys always use the original agent ID."""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping

from .extension import plugin

_PROFILES = {
    "platform-lead": ("JARVIS", "Координатор"),
    "backend-engineer": ("REX", "Бэкенд"),
    "voice-tuner": ("FIVES", "Обучение"),
    "audio-research": ("ECHO", "Анализ речи"),
    "data-curator": ("TECH", "Данные"),
    "stream-qa": ("HUNTER", "Контроль качества"),
    "briefing-officer": ("TECH", "Документация"),
    "network-scout": ("ECHO", "Проверка связи"),
    "ui-designer": ("SABINE", "Интерфейс"),
    "codex-bridge": ("LINK", "Интеграции"),
}
_ALIASES = {
    "jarvis": "platform-lead",
    "root": "platform-lead",
    "coordinator": "platform-lead",
    "api-engineer": "backend-engineer",
    "gateway": "backend-engineer",
    "tuning": "voice-tuner",
    "bench": "stream-qa",
}
_STARS = (
    "ALTAIR",
    "VEGA",
    "RIGEL",
    "NOVA",
    "MIRA",
    "PULSAR",
    "LYRA",
    "SIRIUS",
    "ORION",
    "SOL",
    "ATLAS",
    "LUNA",
    "ASTRA",
    "POLARIS",
)
_HOOK_SUFFIX = re.compile(r"-[a-f0-9]{10}$")


def roster(agents: Iterable[str], *, joined: Mapping[str, int] | None = None) -> dict[str, dict]:
    """Resolve hook profiles, then disambiguate duplicates independently of status/update order."""
    result = {}
    counts = Counter()
    times = joined or {}
    agents = set(agents)
    profiles = {**_PROFILES, **plugin().profiles}
    reserved = {name for key, (name, _) in plugin().profiles.items() if key.replace("-", "_") in agents}
    for agent in sorted(agents, key=lambda key: (times.get(key, 0), key)):
        key = _HOOK_SUFFIX.sub("", agent.casefold().replace("_", "-"))
        profile = _ALIASES.get(key, key)
        if profile in profiles:
            name, role = profiles[profile]
        else:
            index = int.from_bytes(hashlib.sha256(agent.encode()).digest()[:4], "big")
            name, role = _STARS[index % len(_STARS)], "Агент"
            if name in reserved:
                name = "VEGA"
        counts[name] += 1
        result[agent] = {
            "callsign": name if counts[name] == 1 else f"{name}-{counts[name]}",
            "role": role,
            "commander": profile == "platform-lead",
        }
    return result
