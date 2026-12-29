"""Nacharbeiten: the tick goes, and a reworked task is listed for a new check."""

from app.models.progress import TaskProgress
from app.progress import task_state
from tests.conftest import open_client, second_client
from tests.test_review import API, REVIEW, config, patch, stored  # noqa: F401  (fixture)


def state(cfg) -> str:
    return task_state(TaskProgress.model_validate(stored(cfg)["tasks"]["t1"]))


def test_redo_removes_the_tick_and_rework_asks_for_a_new_check(config):  # noqa: F811
    with open_client(config, "boss") as trainer:
        anna = second_client(trainer, "anna")
        patch(anna, f"{API}/tasks/t1", {"answers": {"a1": "erste"}, "done": True})
        patch(trainer, REVIEW, {"status": "redo", "comment": ""})
        assert stored(config)["tasks"]["t1"]["done"] is False
        assert state(config) == "redo"

        patch(anna, f"{API}/tasks/t1", {"answers": {"a1": "zweite"}, "done": True})
        assert state(config) == "recheck"
        assert "Nachgearbeitet – erneut prüfen" in trainer.get("/workbooks/demo/users/anna").text
        assert "port port-link is-lit" in trainer.get("/admin/overview").text

        # Still not good enough: saving "redo" again hands the task back.
        patch(trainer, REVIEW, {"status": "redo", "comment": "noch nicht"})
        assert stored(config)["tasks"]["t1"]["done"] is False
        assert state(config) == "redo"

        patch(anna, f"{API}/tasks/t1", {"done": True})
        patch(trainer, REVIEW, {"status": "ok", "comment": ""})
        assert stored(config)["tasks"]["t1"]["done"] is True
        assert state(config) == "ok"
