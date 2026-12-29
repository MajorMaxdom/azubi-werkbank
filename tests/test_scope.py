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
    users.set_manages("fach", [WID])
    return config


def test_entered_trainer_sees_all_apprentices_of_the_workbook(tmp_path):
    with open_client(_setup(tmp_path), "fach") as client:
        for url in PAGES:
            assert client.get(url).status_code == 200, url
        assert f"/workbooks/{WID}/users/other" in client.get("/admin/overview").text
        assert client.get(f"/admin/editor/{WID}/delete").status_code == 403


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


def test_coordinator_enters_a_trainer_for_a_workbook_without_apprentices(tmp_path):
    config = _setup(tmp_path)
    text = (ROOT / "workbooks" / "_template.yaml").read_text(encoding="utf-8")
    text = text.replace("id: example-workbook", "id: empty")
    (config.paths.workbooks / "empty.yaml").write_text(text, encoding="utf-8")
    with open_client(config, "koord") as koord:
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
        assert fremd.get(f"/workbooks/{WID}").status_code == 404
        assert fremd.get("/admin/users/fremd/workbooks").status_code == 403


def test_version_1_users_file_is_converted(tmp_path):
    config = make_config(tmp_path)
    shutil.copy(ROOT / "workbooks" / f"{WID}.yaml", config.paths.workbooks)
    old = (
        "# Kommentar\n"
        "users:\n"
        "  chef:\n    name: Chef\n    role: coordinator\n"
        "  fach:\n    name: Fach\n    role: trainer\n"
        "  zwei:\n    name: Zwei\n    role: trainer\n"
        "  azubi:\n    name: Azubi\n    role: apprentice\n"
        "    supervisors:\n      linux-basics:\n        default: fach\n"
        "        tasks:\n          lnx-rights: zwei\n"
    )
    config.paths.users.write_text(old, encoding="utf-8")
    with open_client(config) as client:
        users = client.app.state.users
        assert users.version() == 2
        assert users.get("fach").manages == [WID] and users.get("zwei").manages == [WID]
        assert users.get("azubi").workbooks == [WID]
        assert users.get("azubi").supervisors == {}
        assert users.task_supervisor(WID, "lnx-rights") == "zwei"
    text = config.paths.users.read_text(encoding="utf-8")
    assert "# Kommentar" in text and "supervisors:\n      linux" not in text
    assert config.paths.users.with_name("users.yaml.v1.bak").read_text(encoding="utf-8") == old
    with open_client(config) as client:  # a second start changes nothing
        assert client.app.state.users.version() == 2
    assert config.paths.users.read_text(encoding="utf-8") == text
