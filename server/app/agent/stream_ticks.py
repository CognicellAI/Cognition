"""Poll durable control state even when an event source is silent or continuously busy."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextvars import copy_context
from typing import Any

STREAM_TICK = object()


async def with_stream_ticks(
    source: AsyncIterator[Any], interval: float
) -> AsyncGenerator[Any, None]:
    # Use a single context across next/close calls. Runtime spans may cross yields.
    context = copy_context()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + interval
    finished = object()
    pending = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(anext(source, finished), context=context)
            if loop.time() >= deadline:
                yield STREAM_TICK
                deadline = loop.time() + interval
            ready, _ = await asyncio.wait({pending}, timeout=max(0, deadline - loop.time()))
            if ready:
                item = pending.result()
                pending = None
                if item is finished:
                    break
                yield item
    finally:
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        if close := getattr(source, "aclose", None):
            await asyncio.create_task(close(), context=context)
