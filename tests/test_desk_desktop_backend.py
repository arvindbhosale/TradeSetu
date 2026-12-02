"""The desktop app's backend: it keeps the page token it is given and leaves a trace of why it stopped."""

import logging
import threading

import pytest

from desk import app as desk_app


class _State:
    def __getattr__(self, name):
        return self

    def __call__(self, *args, **kwargs):
        return None


class _App:
    state = _State()


class _Server:
    def __init__(self, config):
        self.should_exit = False

    def run(self):
        return None


@pytest.fixture
def started(monkeypatch):
    made = {}

    def create_app(**kwargs):
        made.update(kwargs)
        return _App()

    monkeypatch.setattr(desk_app, "create_app", create_app)
    monkeypatch.setattr(desk_app, "_resume_kite", lambda *a: False)
    monkeypatch.setattr(desk_app, "_start_indices", lambda app: None)
    monkeypatch.setattr(desk_app, "_quit_when_stdin_closes", lambda server: None)
    monkeypatch.setattr(desk_app, "_desktop_diagnostics", lambda: None)
    monkeypatch.setattr(desk_app.uvicorn, "Server", _Server)
    return made


def test_a_restarted_backend_keeps_the_page_token_the_app_gave_it(started, monkeypatch):
    monkeypatch.setenv("DESK_PAGE_TOKEN", "same-token-every-start")
    desk_app.main(["--desktop", "--port", "47999"])
    assert started == {"token": "same-token-every-start"}


def test_without_a_token_from_the_app_the_backend_makes_its_own(started, monkeypatch):
    monkeypatch.delenv("DESK_PAGE_TOKEN", raising=False)
    desk_app.main(["--desktop", "--port", "47999"])
    assert started == {"token": None}            # create_app then makes a random one


def test_only_the_desktop_backend_takes_the_token(started, monkeypatch):
    monkeypatch.setenv("DESK_PAGE_TOKEN", "x")
    desk_app.main(["--no-window", "--port", "47999"])
    assert started == {}


def test_a_failing_background_task_is_written_to_the_log(monkeypatch, caplog):
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)       # restored after the test
    monkeypatch.setattr("faulthandler.enable", lambda **kwargs: None)
    with caplog.at_level(logging.INFO, logger="desk.desktop"):
        desk_app._desktop_diagnostics()

        def boom():
            raise RuntimeError("price feed broke")

        worker = threading.Thread(target=boom, name="price-feed")
        worker.start()
        worker.join()
    text = caplog.text
    assert "Backend started" in text
    assert "Background task price-feed failed" in text and "price feed broke" in text


def test_the_backend_says_why_it_stopped_when_its_input_closes(monkeypatch, caplog):
    import io

    class _Stdin:
        buffer = io.BytesIO(b"")

    server = _Server(None)
    monkeypatch.setattr("sys.stdin", _Stdin())
    with caplog.at_level(logging.WARNING):
        desk_app._quit_when_stdin_closes(server)
        for thread in threading.enumerate():
            if thread.name == "desk-parent-watch":
                thread.join(timeout=5)
    assert server.should_exit and "Stopping: the desktop app closed." in caplog.text
