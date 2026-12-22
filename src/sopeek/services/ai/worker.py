"""Qt thread-pool bridge for AI Agent streaming."""
from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Signal

from sopeek.core import pools as thread_pools

from .agent import AIAgentService
from .models import AIError, ChatMessage, StreamEvent

# 增量 token 合并窗口（秒）：位于 16~33ms 区间，避免逐 token 跨线程发 Qt 信号淹没 UI 线程。
_TOKEN_COALESCE_INTERVAL_SEC: float = 0.024
_COALESCEABLE_KINDS = frozenset({"text", "reasoning"})


class AIWorkerSignals(QObject):
    event = Signal(object)
    finished = Signal(object)
    failed = Signal(object)


class AIWorker(QRunnable):
    def __init__(
        self,
        agent: AIAgentService,
        messages: list[ChatMessage],
        *,
        coalesce_interval_s: float = _TOKEN_COALESCE_INTERVAL_SEC,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.agent = agent
        self.messages = messages
        self.kwargs = kwargs
        self._coalesce_interval_s = max(0.0, float(coalesce_interval_s))
        self.signals = AIWorkerSignals()
        self.cancel_event = threading.Event()
        self.kwargs["cancel"] = self.cancel_event

    def start(self) -> None:
        thread_pools.pool("net").start(self)

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        pending_kind: str | None = None
        pending_chunks: list[str] = []
        last_emit_ts: float = time.monotonic()

        def _flush() -> None:
            nonlocal pending_kind, last_emit_ts
            if pending_kind is not None and pending_chunks:
                merged = "".join(pending_chunks)
                pending_chunks.clear()
                self.signals.event.emit(StreamEvent(pending_kind, text=merged))
                last_emit_ts = time.monotonic()
            pending_kind = None

        try:
            for event in self.agent.stream(self.messages, **self.kwargs):
                is_coalesceable = (
                    isinstance(event, StreamEvent)
                    and event.kind in _COALESCEABLE_KINDS
                    and event.tool_call is None
                    and event.error is None
                    and not event.data
                )
                if is_coalesceable:
                    if pending_kind is not None and pending_kind != event.kind:
                        _flush()
                    if pending_kind is None:
                        pending_kind = event.kind
                    if event.text:
                        pending_chunks.append(event.text)
                    now = time.monotonic()
                    if (
                        self._coalesce_interval_s <= 0.0
                        or (now - last_emit_ts) >= self._coalesce_interval_s
                    ):
                        _flush()
                else:
                    _flush()
                    self.signals.event.emit(event)
                    last_emit_ts = time.monotonic()
            _flush()
            self.signals.finished.emit(None)
        except AIError as exc:
            _flush()
            self.signals.failed.emit(exc)
        except Exception as exc:
            _flush()
            self.signals.failed.emit(AIError(str(exc)))


__all__ = ["AIWorker", "AIWorkerSignals"]
