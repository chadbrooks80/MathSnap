"""SSE behaviour over a real uvicorn server on a real socket."""
import json
import queue
import threading
import time

import httpx

from tests.conftest import FakeAnalyzer


def listen(url, out: queue.Queue, stop: threading.Event):
    """Collect (event, data) tuples from the SSE stream until stop is set."""
    with httpx.Client(timeout=None) as c:
        with c.stream("GET", url + "/api/events") as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            event = None
            for line in r.iter_lines():
                if stop.is_set():
                    break
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: ") and event:
                    out.put((event, json.loads(line[6:])))
                    event = None


def collect(q, n, timeout=5):
    got = []
    deadline = time.time() + timeout
    while len(got) < n and time.time() < deadline:
        try:
            got.append(q.get(timeout=0.1))
        except queue.Empty:
            pass
    return got


def test_events_for_one_job_and_client_tracking(live_server):
    srv = live_server()
    q, stop = queue.Queue(), threading.Event()
    t = threading.Thread(target=listen, args=(srv.url, q, stop), daemon=True)
    t.start()
    srv.wait_clients(1)
    assert collect(q, 1)[0][0] == "hello"

    res = srv.manager.trigger()
    assert res.started
    srv.manager.wait_idle()
    got = collect(q, 3)
    assert [(e, d["status"]) for e, d in got] == [
        ("status_changed", "capturing"), ("status_changed", "analyzing"), ("lesson_ready", "completed")]
    assert all(d["jobId"] == res.jobId for _, d in got)
    assert collect(q, 1, timeout=0.5) == []  # exactly one event per transition

    health = httpx.get(srv.url + "/health").json()
    assert health["connectedClients"] == 1
    stop.set()


def test_disconnect_removes_client_and_blocks_capture(live_server):
    srv = live_server()
    with httpx.Client(timeout=None) as c:
        with c.stream("GET", srv.url + "/api/events") as r:
            next(r.iter_lines())
            srv.wait_clients(1)
    srv.wait_clients(0)
    res = srv.manager.trigger()
    assert res.reason == "no_client"
    assert srv.capturer.calls == 0 and srv.analyzer.calls == []


def test_state_survives_missed_events(live_server):
    """A page that was closed during the job gets the result from /api/state when reopened."""
    srv = live_server()
    with httpx.Client(timeout=None) as c:
        with c.stream("GET", srv.url + "/api/events") as r:
            next(r.iter_lines())
            srv.wait_clients(1)
            srv.manager.analyzer.release.clear()
            job = srv.manager.trigger()
    # tab closed mid-analysis
    srv.manager.analyzer.release.set()
    srv.manager.wait_idle()
    state = httpx.get(srv.url + "/api/state").json()
    assert state["lastLesson"]["jobId"] == job.jobId


def test_refresh_mid_analysis_restores_state(live_server):
    srv = live_server(analyzer=FakeAnalyzer())
    with httpx.Client(timeout=None) as c:
        with c.stream("GET", srv.url + "/api/events") as r:
            next(r.iter_lines())
            srv.wait_clients(1)
            srv.manager.analyzer.release.clear()
            srv.manager.trigger()
            time.sleep(0.1)
            assert httpx.get(srv.url + "/api/state").json()["status"] == "analyzing"
            srv.manager.analyzer.release.set()
            srv.manager.wait_idle()
    assert httpx.get(srv.url + "/api/state").json()["status"] == "ready"


def test_multiple_tabs_all_notified(live_server):
    srv = live_server()
    qs, stop = [queue.Queue(), queue.Queue()], threading.Event()
    for q in qs:
        threading.Thread(target=listen, args=(srv.url, q, stop), daemon=True).start()
    srv.wait_clients(2)
    srv.manager.trigger()
    srv.manager.wait_idle()
    for q in qs:
        names = [e for e, _ in collect(q, 4)]
        assert names == ["hello", "status_changed", "status_changed", "lesson_ready"]
    stop.set()
