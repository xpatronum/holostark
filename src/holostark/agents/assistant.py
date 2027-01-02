"""One explicit model task. Only the completion notice goes to the board."""

import asyncio
from pathlib import Path

from pydantic import ValidationError

from ..config import ConsoleConfig
from ..errors import AgentError
from ..harness.mask import AgentRequest
from ..registry import build_harness
from .files import write_text
from .manifest import AssistantManifest


async def run_assistant(config: AssistantManifest, instructions: str, output: Path) -> str:
    try:
        settings = ConsoleConfig.model_validate({"harness": config.harness, "llm": config.llm})
    except ValidationError:
        raise AgentError("Check harness, llm and required environment variables.") from None
    request = AgentRequest(
        messages=[
            {"role": "system", "content": instructions},
            {"role": "user", "content": config.task},
        ],
        spoken=False,
    )
    harness = build_harness(settings)
    try:
        async with asyncio.timeout(config.timeout):
            answer = await harness.collect(request)
    except BaseException:
        await harness.cancel()
        raise
    finally:
        await harness.close()
    write_text(output, answer + "\n")
    return f"Saved reply to {output.name}"
