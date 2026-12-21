"""Private monitor messages. Never add them to the board snapshot or voice context."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import ControlId, InboxSettings


class Reply(BaseModel):
    # Preserve the exact reviewed text, including newlines and indentation.
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    id: ControlId
    answer: str = Field(min_length=1, max_length=2000)

    @field_validator("answer")
    @classmethod
    def printable(cls, value):
        if not value.strip() or re.search(r"[\x00-\x09\x0b-\x1f\u202a-\u202e\u2066-\u2069]", value):
            raise ValueError("Invalid reply")
        return value


class Question(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    id: ControlId
    channel: str = Field(min_length=1, max_length=100)
    sender: str = Field(min_length=1, max_length=200)
    subject: str = Field(min_length=1, max_length=300)
    question: str = Field(max_length=4000)
    received: str = Field(max_length=100)
    updated: str = Field(max_length=100)
    status: Literal["open", "queued", "sending", "sent", "stale", "uncertain", "unavailable"]
    reference: str = ""
    link: str = ""

    @classmethod
    def from_row(cls, row: dict, config: InboxSettings):
        if not isinstance(row, dict) or not isinstance(row.get("channel"), str):
            raise TypeError("Invalid question")
        reference = link = ""
        if config.reference_field:
            reference = str(row.get(config.reference_field))
            if not re.fullmatch(r"[0-9]{1,24}", reference):
                raise ValueError("Invalid reference")
            if config.link_prefix:
                link = config.link_prefix + reference
        # Only local configuration can define a link or a destination label.
        return cls(id=row.get("id"), channel=config.channels.get(row["channel"]),
                   sender=row.get(config.sender_field), subject=row.get(config.subject_field),
                   status=row.get("status"), question=row.get("question"),
                   received=row.get("received"), updated=row.get("updated"),
                   reference=reference, link=link)
