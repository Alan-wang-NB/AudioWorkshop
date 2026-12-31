"""任务队列 —— 常驻 worker + 条件变量唤醒。

修复点：
1. worker 常驻，用 Condition 等待，不主动退出
2. start() 幂等且能重启
3. cancel() 对 PENDING 任务立即置 CANCELLED
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

from . import engine, profiles


class State(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Task:
    id: int
    src: Path
    dst: Path
    profile_key: str
    state: State = State.PENDING
    progress: float = 0.0
    elapsed: float = 0.0
    size: int = 0
    error: str = ""
    stderr_tail: str = ""
    options: dict = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "src": str(self.src),
            "dst": str(self.dst),
            "name": self.src.name,
            "profile": self.profile_key,
            "state": self.state.value,
            "progress": round(self.progress, 1),
            "elapsed": round(self.elapsed, 2),
            "size": self.size,
            "error": self.error,
            "stderr": self.stderr_tail,
        }


class Queue:
    """常驻线程池队列。"""

    def __init__(self, concurrency: int = 4):
        self.concurrency = max(1, int(concurrency))
        self._tasks: dict[int, Task] = {}
        self._reserved: set[Path] = set()
        self._pending: deque[int] = deque()
        self._running = 0
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._next_id = 1
        self._cancel_flags: dict[int, threading.Event] = {}
        self._threads: list[threading.Thread] = []
        self._shutdown = False

        # 回调
        self.on_change: Callable[[], None] | None = None
        self.on_task_done: Callable[[Task], None] | None = None

        # 编码选项
        self.keep_metadata = True
        self.volume_normalize = False
        self.channels = -1
        self.wav_bit_depth = "s16le"
        self.sample_rate = "source"

    # ---------- 任务管理 ----------
    def _unique_dst(self, dst: Path) -> Path:
        """分配唯一输出路径。调用方必须持有 self._cv。

        同时避开两类冲突：
        1. 磁盘上已存在的文件
        2. 队列里还没清掉的任务（含正在转换、产物尚未落盘的）
        之前只判断磁盘，同一批入队的同名文件会拿到同一个输出路径，
        后完成的那个把先完成的产物覆盖掉，而队列里两条都显示"完成"。
        """
        cand = dst
        i = 2
        while cand in self._reserved or cand.exists():
            cand = dst.with_name(f"{dst.stem} ({i}){dst.suffix}")
            i += 1
        return cand

    def add(self, src: Path, dst: Path, profile_key: str) -> Task:
        """入队。dst 只作为"期望的文件名"，真实输出名在锁内排重后确定。"""
        with self._cv:
            dst = self._unique_dst(Path(dst))
            t = Task(id=self._next_id, src=Path(src), dst=dst,
                     profile_key=profile_key)
            # 入队时记录参数，后续偏好变更不影响等待中的任务。
            t.options = dict(keep_metadata=self.keep_metadata, volume_normalize=self.volume_normalize,
                             channels=self.channels, wav_bit_depth=self.wav_bit_depth,
                             sample_rate=self.sample_rate)
            self._reserved.add(dst)
            self._pending.append(t.id)
            self._tasks[t.id] = t
            self._cancel_flags[t.id] = threading.Event()
            self._next_id += 1
            self._cv.notify_all()      # 唤醒空闲 worker
        self._notify()
        return t

    def get(self, tid: int) -> Task | None:
        with self._lock:
            return self._tasks.get(tid)

    def cancel(self, tid: int) -> bool:
        """取消任务。PENDING 立即置 CANCELLED；RUNNING 设 flag 让 worker 处理。"""
        changed = False
        with self._cv:
            t = self._tasks.get(tid)
            if not t:
                return False
            if t.state in (State.DONE, State.FAILED, State.CANCELLED):
                return False

            ev = self._cancel_flags.get(tid)
            if ev:
                ev.set()

            if t.state == State.PENDING:
                t.state = State.CANCELLED
                t.error = "已取消"
                changed = True
                self._cv.notify_all()
        self._notify()
        if changed and self.on_task_done:
            try:
                self.on_task_done(self._tasks.get(tid))
            except Exception:
                pass
        return True

    def cancel_all(self) -> int:
        with self._lock:
            ids = [tid for tid, t in self._tasks.items()
                   if t.state in (State.PENDING, State.RUNNING)]
        n = 0
        for tid in ids:
            if self.cancel(tid):
                n += 1
        return n

    def clear_finished(self) -> int:
        with self._cv:
            dead = [tid for tid, t in self._tasks.items()
                    if t.state in (State.DONE, State.FAILED, State.CANCELLED)]
            for tid in dead:
                self._reserved.discard(self._tasks.pop(tid).dst)
                self._cancel_flags.pop(tid, None)
            self._pending = deque(i for i in self._pending if i in self._tasks)
        self._notify()
        return len(dead)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [t.to_dict() for t in self._tasks.values()]

    def status(self) -> dict:
        """同一把锁下读取，避免队列完成瞬间出现状态和统计不一致。"""
        with self._lock:
            return {"tasks": self.snapshot(), "stats": self.stats()}

    def stats(self) -> dict:
        with self._lock:
            total = len(self._tasks)
            done = sum(1 for t in self._tasks.values() if t.state == State.DONE)
            failed = sum(1 for t in self._tasks.values() if t.state == State.FAILED)
            cancelled = sum(1 for t in self._tasks.values() if t.state == State.CANCELLED)
            running = sum(1 for t in self._tasks.values() if t.state == State.RUNNING)
            pending = sum(1 for t in self._tasks.values() if t.state == State.PENDING)
        finished = done + failed + cancelled
        return {
            "total": total, "done": done, "failed": failed,
            "cancelled": cancelled, "running": running, "pending": pending,
            "percent": round(finished / total * 100, 1) if total else 0.0,
            "active": len([t for t in self._threads if t.is_alive()]) > 0,
        }

    # ---------- 执行 ----------
    def start(self) -> None:
        """幂等启动：缺几个 worker 就补几个。"""
        with self._cv:
            self._shutdown = False
            alive = [t for t in self._threads if t.is_alive()]
            need = self.concurrency - len(alive)
            if need <= 0:
                self._cv.notify_all()
                return
            for i in range(need):
                th = threading.Thread(
                    target=self._worker,
                    name=f"as-worker-{len(alive)+i}",
                    daemon=True,
                )
                th.start()
                alive.append(th)
            self._threads = alive
            self._cv.notify_all()
        self._notify()

    def shutdown(self, wait: bool = True) -> None:
        with self._cv:
            self._shutdown = True
            self._cv.notify_all()
        if wait:
            for th in self._threads:
                th.join(timeout=10)
        self._threads = []
        self._notify()

    def _pick_next(self) -> Task | None:
        """在锁内取下一个 PENDING，并遵守当前并发上限。

        之前只要队列里有 PENDING 就取，worker 线程数又只增不减，
        导致设置页把并发调低后完全不起作用（8 降到 2，仍然 8 路 ffmpeg）。
        """
        if self._running >= self.concurrency:
            return None
        while self._pending:
            t = self._tasks.get(self._pending.popleft())
            if t and t.state == State.PENDING:
                self._running += 1
                t.state = State.RUNNING
                return t
        return None

    def _worker(self) -> None:
        while True:
            with self._cv:
                if self._shutdown:
                    return

                t = self._pick_next()
                if t is None:
                    # 没活，等待下一次入队、任务结束或配置变更
                    self._cv.wait()
                    continue

            # 有活了，出锁执行
            self._notify()
            flag = self._cancel_flags.get(t.id)

            if flag and flag.is_set():
                with self._cv:
                    self._running -= 1
                    t.state = State.CANCELLED
                    t.error = "已取消"
                    self._cv.notify_all()
                self._notify()
                self._fire_done(t)
                continue

            try:
                r = engine.convert(
                    t.src, t.dst, t.profile_key,
                    **t.options,
                    cancel_flag=flag,
                    progress_cb=self._progress_cb(t.id),
                )
            except Exception as ex:
                from .engine import Result
                r = Result(ok=False, src=str(t.src), error=f"{type(ex).__name__}: {ex}")

            with self._cv:
                self._running -= 1
                t.elapsed = r.elapsed
                if r.cancelled:
                    t.state = State.CANCELLED
                    t.error = "已取消"
                elif r.ok:
                    t.state = State.DONE
                    t.size = r.size
                    t.progress = 100.0
                else:
                    t.state = State.FAILED
                    t.error = r.error or "未知错误"
                    t.stderr_tail = r.stderr_tail
                self._cv.notify_all()      # 腾出并发名额，叫醒等待中的 worker

            self._notify()
            self._fire_done(t)

    def _fire_done(self, t: Task) -> None:
        if self.on_task_done:
            try:
                self.on_task_done(t)
            except Exception:
                pass

    def _progress_cb(self, tid: int):
        """返回把进度写回任务对象的回调；前端轮询 /api/queue 时读到 progress。"""
        def cb(pct: float) -> None:
            with self._cv:
                t = self._tasks.get(tid)
                if t is not None and t.state == State.RUNNING:
                    t.progress = round(float(pct), 1)
        return cb

    def _notify(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass
