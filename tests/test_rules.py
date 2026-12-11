from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from rules.evaluator import evaluate_containers, evaluate_container_states, evaluate_pods


def test_cpu_breach():
    breaches = evaluate_containers([{"name": "app1", "cpu_percent": 95.0, "mem_percent": 0.0}])
    assert any(b["alert_type"] == "cpu_high" for b in breaches)


def test_no_breach():
    breaches = evaluate_containers([{"name": "app1", "cpu_percent": 10.0, "mem_percent": 10.0}])
    assert breaches == []


def test_pod_crashloop():
    pods = [{"name": "p1", "phase": "Running", "restarts": 0, "waiting_reason": "CrashLoopBackOff"}]
    breaches = evaluate_pods(pods)
    assert breaches[0]["alert_type"] == "pod_crashloop"


def test_any_non_running_container_is_a_breach():
    now = datetime.now(timezone.utc)
    state = SimpleNamespace(missing_since=now - timedelta(seconds=10))
    containers = [{"name": "app", "state": "exited", "status": "Exited (0)", "exit_code": 0}]

    breaches = evaluate_container_states(containers, {"app": state}, now, 5)

    assert breaches == [{
        "target": "app",
        "alert_type": "container_down",
        "value": "Exited (0)",
    }]


def test_removed_historical_container_is_not_reported_as_down():
    now = datetime.now(timezone.utc)
    state = SimpleNamespace(missing_since=now - timedelta(seconds=10))

    assert evaluate_container_states([], {"old-app": state}, now, 5) == []
