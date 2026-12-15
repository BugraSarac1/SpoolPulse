"""Thread-safe olay yayıncısı (Server-Sent Events için)."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any, List, Optional, Set

log = logging.getLogger(__name__)


class EventBus:
    """MQTT/simülasyon thread'lerinden gelen olayları asyncio kuyruklarına dağıtır."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: Set[asyncio.Queue] = set()
        self._lock = threading.Lock()
        self.history: List[dict] = []  # testler için son olaylar

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _deliver(self, message: str) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(message)

    def publish(self, event_type: str, data: Any = None) -> None:
        payload = {"type": event_type, "data": data}
        self.history.append(payload)
        if len(self.history) > 300:
            del self.history[:100]
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        message = json.dumps(payload, default=str, ensure_ascii=False)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        try:
            if running is loop:
                self._deliver(message)
            else:
                loop.call_soon_threadsafe(self._deliver, message)
        except RuntimeError:  # loop kapanıyor
            log.debug("Event loop kapalı, olay atlandı: %s", event_type)

    def toast(self, message: str, level: str = "info") -> None:
        self.publish("toast", {"message": message, "level": level})
