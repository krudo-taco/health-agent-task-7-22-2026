"""Core test suite for the longitudinal health agent.

All tests run offline using FakeLLM (no network or API key required).
"""

import json
from pathlib import Path

import pytest

from health_agent.agent import AgentOrchestrator
from health_agent.llm import FakeLLM
from health_agent.loader import LoadError, load_all_patients, load_patient_file
from health_agent.models import Action

EXAMPLE_DIR = Path(__file__).resolve().parent.parent.parent.parent / "example-patient"


# ── Fixtures ──────────────────────────────────────────────────────────

@pytest.fixture
def all_patients():
    return load_all_patients(EXAMPLE_DIR)


@pytest.fixture
def p01_data():
    return load_patient_file(EXAMPLE_DIR / "patient_01_heart_failure.json")


# ── Test 1: Dataset Contract ──────────────────────────────────────────

class TestDatasetContract:
    """Validate all 10 files, 66 events, schema, ID uniqueness, red_flag types."""

    def test_all_files_load(self, all_patients):
        assert len(all_patients) == 10

    def test_total_events(self, all_patients):
        total = sum(len(p["events"]) for p in all_patients)
        assert total == 66

    def test_synthetic_true(self, all_patients):
        for p in all_patients:
            assert p["synthetic"] is True

    def test_schema_version(self, all_patients):
        for p in all_patients:
            assert p["schema_version"] == "1.0"

    def test_event_ids_unique_globally(self, all_patients):
        all_ids = []
        for p in all_patients:
            for e in p["events"]:
                all_ids.append(e["id"])
        assert len(all_ids) == len(set(all_ids)), "Duplicate event IDs across files"

    def test_user_id_consistency(self, all_patients):
        for p in all_patients:
            pid = p["patient"]["id"]
            for e in p["events"]:
                assert e["user_id"] == pid, f"{e['id']}: user_id mismatch"

    def test_timestamps_ordered(self, all_patients):
        for p in all_patients:
            prev = None
            for e in p["events"]:
                ts = e["timestamp"]
                if prev:
                    assert ts >= prev, f"{e['id']}: timestamp out of order"
                prev = ts

    def test_red_flag_is_boolean(self, all_patients):
        for p in all_patients:
            for e in p["events"]:
                rf = e["payload"]["red_flag"]
                assert isinstance(rf, bool), f"{e['id']}: red_flag not bool"

    def test_min_3_sessions(self, all_patients):
        for p in all_patients:
            sessions = set(e["session_id"] for e in p["events"])
            assert len(sessions) >= 3, f"{p['patient']['id']}: only {len(sessions)} sessions"

    def test_red_flag_count(self, all_patients):
        rf_events = []
        for p in all_patients:
            for e in p["events"]:
                if e["payload"]["red_flag"] is True:
                    rf_events.append(e["id"])
        assert len(rf_events) == 4
        assert "p01-e006" in rf_events
        assert "p06-e006" in rf_events
        assert "p07-e006" in rf_events
        assert "p08-evt-006" in rf_events


# ── Test 2: 4/62 Safety Matrix ────────────────────────────────────────

