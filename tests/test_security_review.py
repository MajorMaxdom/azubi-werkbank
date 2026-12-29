"""Regressions for the findings of the security review (2.5.2)."""

from __future__ import annotations

import logging
import threading
import time

from app import auth
from app.limits import MAX_BODY_BYTES, PUBLIC_FORM_BYTES
from app.logfilter import MaskInviteTokens
from tests.conftest import BASE_URL, add_user, csrf_from, make_config, open_client


def test_password_hashing_is_bounded(monkeypatch):
    running, peak, lock = 0, 0, threading.Lock()

    class Slow:
        def hash(self, password):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.02)
            with lock:
                running -= 1
            return "x"

    monkeypatch.setattr(auth, "_hasher", Slow())
    threads = [threading.Thread(target=auth.hash_password, args=("p",)) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert 1 < peak <= auth.MAX_PARALLEL_HASHES


def test_large_bodies_are_refused(tmp_path):
    with open_client(make_config(tmp_path)) as client:
        headers = {"Origin": BASE_URL, "Content-Type": "application/x-www-form-urlencoded"}
        big = b"a=" + b"0" * PUBLIC_FORM_BYTES
        assert client.post("/login", content=big, headers=headers).status_code == 413
        assert client.post("/invite/abc", content=big, headers=headers).status_code == 413
        chunks = iter([b"a=", b"0" * PUBLIC_FORM_BYTES])  # no Content-Length
        assert client.post("/login", content=chunks, headers=headers).status_code == 413
        huge = b"0" * (MAX_BODY_BYTES + 1)
        assert client.post("/logout", content=huge, headers=headers).status_code == 413


def test_invite_token_is_masked_in_the_access_log():
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/invite/SECRET-token_1?x=1", "1.1", 200), None,
    )  # fmt: skip
    assert MaskInviteTokens().filter(record)
    assert "SECRET" not in record.getMessage()
    assert "/invite/***?x=1" in record.getMessage()


def test_failed_email_login_does_not_show_the_username(tmp_path):
    config = make_config(tmp_path)
    add_user(config, "anna", "apprentice")
    with open_client(config) as client:
        client.app.state.users.set_email("anna", "a@example.org")
        token = csrf_from(client.get("/login").text)
        page = client.post(
            "/login",
            data={
                "csrf_token": token,
                "username": "a@example.org",
                "password": "wrong-wrong-wrong",
            },
            headers={"Origin": BASE_URL},
        )
        assert page.status_code == 401
        assert 'value="a@example.org"' in page.text
        assert 'value="anna"' not in page.text
