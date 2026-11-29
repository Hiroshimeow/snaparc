import threading

from src.gui.notes_ui_dispatcher import NotesUiDispatcher


class FakeRoot:
    def __init__(self):
        self.owner = threading.get_ident()
        self.jobs = {}
        self.calls = []
        self.seq = 0

    def after(self, ms, callback):
        assert threading.get_ident() == self.owner, "Tk after called off owner thread"
        self.seq += 1
        self.jobs[self.seq] = callback
        self.calls.append(("after", self.seq, ms))
        return self.seq

    def after_cancel(self, job):
        assert threading.get_ident() == self.owner, "Tk after_cancel called off owner thread"
        self.jobs.pop(job, None)
        self.calls.append(("cancel", job))

    def run_one(self):
        job, callback = next(iter(self.jobs.items()))
        self.jobs.pop(job)
        callback()


def test_worker_submit_never_calls_tk_and_owner_drain_delivers_once():
    root = FakeRoot()
    dispatcher = NotesUiDispatcher(root, interval_ms=10)
    delivered = []
    result = []

    worker = threading.Thread(
        target=lambda: result.append(dispatcher.submit(lambda: delivered.append("ok")))
    )
    before = list(root.calls)
    worker.start()
    worker.join(1)

    assert not worker.is_alive()
    assert result == [True]
    assert root.calls == before
    assert delivered == []

    root.run_one()

    assert delivered == ["ok"]
    assert len([call for call in root.calls if call[0] == "after"]) == 2
    dispatcher.close()


def test_close_cancels_owner_pump_clears_queue_and_rejects_late_submit():
    root = FakeRoot()
    dispatcher = NotesUiDispatcher(root, interval_ms=10)
    delivered = []
    assert dispatcher.submit(lambda: delivered.append("late")) is True

    dispatcher.close()

    assert root.jobs == {}
    assert delivered == []
    assert dispatcher.submit(lambda: delivered.append("never")) is False
    assert delivered == []


def test_dispatcher_close_requires_owner_thread():
    root = FakeRoot()
    dispatcher = NotesUiDispatcher(root)
    errors = []

    worker = threading.Thread(target=lambda: _capture(dispatcher.close, errors))
    worker.start()
    worker.join(1)

    assert len(errors) == 1
    assert "owner thread" in str(errors[0]).lower()
    dispatcher.close()


def _capture(callback, errors):
    try:
        callback()
    except BaseException as exc:
        errors.append(exc)
