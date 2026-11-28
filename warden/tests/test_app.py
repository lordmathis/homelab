import time

import pytest

import app

SHA = "316341b7a9dc9994aea62b63b40c9ede1f897099"


@pytest.fixture
def cfg(tmp_path):
    config = {
        **app.DEFAULTS,
        "db_path": tmp_path / "warden.db",
        "repo": str(tmp_path),
        "branch": "main",
        "action_timeout": 1,
        "services": [{"name": "glances", "start": "true", "stop": "true", "restart": "true"}],
        "tasks": [],
    }
    app.init_db(config)
    app.app.config["WARDEN"] = config
    app.running_actions.clear()
    app.consec_fails.clear()
    return config


def test_post_answers_409_while_an_action_for_the_name_is_running(cfg):
    app.running_actions["glances"] = {"service": "glances", "command": "true", "since": time.time()}

    response = app.app.test_client().post("/api/services/glances/stop", json={})

    assert response.status_code == 409


def test_stop_that_succeeds_marks_the_service_stopped(cfg):
    app.consec_fails["glances"] = 3

    app.manual_action(cfg, "glances", "true", "stop")

    assert list(app.stopped_since(cfg)) == ["glances"]
    assert app.consec_fails["glances"] == 0


@pytest.mark.parametrize("cmd", ["false", "sleep 5"])
def test_stop_that_fails_or_times_out_leaves_the_flag_alone(cfg, cmd):
    app.manual_action(cfg, "glances", cmd, "stop")

    assert app.stopped_since(cfg) == {}


def test_start_that_succeeds_clears_the_stopped_flag(cfg):
    app.db_exec(cfg, "INSERT INTO stopped (service, ts) VALUES ('glances', 1.0)")

    app.manual_action(cfg, "glances", "true", "start")

    assert app.stopped_since(cfg) == {}


def test_deploy_skips_stopped_services(cfg, monkeypatch, capsys):
    def service(name):
        return {"name": name, "paths": [f"{name}/**"],
                "start": "true", "stop": "true", "restart": "true"}

    def fake_git(repo, *args):
        return {
            "fetch": "",
            "rev-parse": "1" * 40 if args[1] == "HEAD" else "2" * 40,
            "status": "",
            "diff": "glances/justfile\naudio/justfile",
            "merge": "",
        }[args[0]]

    cfg["services"] = [service("glances"), service("audio")]
    app.db_exec(cfg, "INSERT INTO stopped (service, ts) VALUES ('glances', 1.0)")
    monkeypatch.setattr(app, "git", fake_git)

    app.cycle(cfg)

    ran = [r["service"] for r in app.db_query(cfg, "SELECT service FROM deploys")]
    assert ran == ["audio"]
    assert "[glances] stopped, skipping deploy" in capsys.readouterr().out


@pytest.mark.parametrize(("run", "expected"), [
    ({"exit_code": 0, "commit_sha": "manual", "duration_s": 3.2, "command": "just dmarc-watch stop"},
     "ok · 3.2s · manual · just dmarc-watch stop"),
    ({"exit_code": 1, "commit_sha": SHA, "duration_s": 0.4, "command": "just mikoshi restart"},
     "exit 1 · 0.4s · deploy 316341b7 · just mikoshi restart"),
    ({"exit_code": None, "commit_sha": "watchdog", "duration_s": 60.04, "command": None},
     "timed out · 60.0s · watchdog"),
])
def test_action_header(run, expected):
    row = {"started_at": 1795823343.0, **run}
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["started_at"]))

    assert app.action_header(row) == f"── {when} · {expected}"
