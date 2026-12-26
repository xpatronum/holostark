"""Environment shared by the API and one-off maintenance commands."""

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 28015
    database: str = "holostark_hub"
    user: str = "admin"
    password: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        return cls(
            host=cls.host,
            port=int(os.getenv("RETHINK_PORT", cls.port)),
            database=os.getenv("RETHINK_DB", cls.database),
            user=os.getenv("RETHINK_USER", cls.user),
            password=os.getenv("RETHINK_PASSWORD", ""),
        )
