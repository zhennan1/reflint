"""后台任务、访问限制，以及公开部署时暴露的数据源问题。"""

import threading
import time

import httpx
import pytest

from reflint.agent import Checker
from reflint.jobs import CANCELLED, DONE, FAILED, QUEUED, JobQueue, JobRejected
from reflint.models import Reference
from reflint.net import SafeClient
from reflint.sources import ArxivSource, OpenAlexSource


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "等待超时"
        time.sleep(0.01)


@pytest.fixture
def gate():
    event = threading.Event()
    yield event
    event.set()


def blocked(gate):
    def run(progress):
        gate.wait(5)
        progress(1)
        return "report"

    return run


def test_progress_result_and_expiry():
    queue = JobQueue(ttl=0.2)
    job = queue.submit("a", 2, lambda progress: [progress(1), progress(2), "report"][-1])
    assert job.future.result(5) == "report"
    assert (job.state, job.done, queue.get(job.id)) == (DONE, 2, job)
    wait_until(lambda: queue.get(job.id) is None)
    queue.shutdown()


def test_failed_job_is_reported_not_raised_to_queue():
    queue = JobQueue()
    job = queue.submit("a", 1, lambda progress: 1 / 0)
    wait_until(lambda: job.state == FAILED)
    assert queue.submit("a", 1, lambda progress: "ok").future.result(5) == "ok"
    queue.shutdown()


def test_queue_position_limits_and_cancel(gate):
    queue = JobQueue(max_running=1, max_queued=2, max_active_per_client=2)
    running = queue.submit("a", 1, blocked(gate))
    wait_until(lambda: running.state != QUEUED)
    second = queue.submit("a", 1, blocked(gate))
    with pytest.raises(JobRejected) as error:
        queue.submit("a", 1, blocked(gate))
    assert error.value.status_code == 429
    third = queue.submit("b", 1, blocked(gate))
    assert (queue.ahead(second), queue.ahead(third)) == (0, 1)
    with pytest.raises(JobRejected) as error:
        queue.submit("c", 1, blocked(gate))
    assert error.value.status_code == 503

    queue.cancel(second)
    assert second.state == CANCELLED and queue.ahead(third) == 0
    queue.cancel(running)
    gate.set()
    wait_until(lambda: running.state == CANCELLED)
    assert third.future.result(5) == "report"
    queue.shutdown()


def test_hourly_limit_counts_references_per_client(monkeypatch):
    queue = JobQueue(refs_per_hour=5)
    queue.submit("a", 4, lambda progress: None).future.result(5)
    with pytest.raises(JobRejected, match="最近一小时已提交 4 条"):
        queue.submit("a", 2, lambda progress: None)
    queue.submit("b", 5, lambda progress: None).future.result(5)
    now = time.monotonic()
    monkeypatch.setattr("reflint.jobs.time.monotonic", lambda: now + 3601)
    queue.submit("a", 5, lambda progress: None).future.result(5)
    assert set(queue._usage) == {"a"}  # 过期的来源地址已清除
    queue.shutdown()


def test_check_all_keeps_order_and_stops_when_progress_raises(monkeypatch):
    checker = Checker(sources=[], max_workers=1)
    refs = [Reference(raw=str(i), key=str(i)) for i in range(20)]
    seen = []
    assert [r.reference.key for r in checker.check_all(refs, seen.append)] == [r.key for r in refs]
    assert seen == list(range(1, 21))

    started = []
    monkeypatch.setattr(checker, "check", lambda ref: (started.append(ref), time.sleep(0.02)))

    def stop(done):
        raise RuntimeError("stop")

    with pytest.raises(RuntimeError):
        checker.check_all(refs, stop)
    assert len(started) < 5


def test_openalex_key_is_sent_as_header_only(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"results": []})

    def search():
        client = SafeClient(transport=httpx.MockTransport(handler), min_interval=0)
        OpenAlexSource(client).search(Reference(raw="T", title="T"), "T")
        client.close()
        return requests[-1]

    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    assert "authorization" not in search().headers
    monkeypatch.setenv("OPENALEX_API_KEY", " demo-key ")
    request = search()
    assert request.headers["authorization"] == "Bearer demo-key"
    assert "demo-key" not in str(request.url)


def test_arxiv_skips_title_plus_author_query():
    queries = []

    def handler(request):
        queries.append(request.url.params["search_query"])
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"/>')

    client = SafeClient(transport=httpx.MockTransport(handler), min_interval=0)
    ref = Reference(raw="x", title="A made up title", authors=["Smith J", "Zhang L"])
    result = Checker(sources=[ArxivSource(client)]).check(ref)
    client.close()
    assert queries == ['ti:"A made up title"']
    assert [(a.source, a.status.value) for a in result.attempts] == [("arxiv", "miss")]
