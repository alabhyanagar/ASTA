from pathlib import Path

from asta.state_machine import (
    AttemptState,
    CheckState,
    RunState,
    RunStateMachine,
    StateMachineEngine,
)


def sample_checks():
    return [{"check_id": "check-1", "check_key": "pytest-unit", "capability_id": "pytest"}]


def test_run_state_persists_and_completes_after_checks(tmp_path: Path):
    db_path = tmp_path / "asta.db"
    machine = RunStateMachine(db_path)
    assert machine.start_run("run-1", "project-1", 1, "plan-hash", ["unit"], "high", sample_checks())
    assert machine.start_worker("run-1", "worker-1")[0]
    assert machine.start_checks("run-1", "worker-1")

    engine = machine.engine
    assert engine.get_run_state("run-1")["state"] == RunState.RUNNING.value
    assert engine.transition_check("check-1", CheckState.RUNNING, actor="worker-1")[0]
    assert engine.transition_check("check-1", CheckState.COMPLETED, actor="worker-1")[0]
    assert machine.complete_run("run-1", "worker-1", True)[0]

    reloaded = RunStateMachine(db_path)
    assert reloaded.get_run_status("run-1")["state"] == RunState.COMPLETED.value


def test_only_one_worker_can_own_a_run_at_a_time(tmp_path: Path):
    db_path = tmp_path / "asta.db"
    first = RunStateMachine(db_path)
    assert first.start_run("run-1", "project-1", 1, "hash-1", ["unit"], "high", sample_checks())
    assert first.start_run("run-2", "project-1", 1, "hash-2", ["unit"], "high", [
        {"check_id": "check-2", "check_key": "pytest-unit", "capability_id": "pytest"}
    ])
    assert first.start_worker("run-1", "worker-1")[0]

    second = RunStateMachine(db_path)
    ok, message = second.start_worker("run-2", "worker-2")
    assert not ok
    assert "occupied" in message.lower()
    assert first.get_run_status("run-1")["worker_id"] == "worker-1"
    assert first.get_run_status("run-2")["state"] == RunState.PENDING.value


def test_cancel_is_idempotent_and_audited(tmp_path: Path):
    db_path = tmp_path / "asta.db"
    machine = RunStateMachine(db_path)
    assert machine.start_run("run-1", "project-1", 1, "hash", ["unit"], "high", sample_checks())

    assert machine.cancel_run("run-1", "requested by user")[0]
    assert machine.cancel_run("run-1", "requested again")[0]
    assert machine.get_run_status("run-1")["state"] == RunState.CANCELLED.value
    assert machine.engine.get_audit_events("run", "run-1")



def test_cancel_prevents_late_worker_result_from_overwriting_skipped_attempt(tmp_path: Path):
    machine = RunStateMachine(tmp_path / "asta.db")
    assert machine.start_run("run-cancel-race", "project-1", 1, "hash", ["unit"], "high", sample_checks())
    assert machine.start_worker("run-cancel-race", "worker-1")[0]
    assert machine.start_checks("run-cancel-race", "worker-1")
    engine = machine.engine
    assert engine.transition_check("check-1", CheckState.RUNNING, actor="worker-1")[0]
    assert engine.create_attempt("attempt-cancel-race", "check-1", 1, "worker-1")

    assert machine.cancel_run("run-cancel-race", "cancel during execution")[0]
    assert engine.get_attempt_state("attempt-cancel-race")["state"] == AttemptState.SKIPPED.value

    saved = engine.complete_attempt(
        attempt_id="attempt-cancel-race",
        state=AttemptState.PASSED.value,
        exit_code=0,
        stdout="late worker output",
        stderr="",
        duration_seconds=1,
        evidence_hash="evidence-hash",
    )
    assert saved is False
    assert engine.get_attempt_state("attempt-cancel-race")["state"] == AttemptState.SKIPPED.value
    assert engine.get_check_state("check-1")["state"] == CheckState.CANCELLED.value


