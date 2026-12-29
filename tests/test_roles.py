"""Ausbildungskoordinatoren: the admin role above Fachbetreuer and apprentices."""

from __future__ import annotations

from tests.conftest import ORIGIN, add_user, csrf_from, make_config, open_client


def _setup(tmp_path, *, coordinator: bool = True):
    config = make_config(tmp_path)
    if coordinator:
        add_user(config, "koord", "coordinator")
    add_user(config, "fach", "trainer")
    add_user(config, "azubi")
    return config


def test_coordinator_administers_and_reviews(tmp_path):
    with open_client(_setup(tmp_path), "koord") as client:
        for url in ("/admin/users", "/admin/assign", "/admin/overview", "/my-tasks", "/"):
            assert client.get(url).status_code == 200, url


def test_trainer_has_no_user_administration(tmp_path):
    with open_client(_setup(tmp_path), "fach") as client:
        assert client.get("/admin/users").status_code == 403
        assert client.get("/admin/assign").status_code == 403
        assert client.get("/admin/users/azubi/data").status_code == 403
        assert client.get("/admin/overview").status_code == 200
        assert 'href="/admin/users"' not in client.get("/").text


def test_trainer_administers_while_no_coordinator_exists(tmp_path):
    with open_client(_setup(tmp_path, coordinator=False), "fach") as client:
        assert client.get("/admin/users").status_code == 200


def test_apprentice_stays_out(tmp_path):
    with open_client(_setup(tmp_path), "azubi") as client:
        assert client.get("/admin/users").status_code == 403


def test_change_role(tmp_path):
    with open_client(_setup(tmp_path), "koord") as client:
        token = csrf_from(client.get("/admin/users").text)

        def post(user, role):
            return client.post(
                f"/admin/users/{user}/role",
                data={"csrf_token": token, "role": role},
                headers=ORIGIN,
                follow_redirects=False,
            )

        assert post("koord", "trainer").status_code == 400  # never yourself
        assert post("azubi", "coordinator").status_code == 400  # staff only
        assert post("fach", "coordinator").status_code == 303
        assert client.app.state.users.get("fach").role == "coordinator"


def test_reload_after_creating_a_user_does_not_repeat_it(tmp_path):
    with open_client(_setup(tmp_path), "koord") as app_client:
        token = csrf_from(app_client.get("/admin/users").text)
        response = app_client.post(
            "/admin/users",
            data={"name": "Neu", "role": "trainer", "csrf_token": token},
            headers=ORIGIN,
            follow_redirects=False,
        )
        # A redirect, so a reload is a harmless GET; the link is shown exactly once.
        assert response.status_code == 303
        assert "/invite/" in app_client.get("/admin/users").text
        assert "/invite/" not in app_client.get("/admin/users").text
        assert app_client.get("/static/css/app.css").headers["cache-control"] == "no-cache"
