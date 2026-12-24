"""工具调用参数流的节流：首帧与 id / name 变化立即下发，纯 arguments 增量按时间窗合并。"""

import asyncio

FLUSH_INTERVAL = 0.06


class ToolCallThrottle:
    """单次 LLM 请求内使用。payload 形如 {"index", "call_id", "name", "delta"}。

    lock 与调用方的其他流式下发共用：保证定时器尾包与主路径的事件按序号顺序发出。
    """

    def __init__(self, emit, lock: asyncio.Lock):
        self._emit = emit
        self._lock = lock
        self._heads: dict[int, tuple[str, str]] = {}  # index -> 已见到的 (call_id, name)
        self._pending: dict[int, dict] = {}           # index -> 尚未下发的合并 payload
        self._timers: set[asyncio.Task] = set()

    async def feed(self, payload: dict):
        index = payload["index"]
        head = (payload["call_id"], payload["name"])
        buffered = self._pending.get(index)
        delta = (buffered["delta"] if buffered else "") + payload["delta"]
        if self._heads.get(index) != head:
            self._heads[index] = head
            self._pending[index] = {**payload, "delta": delta}
            await self._send(index)
        elif payload["delta"]:
            self._pending[index] = {**payload, "delta": delta}
            if not buffered:
                timer = asyncio.create_task(self._send_later(index))
                self._timers.add(timer)
                timer.add_done_callback(self._timers.discard)

    async def _send(self, index: int):
        async with self._lock:
            # 取锁后再出队：等锁期间到达的增量一并带走
            payload = self._pending.pop(index, None)
            if payload:
                await self._emit(payload)

    async def _send_later(self, index: int):
        await asyncio.sleep(FLUSH_INTERVAL)
        await self._send(index)

    async def flush(self):
        """送出全部尾包；返回时在途的下发也已完成"""
        async with self._lock:
            for index in sorted(self._pending):
                await self._emit(self._pending.pop(index))

    def close(self):
        """取消定时器，丢弃未送出的内容（停止时草稿本就作废）"""
        for timer in self._timers:
            timer.cancel()
        self._pending.clear()