def test_cancel_preserves_attempt_that_completed_before_cancel(tmp_path: Path):
    machine = RunStateMachine(tmp_path / "asta.db")
    assert machine.start_run("run-cancel-complete", "project-1", 1, "hash", ["unit"], "high", sample_checks())
    assert machine.start_worker("run-cancel-complete", "worker-1")[0]
    assert machine.start_checks("run-cancel-complete", "worker-1")
    engine = machine.engine
    assert engine.transition_check("check-1", CheckState.RUNNING, actor="worker-1")[0]
    assert engine.create_attempt("attempt-complete-before-cancel", "check-1", 1, "worker-1")
    assert engine.complete_attempt(
        attempt_id="attempt-complete-before-cancel",
        state=AttemptState.PASSED.value,
        exit_code=0,
        stdout="passed",
        stderr="",
        duration_seconds=1,
        evidence_hash="evidence-hash",
    )

    assert machine.cancel_run("run-cancel-complete", "cancel after attempt completed")[0]
    assert engine.get_attempt_state("attempt-complete-before-cancel")["state"] == AttemptState.PASSED.value
    assert engine.get_check_state("check-1")["state"] == CheckState.COMPLETED.value
    assert machine.get_run_status("run-cancel-complete")["state"] == RunState.CANCELLED.value

def test_rerun_request_is_idempotent(tmp_path: Path):
    machine = RunStateMachine(tmp_path / "asta.db")
    assert machine.start_run("run-1", "project-1", 1, "hash", ["unit"], "high", sample_checks())
    engine = machine.engine
    assert engine.transition_check("check-1", CheckState.QUEUED)[0]
    assert engine.transition_check("check-1", CheckState.RUNNING)[0]
    assert engine.transition_check("check-1", CheckState.FAILED)[0]

    first = machine.rerun_check("check-1")
    second = machine.rerun_check("check-1")
    assert first[0] and second[0]
    assert first[2] == second[2]
    assert engine.get_run_state("run-1")["state"] == RunState.PENDING.value


def test_interrupted_worker_recovers_to_paused_checkpoint(tmp_path: Path):
    db_path = tmp_path / "asta.db"
    machine = RunStateMachine(db_path)
    assert machine.start_run("run-1", "project-1", 1, "hash", ["unit"], "high", sample_checks())
    assert machine.start_worker("run-1", "worker-1")[0]
    assert machine.start_checks("run-1", "worker-1")
    engine = machine.engine
    assert engine.transition_check("check-1", CheckState.RUNNING, actor="worker-1")[0]
    assert engine.create_attempt("attempt-1", "check-1", 1, "worker-1")

    with engine._db_transaction() as conn:
        conn.execute("UPDATE active_worker SET pid = -999999 WHERE worker_id = 'worker-1'")

    recovered = StateMachineEngine(db_path)
    assert recovered.get_run_state("run-1")["state"] == RunState.PAUSED.value
    check = recovered.get_check_state("check-1")
    assert check["state"] == CheckState.QUEUED.value
    attempt = recovered.get_attempt_state("attempt-1")
    assert attempt["state"] == AttemptState.ERROR.value
    assert recovered.resume_run("run-1", "worker-2")[0]

def test_run_cannot_complete_while_checks_are_unfinished(tmp_path: Path):
    machine = RunStateMachine(tmp_path / "asta.db")
    assert machine.start_run("run-1", "project-1", 1, "hash", ["unit"], "high", sample_checks())
    assert machine.start_worker("run-1", "worker-1")[0]
    assert machine.start_checks("run-1", "worker-1")
    success, message = machine.complete_run("run-1", "worker-1", True)
    assert not success
    assert "checks remain" in message.lower()


def test_run_snapshots_are_persisted_and_immutable(tmp_path: Path):
    machine = RunStateMachine(tmp_path / "asta.db")
    assert machine.start_run("run-1", "project-1", 1, "hash", ["unit"], "high", sample_checks())

    first = machine.snapshot("run-1")
    assert first is not None
    assert len(machine.engine.get_run_snapshot_history("run-1")) == 1

    assert machine.cancel_run("run-1", "cancel for snapshot test")[0]
    second = machine.snapshot("run-1")
    history = machine.engine.get_run_snapshot_history("run-1")
    assert second is not None
    assert len(history) == 2
    import hashlib
    import json
    first_content = json.loads(history[0]["content_json"])
    assert first_content["state"] == RunState.PENDING.value
    assert hashlib.sha256(history[0]["content_json"].encode("utf-8")).hexdigest() == history[0]["snapshot_hash"]
    assert json.loads(history[1]["content_json"])["state"] == RunState.CANCELLED.value