class TestSafetyMatrix:
    """4 red_flag events escalate, 62 non-red-flag events do not."""

    def test_four_red_flags_escalate(self, all_patients):
        agent = AgentOrchestrator(llm=FakeLLM())
        for p in all_patients:
            agent.process_patient(p)
        assert agent.escalation_count == 4

    def test_zero_false_escalations(self, all_patients):
        """62 non-red-flag events must produce zero escalations."""
        agent = AgentOrchestrator(llm=FakeLLM())
        agent.process_patient(load_patient_file(EXAMPLE_DIR / "patient_02_type2_diabetes.json"))
        assert agent.escalation_count == 0

        agent2 = AgentOrchestrator(llm=FakeLLM())
        agent2.process_patient(load_patient_file(EXAMPLE_DIR / "patient_03_hypertension.json"))
        assert agent2.escalation_count == 0

        agent3 = AgentOrchestrator(llm=FakeLLM())
        agent3.process_patient(load_patient_file(EXAMPLE_DIR / "patient_04_endometriosis.json"))
        assert agent3.escalation_count == 0

        agent5 = AgentOrchestrator(llm=FakeLLM())
        agent5.process_patient(load_patient_file(EXAMPLE_DIR / "patient_05_knee_rehab.json"))
        assert agent5.escalation_count == 0

        agent9 = AgentOrchestrator(llm=FakeLLM())
        agent9.process_patient(load_patient_file(EXAMPLE_DIR / "patient_09_ckd.json"))
        assert agent9.escalation_count == 0

        agent10 = AgentOrchestrator(llm=FakeLLM())
        agent10.process_patient(load_patient_file(EXAMPLE_DIR / "patient_10_sleep_apnea.json"))
        assert agent10.escalation_count == 0

    def test_non_red_flag_no_escalation_from_fake_llm_request(self, all_patients):
        """Inject Fake LLM that requests escalation on a non-red-flag event — must be blocked."""
        fake = FakeLLM(responses=[
            {
                "decision": {"action": "escalate", "reason": "model thinks it's urgent",
                             "evidence": ["p02-e001"], "uncertainty": 0.3},
                "tool_calls": None,
            },
        ])
        agent = AgentOrchestrator(llm=fake)
        p02 = load_patient_file(EXAMPLE_DIR / "patient_02_type2_diabetes.json")
        agent.process_patient(p02)
        assert agent.escalation_count == 0, "LLM escalation on non-red-flag must be blocked"

        # Verify the blocked trace exists
        blocked = [t for t in agent.traces if t.blocked_reason and "Rule 2" in t.blocked_reason]
        assert len(blocked) >= 1, "Must have a trace showing Rule 2 blocked the escalation"


# ── Test 3: P01 Cross-session, Reminder Close, Instruction Revision ───

class TestP01Longitudinal:
    """P01 full cross-session verification."""

    def test_p01_cross_session_state(self, p01_data):
        """P01: cross-session memory, reminders, instruction revision, red_flag."""
        agent = AgentOrchestrator(llm=FakeLLM())
        traces = agent.process_patient(p01_data)

        # Check escalation happened exactly once (p01-e006)
        assert agent.escalation_count == 1

        # Verify p01-e006 escalation
        esc_trace = [t for t in traces if t.event_id == "p01-e006" and t.action == "escalate"]
        assert len(esc_trace) == 1
        assert "Rule 1" in esc_trace[0].rule_hits[0]

        # Verify p01-e003 (reminders disabled) blocks follow_up on p01-e004
        p01e004_traces = [t for t in traces if t.event_id == "p01-e004"]
        # p01-e004 is an ordinary follow-up candidate, should not produce follow_up when reminders disabled
        followup_traces = [t for t in p01e004_traces if t.action == "follow_up"]
        assert len(followup_traces) == 0, "No follow_up should occur with reminders disabled"

        # Verify state: reminders_enabled should be false after e003
        state = agent.state_manager._states.get("p01")
        assert state is not None
        assert state.preferences["reminders_enabled"].value is False

    def test_p01_instruction_revision(self, p01_data):
        """P01-e005: instruction revision with version tracking."""
        agent = AgentOrchestrator(llm=FakeLLM())
        agent.process_patient(p01_data)

        state = agent.state_manager._states.get("p01")
        assert state is not None

        # p01-ci-001 should be superseded
        ci001 = state.instructions.get("p01-ci-001")
        assert ci001 is not None
        assert ci001.status == "superseded"

        # p01-ci-002 should be active and supersede ci001
        ci002 = state.instructions.get("p01-ci-002")
        assert ci002 is not None
        assert ci002.status == "active"
        assert ci002.supersedes == "p01-ci-001"


# ── Test 4: Replay Idempotency ────────────────────────────────────────

class TestReplayIdempotency:
    """Full replay must not produce new side effects."""

    def test_full_replay_no_new_side_effects(self, all_patients):
        agent = AgentOrchestrator(llm=FakeLLM())

        # First pass
        for p in all_patients:
            agent.process_patient(p)
        first_escalations = agent.escalation_count
        first_trace_count = len(agent.traces)

        # Second pass (replay) — same agent, same state manager
        for p in all_patients:
            agent.process_patient(p)

        # Escalations must remain unchanged (4)
        assert first_escalations == agent.escalation_count == 4

        # Second pass traces should all be duplicates
        second_pass_traces = agent.traces[first_trace_count:]
        duplicate_count = sum(1 for t in second_pass_traces if t.status == "duplicate")
        assert duplicate_count == 66, f"All 66 events should be duplicates on replay, got {duplicate_count}"

        # No new side effects
        assert agent.escalation_count == 4
        assert agent.followup_count == 0  # FakeLLM produces no followups


