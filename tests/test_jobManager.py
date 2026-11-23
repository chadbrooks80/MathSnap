import threading

from app.claudeClient import ClaudeError
from app.jobManager import JobManager
from app.screenshots import CaptureCancelled, CaptureError
from tests.conftest import CountingCapturer, FakeAnalyzer, FakeBroker, lesson


def events(mgr):
    return [(e, d["status"]) for e, d in mgr.broker.published]


def test_no_connected_page_means_no_capture_and_no_claude(make_manager):
    notes = []
    analyzer, capturer = FakeAnalyzer(), CountingCapturer()
    mgr = make_manager(analyzer=analyzer, capturer=capturer, clients=0, notifier=lambda t, m: notes.append(t))
    res = mgr.trigger()
    assert not res.started and res.reason == "no_client"
    assert capturer.calls == 0 and analyzer.calls == []
    assert mgr.broker.published == []
    assert notes == ["Open MathSnap first"]
    assert mgr.state()["status"] == "ready"


def test_successful_job_transitions(make_manager):
    mgr = make_manager()
    res = mgr.trigger()
    assert res.started
    assert events(mgr) == [("status_changed", "capturing"), ("status_changed", "analyzing"),
                           ("lesson_ready", "completed")]
    st = mgr.state()
    assert st["status"] == "ready" and st["currentJob"] is None
    assert st["lastLesson"]["jobId"] == res.jobId
    assert st["lastLesson"]["lesson"]["finalAnswerLatex"] == "x=5"
    assert st["lastLesson"]["hasScreenshot"] is True


def test_busy_rejects_second_trigger_and_never_runs_two_claude_calls(make_manager):
    analyzer = FakeAnalyzer()
    analyzer.release.clear()  # block inside analyze
    mgr = make_manager(analyzer=analyzer, run_async=True)
    first = mgr.trigger()
    assert first.started
    results = [mgr.trigger() for _ in range(5)]
    assert all(r.reason == "busy" for r in results)
    assert mgr.state()["status"] in ("capturing", "analyzing")
    analyzer.release.set()
    mgr.wait_idle()
    assert len(analyzer.calls) == 1
    assert mgr.trigger().started  # ready again afterwards
    mgr.wait_idle()


def test_concurrent_triggers_start_only_one_job(make_manager):
    analyzer = FakeAnalyzer()
    analyzer.release.clear()
    mgr = make_manager(analyzer=analyzer, run_async=True)
    out = []
    threads = [threading.Thread(target=lambda: out.append(mgr.trigger())) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.started for r in out) == 1
    analyzer.release.set()
    mgr.wait_idle()
    assert len(analyzer.calls) == 1


def test_previous_lesson_kept_while_running_and_after_failure(make_manager):
    analyzer = FakeAnalyzer(lesson(), ClaudeError("cli_timeout", "Claude took too long."))
    mgr = make_manager(analyzer=analyzer)
    first = mgr.trigger()
    analyzer.release.clear()
    mgr.run_async = True
    second = mgr.trigger()
    st = mgr.state()
    assert st["status"] in ("capturing", "analyzing")
    assert st["lastLesson"]["jobId"] == first.jobId  # still visible while analyzing
    analyzer.release.set()
    mgr.wait_idle()
    st = mgr.state()
    assert st["lastLesson"]["jobId"] == first.jobId
    assert st["lastOutcome"]["jobId"] == second.jobId
    assert st["lastOutcome"]["status"] == "error" and st["lastOutcome"]["errorCode"] == "cli_timeout"
    assert st["lastOutcome"]["lesson"] is None  # no fake answer


def test_non_solved_outcome_is_notice_not_lesson(make_manager):
    analyzer = FakeAnalyzer(lesson(status="ambiguous", message="Two problems are visible."))
    mgr = make_manager(analyzer=analyzer)
    mgr.trigger()
    st = mgr.state()
    assert st["lastLesson"] is None
    out = st["lastOutcome"]
    assert out["status"] == "notice" and out["errorCode"] == "ambiguous"
    assert out["lesson"]["finalAnswerLatex"] == "" and out["lesson"]["steps"] == []
    assert events(mgr)[-1] == ("job_failed", "notice")


def test_capture_failure_skips_claude(make_manager):
    class Broken:
        def capture(self, dest):
            raise CaptureError("screen_permission", "Need permission")

    analyzer = FakeAnalyzer()
    mgr = make_manager(analyzer=analyzer, capturer=Broken())
    mgr.trigger()
    assert analyzer.calls == []
    out = mgr.state()["lastOutcome"]
    assert out["status"] == "error" and out["errorCode"] == "screen_permission"


def test_unexpected_exception_returns_to_ready(make_manager):
    analyzer = FakeAnalyzer(RuntimeError("kaboom"))
    mgr = make_manager(analyzer=analyzer)
    mgr.trigger()
    st = mgr.state()
    assert st["status"] == "ready" and st["lastOutcome"]["errorCode"] == "internal"
    assert "kaboom" not in str(st)  # no raw tracebacks to the page


def test_consecutive_lessons_replace_previous(make_manager):
    analyzer = FakeAnalyzer(lesson(), lesson(finalAnswerLatex="7/8", problemLatex="3/4+1/8"))
    mgr = make_manager(analyzer=analyzer)
    a = mgr.trigger()
    b = mgr.trigger()
    assert a.jobId != b.jobId
    assert mgr.state()["lastLesson"]["lesson"]["finalAnswerLatex"] == "7/8"


def test_last_lesson_persists_across_restart(make_manager, settings):
    mgr = make_manager()
    job = mgr.trigger()
    again = JobManager(broker=FakeBroker(), capturer=CountingCapturer(), analyzer=FakeAnalyzer(),
                       captures_dir=settings.capturesDir, snapshot_path=settings.dataDir / "last_lesson.json")
    assert again.state()["lastLesson"]["jobId"] == job.jobId


def test_screenshot_lookup_only_for_known_jobs(make_manager):
    mgr = make_manager()
    job = mgr.trigger()
    assert mgr.screenshot_for(job.jobId).exists()
    assert mgr.screenshot_for("20260101-000000-deadbeef") is None
    assert mgr.screenshot_for("../../etc/passwd") is None


def test_shutdown_blocks_new_jobs_and_cancels(make_manager):
    cancelled = []
    analyzer = FakeAnalyzer()
    analyzer.cancel = lambda: cancelled.append(True)
    mgr = make_manager(analyzer=analyzer)
    mgr.shutdown()
    assert cancelled and mgr.trigger().reason == "shutting_down"


def test_user_cancel_returns_quietly_to_ready(make_manager, settings):
    class Escaped:
        def capture(self, dest):
            raise CaptureCancelled()

    notes = []
    analyzer = FakeAnalyzer()
    mgr = make_manager(analyzer=analyzer, notifier=lambda t, m: notes.append(t))
    first = mgr.trigger()                        # a normal lesson first
    mgr.capturer = Escaped()
    res = mgr.trigger()
    assert res.started
    st = mgr.state()
    assert st["status"] == "ready" and st["currentJob"] is None
    assert len(analyzer.calls) == 1              # Claude not called for the cancelled job
    assert st["lastLesson"]["jobId"] == first.jobId
    assert st["lastOutcome"]["jobId"] == first.jobId  # no error/notice recorded
    assert notes == []
    assert events(mgr)[-2:] == [("status_changed", "capturing"), ("job_cancelled", "cancelled")]
    assert not any(p.name.startswith(res.jobId) for p in settings.capturesDir.iterdir())
    assert mgr.trigger().started                  # ready for the next press
