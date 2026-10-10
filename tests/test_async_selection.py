"""Delayed clipboard rendering must not block the Tk event loop."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from mora.ui.control_center import ControlCenter
from mora.win.tool_bridge import CapturedTarget


def test_delayed_selection_returns_immediately_and_resumes_on_ui_thread():
    ui = ControlCenter.__new__(ControlCenter)
    target = CapturedTarget(101, 102, '', fetch_later=True)
    ui._target = target
    callbacks = []
    ui.root = SimpleNamespace(after=lambda delay, callback: callbacks.append(callback))
    entered, release = threading.Event(), threading.Event()
    worker_ids = []
    def read(captured):
        worker_ids.append(threading.get_ident())
        entered.set()
        assert release.wait(2)
        object.__setattr__(captured, 'selection', 'some text')
        object.__setattr__(captured, 'fetch_later', False)
        return 'some text'
    ui.selection_text = read
    resume = Mock()
    try:
        assert ui._defer_selection(resume)
        assert entered.wait(1)
        resume.assert_not_called()
        callbacks.pop(0)()  # UI still processes a frame while the read is pending.
        assert callbacks
    finally:
        release.set()
    assert ui._selection_job.result(timeout=2) == 'some text'
    callbacks.pop(0)()
    resume.assert_called_once_with()
    assert worker_ids[0] != threading.get_ident()


def test_late_selection_never_reopens_a_different_target():
    ui = ControlCenter.__new__(ControlCenter)
    ui._target = CapturedTarget(101, 102, '', fetch_later=True)
    callbacks = []
    ui.root = SimpleNamespace(after=lambda delay, callback: callbacks.append(callback))
    ui.selection_text = lambda _: 'some text'
    resume = Mock()
    ui._defer_selection(resume)
    ui._selection_job.result(timeout=2)
    ui._target = CapturedTarget(201, 202, '')
    callbacks.pop(0)()
    resume.assert_not_called()


def test_new_target_waits_for_previous_clipboard_transaction_then_retries():
    from concurrent.futures import Future
    ui = ControlCenter.__new__(ControlCenter)
    ui._target = CapturedTarget(201, 202, '', fetch_later=True)
    ui._selection_job = Future()
    callbacks = []
    ui.root = SimpleNamespace(after=lambda delay, callback: callbacks.append(callback))
    ui.selection_text = Mock()
    resume = Mock()
    assert ui._defer_selection(resume)
    ui.selection_text.assert_not_called()
    assert len(callbacks) == 1
    ui._selection_job.set_result('old selection')
    callbacks.pop(0)()
    resume.assert_called_once_with()
