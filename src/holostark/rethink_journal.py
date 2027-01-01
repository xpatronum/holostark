"""One activity and trace contract across the direct and socket database adapters."""

from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager

from .rethink_activity import ActivityLog
from .rethink_trace import TraceLog
from .workspace import ActivityEvent, TraceBatch


class RethinkJournal(ABC):
    def __init__(self, activity: ActivityLog, *, trace_page_bytes: int | None = None):
        self.log = activity
        self.trace_log = TraceLog(activity, page_bytes=trace_page_bytes)

    @abstractmethod
    def _connection(self) -> AbstractAsyncContextManager:
        """Open a bounded session for a single journal operation."""

    async def record_activity(self, data: ActivityEvent):
        async with self._connection() as conn:
            return await self.log.append(conn, data)

    async def activity(self, run=None, agent=None, parent=None, before=None, execution=None):
        async with self._connection() as conn:
            return await self.log.history(conn, run, agent, parent, before, execution)

    async def activity_events(self, run, execution, before=None, *, steps=False):
        async with self._connection() as conn:
            return await self.log.messages(conn, run, execution, before, steps=steps)

    async def record_trace(self, data: TraceBatch):
        async with self._connection() as conn:
            result = await self.trace_log.append(conn, data)
            self.log.view.observe_tools(data)
            return result

    async def traces(self, run, execution, before=None, known=None):
        async with self._connection() as conn:
            return await self.trace_log.history(conn, run, execution, before, known)
