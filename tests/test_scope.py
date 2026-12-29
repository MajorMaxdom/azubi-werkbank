"""Fachbetreuer only see the workbooks they are responsible for."""

from __future__ import annotations

import shutil

from app.auth import UserDirectory
from tests.conftest import ORIGIN, ROOT, add_user, make_config, open_client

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


def test_assigned_trainer_sees_all_apprentices_of_the_workbook(tmp_path):
    # "other" has the workbook but no Fachbetreuer: still visible to "fach".
    with open_client(_setup(tmp_path), "fach") as client:
        for url in PAGES:
            assert client.get(url).status_code == 200, url
        assert f"/workbooks/{WID}/users/other" in client.get("/admin/overview").text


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
