"""E-mail, handing in, e-mail login and workbook ownership."""

from __future__ import annotations

import copy
import json

import pytest

from tests.conftest import (
    BASE_URL,
    MINIMAL,
    ORIGIN,
    PASSWORD,
    add_user,
    csrf_from,
    login,
    make_config,
    open_client,
    second_client,
)

HEADERS = {"Origin": BASE_URL, "X-Workbook": "1"}
TASK = "/api/progress/demo/tasks/t1"


@pytest.fixture
def config(tmp_path):
    from app.auth import UserDirectory

    config = make_config(tmp_path, smtp_host="mail.example", mail_from="werkbank@example.de")
    data = copy.deepcopy(MINIMAL)
    data["workbook"]["owner"] = "fach"
    (config.paths.workbooks / "demo.json").write_text(json.dumps(data), encoding="utf-8")
    add_user(config, "koord", "coordinator")
    add_user(config, "fach", "trainer")
    add_user(config, "other", "trainer")
    add_user(config, "anna")
    directory = UserDirectory(config.paths.users)
    directory.load()
    for name in ("koord", "fach", "anna"):
        directory.set_email(name, f"{name}@example.de")
    directory.load()
    directory.assign_supervisors("demo", ["anna"], default="fach")
    return config


def outbox(client) -> list:
    sent: list = []
    client.app.state.mailer.deliver = sent.append
    return sent


def test_handing_in_mails_the_fachbetreuer_once(config):
    with open_client(config, "anna") as anna:
        sent = outbox(anna)
        anna.patch(TASK, json={"answers": {"a1": "GEHEIME-ANTWORT"}, "done": True}, headers=HEADERS)
        assert sent == []
        assert anna.post("/api/progress/demo/submit", headers=HEADERS).json() == {"submitted": 1}
        assert anna.post("/api/progress/demo/submit", headers=HEADERS).json() == {"submitted": 0}
        assert [m["To"] for m in sent] == ["fach@example.de"]
        body = sent[0].get_content()
        assert f"{BASE_URL}/workbooks/demo/users/anna" in body and "GEHEIME-ANTWORT" not in body


def test_question_and_answer_notify_the_other_side(config):
    with open_client(config, "anna") as anna:
        sent = outbox(anna)
        anna.post(f"{TASK}/comments", json={"text": "Wie?"}, headers=HEADERS)
        fach = second_client(anna, "fach")
        fach.post(
            "/api/progress/demo/users/anna/tasks/t1/comments",
            json={"text": "So."},
            headers=HEADERS,
        )
        assert [m["To"] for m in sent] == ["fach@example.de", "anna@example.de"]


def test_login_with_email(config):
    with open_client(config) as client:
        assert login(client, "Anna@example.de", PASSWORD).status_code == 303
        assert client.get("/workbooks/demo").status_code == 200


def test_only_owner_or_coordinator_edits(config):
    from app.auth import UserDirectory

    with open_client(config, "fach") as fach:
        # Not involved yet: the workbook does not exist for "other".
        assert second_client(fach, "other").get("/admin/editor/demo").status_code == 404
    directory = UserDirectory(config.paths.users)
    directory.load()
    directory.assign_supervisors("demo", ["anna"], default="other")
    with open_client(config, "fach") as fach:
        assert fach.get("/admin/editor/demo").status_code == 200
        assert second_client(fach, "koord").get("/admin/editor/demo").status_code == 200
        other = second_client(fach, "other")
        assert other.get("/admin/editor/demo").status_code == 403
        assert other.get("/api/editor/demo", headers=HEADERS).status_code == 403
        assert other.get("/admin/editor/demo/delete").status_code == 403


def test_coordinator_reminds_the_owner(config):
    with open_client(config, "koord") as koord:
        sent = outbox(koord)
        page = koord.get("/admin/catalogs").text
        response = koord.post(
            "/admin/catalogs/demo/remind",
            data={"csrf_token": csrf_from(page)},
            headers=ORIGIN,
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert [m["To"] for m in sent] == ["fach@example.de"]


def test_email_must_be_unique(config):
    with open_client(config, "koord") as koord:
        token = csrf_from(koord.get("/admin/users").text)
        response = koord.post(
            "/admin/users/other/email",
            data={"csrf_token": token, "email": "fach@example.de"},
            headers=ORIGIN,
        )
        assert response.status_code == 400