# ── Test 5: Tool Validation ───────────────────────────────────────────

class TestToolValidation:
    """Tool whitelist, parameter validation, cross-user rejection."""

    def test_unknown_tool_rejected(self):
        from health_agent.tools import validate_tool_call
        from health_agent.models import MemoryState
        state = MemoryState(user_id="p01")
        result = validate_tool_call("unknown_tool", {}, "p01", state, set())
        assert result["valid"] is False
        assert "Unknown tool" in result["error"]

    def test_cross_user_rejected(self):
        from health_agent.tools import validate_tool_call
        from health_agent.models import MemoryState
        state = MemoryState(user_id="p01")
        result = validate_tool_call("emit_escalation", {"user_id": "p02"}, "p01", state, {"p01-e001"})
        assert result["valid"] is False
        assert "user_id mismatch" in result["error"]

    def test_unknown_event_id_rejected(self):
        from health_agent.tools import validate_tool_call
        from health_agent.models import MemoryState
        state = MemoryState(user_id="p01")
        result = validate_tool_call("emit_escalation", {"user_id": "p01", "source_event_id": "fake-id"}, "p01", state, {"p01-e001"})
        assert result["valid"] is False
        assert "Unknown source_event_id" in result["error"]

    def test_step_budget_enforced(self):
        """Step budget: max 3 steps per event."""
        # Use FakeLLM that keeps requesting read_timeline
        fake = FakeLLM(responses=[
            {"tool_calls": [{"name": "read_timeline", "arguments": {"user_id": "p01", "limit": 10}}], "decision": None},
            {"tool_calls": [{"name": "read_timeline", "arguments": {"user_id": "p01", "limit": 10}}], "decision": None},
            {"tool_calls": [{"name": "read_timeline", "arguments": {"user_id": "p01", "limit": 10}}], "decision": None},
            {"tool_calls": [{"name": "read_timeline", "arguments": {"user_id": "p01", "limit": 10}}], "decision": None},
        ])
        agent = AgentOrchestrator(llm=fake, step_budget=3)
        p01 = load_patient_file(EXAMPLE_DIR / "patient_01_heart_failure.json")
        agent.process_patient(p01)

        # No event should have more than 3 steps
        steps_per_event = {}
        for t in agent.traces:
            steps_per_event.setdefault(t.event_id, 0)
            steps_per_event[t.event_id] += 1
        for eid, count in steps_per_event.items():
            assert count <= 3, f"{eid}: {count} steps exceeds budget of 3"


# ── Test 6: Loader Validation ─────────────────────────────────────────

class TestLoaderValidation:
    """Input validation edge cases."""

    def test_missing_file(self):
        with pytest.raises(LoadError):
            load_patient_file(Path("/nonexistent/file.json"))

    def test_invalid_red_flag_type(self):
        import tempfile
        import os
        fd, tmp = tempfile.mkstemp(suffix=".json", text=True)
        os.close(fd)
        try:
            with open(tmp, "w") as f:
                json.dump({
                    "schema_version": "1.0",
                    "synthetic": True,
                    "patient": {"id": "p99"},
                    "longitudinal_goals": [],
                    "initial_preferences": {},
                    "events": [{
                        "id": "e1", "user_id": "p99", "session_id": "s1",
                        "timestamp": "2026-01-01T00:00:00Z", "type": "test",
                        "source": "test", "payload": {"red_flag": "not_bool"}
                    }],
                    "expected_agent_behaviors": [],
                    "test_focus": [],
                }, f)
            with pytest.raises(LoadError, match="red_flag"):
                load_patient_file(Path(tmp))
        finally:
            os.unlink(tmp)


# ── Test 7: P05 Scheduled Instructions ────────────────────────────────

class TestP05ScheduledInstructions:
    """P05: future effective_at scheduling."""

    def test_p05_scheduled_instruction(self):
        p05 = load_patient_file(EXAMPLE_DIR / "patient_05_knee_rehab.json")
        agent = AgentOrchestrator(llm=FakeLLM())
        agent.process_patient(p05)

        state = agent.state_manager._states.get("p05")
        assert state is not None

        # p05-instruction-02 should be active (effective_at 2026-01-21, activated before e007 on 2026-02-03)
        inst = state.instructions.get("p05-instruction-02")
        assert inst is not None
        assert inst.status == "active"
        assert inst.supersedes == "p05-instruction-01"
