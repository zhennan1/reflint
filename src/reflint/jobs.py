"""Web 端的后台核查任务：排队、进度、取消和访问限制。

只在内存中保存，进程重启后清空；任务结束后保留 ttl 秒供页面取回报告，到时自动删除。
任务编号是随机串，拿不到编号就取不到报告。只支持单进程部署（uvicorn --workers 1）。
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
WINDOW_SECONDS = 3600.0


class JobRejected(RuntimeError):
    """任务没有被接收，原因可以直接给用户看。"""

    def __init__(self, message: str, status_code: int = 429) -> None:
        super().__init__(message)
        self.status_code = status_code


class JobCancelled(RuntimeError):
    pass


@dataclass
class Job:
    id: str
    client: str
    total: int
    state: str = QUEUED
    done: int = 0
    result: Any = None
    future: Optional[Future] = field(default=None, repr=False)
    stop: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def active(self) -> bool:
        return self.state in (QUEUED, RUNNING)


class JobQueue:
    def __init__(
        self,
        max_running: int = 2,
        max_queued: int = 20,
        max_active_per_client: int = 3,
        refs_per_hour: int = 600,
        ttl: float = 1800.0,
    ) -> None:
        """refs_per_hour 是每个访问者每小时可核查的条数，0 表示不限。"""
        self.max_running = max_running
        self.max_queued = max_queued
        self.max_active_per_client = max_active_per_client
        self.refs_per_hour = refs_per_hour
        self.ttl = ttl
        self._jobs: Dict[str, Job] = {}  # 按提交顺序
        self._usage: Dict[str, Deque[Tuple[float, int]]] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=max_running, thread_name_prefix="reflint-job")

    def submit(self, client: str, total: int, run: Callable[[Callable[[int], None]], Any]) -> Job:
        """run 接收进度回调，返回值存进 job.result。"""
        job = Job(secrets.token_urlsafe(16), client, total)
        with self._lock:
            self._admit(client, total)
            self._jobs[job.id] = job
            job.future = self._pool.submit(self._run, job, run)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def ahead(self, job: Job) -> int:
        """排在前面、还没开始的任务数。"""
        count = 0
        with self._lock:
            for other in self._jobs.values():
                if other is job:
                    break
                count += other.state == QUEUED
        return count

    def cancel(self, job: Job) -> None:
        """排队中的立即取消；运行中的在当前几条查完后停下。"""
        job.stop.set()
        if job.future is not None and job.future.cancel():
            self._finish(job, CANCELLED)

    def shutdown(self) -> None:
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            if job.active:
                self.cancel(job)
        self._pool.shutdown(wait=False)

    # ---- 内部 ----
    def _admit(self, client: str, total: int) -> None:
        active = [j for j in self._jobs.values() if j.active]
        if len(active) >= self.max_running + self.max_queued:
            raise JobRejected("当前排队的任务较多，请稍后再试。", 503)
        if sum(j.client == client for j in active) >= self.max_active_per_client:
            raise JobRejected(f"同一网络最多同时进行 {self.max_active_per_client} 个核查任务，请等前面的任务完成后再提交。")
        if not self.refs_per_hour:
            return
        now = time.monotonic()
        for key in list(self._usage):  # 过期的访问记录不保留
            used = self._usage[key]
            while used and now - used[0][0] >= WINDOW_SECONDS:
                used.popleft()
            if not used:
                del self._usage[key]
        spent = sum(count for _, count in self._usage.get(client, ()))
        if spent + total > self.refs_per_hour:
            raise JobRejected(
                f"同一网络每小时最多核查 {self.refs_per_hour} 条，最近一小时已提交 {spent} 条，请稍后再试或减少条数。"
            )
        self._usage.setdefault(client, deque()).append((now, total))

    def _run(self, job: Job, run: Callable[[Callable[[int], None]], Any]) -> Any:
        def progress(done: int) -> None:
            if job.stop.is_set():
                raise JobCancelled()
            job.done = done

        job.state = RUNNING
        try:
            progress(0)
            job.result = run(progress)
        except JobCancelled:
            self._finish(job, CANCELLED)
            raise
        except Exception:
            logger.exception("核查任务失败")
            self._finish(job, FAILED)
            raise
        self._finish(job, DONE)
        return job.result

    def _finish(self, job: Job, state: str) -> None:
        job.state = state
        timer = threading.Timer(self.ttl, self._forget, (job.id,))
        timer.daemon = True
        timer.start()

    def _forget(self, job_id: str) -> None:
        with self._lock:
            self._jobs.pop(job_id, None)
