"""Single model call with context supplied by the conversation."""
from collections.abc import AsyncIterator
from contextlib import aclosing

from src.llm.mask import ILLMProvider
from .mask import AgentEvent, AgentRequest, IAgentHarness, TextDelta, TurnCompleted


class DirectHarness(IAgentHarness):
    def __init__(self, provider: ILLMProvider):
        self.provider = provider

    async def stream(self, request: AgentRequest) -> AsyncIterator[AgentEvent]:
        async with aclosing(self.provider.stream(request.messages)) as deltas:
            async for text in deltas:
                if text:
                    yield TextDelta(text)
        yield TurnCompleted()
