"""Fachbetreuer only see the workbooks they are responsible for."""

from __future__ import annotations

import shutil

from app.auth import UserDirectory
from tests.conftest import (
    ORIGIN,
    ROOT,
    add_user,
    csrf_from,
    make_config,
    open_client,
    second_client,
)

WID = "linux-basics"
PAGES = (
    f"/workbooks/{WID}",
    f"/workbooks/{WID}/users/azubi",
    f"/workbooks/{WID}/users/other",
    f"/workbooks/{WID}/export?user=azubi",
    f"/workbooks/{WID}/theme.css",
    f"/admin/overview.csv?workbook={WID}",
    f"/admin/editor/{WID}",
)


def _setup(tmp_path):
    config = make_config(tmp_path)
    shutil.copy(ROOT / "workbooks" / f"{WID}.yaml", config.paths.workbooks)
    add_user(config, "koord", "coordinator")
    add_user(config, "fach", "trainer")
    add_user(config, "fremd", "trainer")
    add_user(config, "azubi", workbooks=[WID])
    add_user(config, "other", workbooks=[WID])
    users = UserDirectory(config.paths.users)
    users.load()
    users.update_apprentice(
        "azubi",
        name="Azubi",
        workbooks=[WID],
        supervisors={WID: ("fach", {})},
        managed=[WID],
    )
    return config


def test_supervising_one_apprentice_shows_only_that_one(tmp_path):
    with open_client(_setup(tmp_path), "fach") as client:
        for url in PAGES:
            expected = 404 if url.endswith("/users/other") else 200
            assert client.get(url).status_code == expected, url
        for url in ("/admin/overview", "/admin/overview.csv", "/my-tasks?scope=all"):
            text = client.get(url).text
            assert "azubi" in text.lower() and "/users/other" not in text, url
            assert "Other" not in text, url
        response = client.patch(
            f"/api/progress/{WID}/users/other/signoff",
            json={"signed": True},
            headers={**ORIGIN, "X-Workbook": "1"},
        )
        assert response.status_code == 404


def test_assigned_trainer_sees_all_apprentices_of_the_workbook(tmp_path):
    config = _setup(tmp_path)
    users = UserDirectory(config.paths.users)
    users.load()
    users.set_manages("fremd", [WID])
    with open_client(config, "fremd") as client:
        for url in PAGES:
            assert client.get(url).status_code == 200, url


def test_other_trainer_sees_nothing_of_it(tmp_path):
    with open_client(_setup(tmp_path), "fremd") as client:
        for url in PAGES:
            assert client.get(url).status_code == 404, url
        lists = (
            "/",
            "/admin/overview",
            "/admin/overview.csv",
            "/admin/editor",
            "/admin/catalogs",
            "/my-tasks?scope=all",
            "/my-tasks.csv?scope=all",
        )
        for url in lists:
            response = client.get(url)
            assert response.status_code == 200, url
            assert WID not in response.text, url
        response = client.patch(
            f"/api/progress/{WID}/users/azubi/signoff",
            json={"signed": True},
            headers={**ORIGIN, "X-Workbook": "1"},
        )
        assert response.status_code == 404


def test_coordinator_sees_everything(tmp_path):
    with open_client(_setup(tmp_path), "koord") as client:
        for url in PAGES:
            assert client.get(url).status_code == 200, url


def test_coordinator_assigns_a_workbook_without_apprentices(tmp_path):
    config = _setup(tmp_path)
    shutil.copy(ROOT / "workbooks" / "_template.yaml", config.paths.workbooks / "empty.yaml")
    text = (config.paths.workbooks / "empty.yaml").read_text(encoding="utf-8")
    text = text.replace("id: example-workbook", "id: empty")
    (config.paths.workbooks / "empty.yaml").write_text(text, encoding="utf-8")
    with open_client(config, "koord") as koord:
        assert koord.get("/workbooks/empty").status_code == 200
        fremd = second_client(koord, "fremd")
        assert fremd.get("/admin/editor/empty").status_code == 404

        page = koord.get("/admin/users/fremd/workbooks")
        response = koord.post(
            "/admin/users/fremd/workbooks",
            data={"csrf_token": csrf_from(page.text), "workbooks": ["empty"]},
            headers=ORIGIN,
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert fremd.get("/admin/editor/empty").status_code == 200
        assert fremd.get("/workbooks/empty").status_code == 200
        assert fremd.get(f"/workbooks/{WID}").status_code == 404
        assert fremd.get("/admin/users/fremd/workbooks").status_code == 403
