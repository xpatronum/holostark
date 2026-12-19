"""Optional export of conversation milestones. The display uses the live socket."""
from contextlib import suppress
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
import uuid


class VoiceEvents:
    stages = frozenset({
        "inspect", "done", "blocked", "interrupted",
        "tool_started", "tool_completed", "subagent_started", "approval_required",
    })

    def __init__(self):
        self.thread = uuid.uuid4().hex
        self.inbox = os.getenv("HOLOSTAR_INBOX")

    def __call__(self, stage: str) -> None:
        if not self.inbox or stage not in self.stages:
            return
        record = dict(id=uuid.uuid4().hex, at=time.time_ns() // 1_000_000, source="voice",
                      event=stage, thread=self.thread)
        with suppress(OSError):
            with NamedTemporaryFile(dir=self.inbox, prefix=".event-", delete=False) as tmp:
                try:
                    tmp.write(json.dumps(record).encode())
                    tmp.close()
                    os.replace(tmp.name, Path(self.inbox) / (record["id"] + ".json"))
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
