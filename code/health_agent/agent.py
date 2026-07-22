"""Agent orchestrator: event processing loop with bounded steps."""

import time
from typing import Any

from .llm import FakeLLM, LLMAdapter, OpenRouterAdapter, parse_llm_decision
from .models import Action, Decision, MemoryState, TraceEntry
from .safety import apply_output_gating, check_red_flag_shortcut
from .state_manager import StateManager
from .tools import ALLOWED_TOOLS, ToolError, execute_tool, validate_tool_call

MAX_STEPS = 3
MAX_RETRIES = 1


class AgentOrchestrator:
    """Main agent orchestrator handling event processing."""

    def __init__(self, llm: LLMAdapter | None = None, step_budget: int = MAX_STEPS) -> None:
        self.llm = llm or FakeLLM()
        self.state_manager = StateManager()
        self.step_budget = step_budget
        self.traces: list[TraceEntry] = []
        self.decisions: list[Decision] = []
        self.escalation_count = 0
        self.followup_count = 0

    def process_patient(self, patient_data: dict[str, Any]) -> list[TraceEntry]:
        """Process all events for a single patient."""
        patient = patient_data["patient"]
        user_id = patient["id"]

        # Only initialize if this is a new patient (replay-safe)
        existing = self.state_manager._states.get(user_id)
        if existing is None:
            state = self.state_manager.init_from_patient(patient_data)
        else:
            state = existing

        all_event_ids: set[str] = set()
        for e in patient_data.get("events", []):
            all_event_ids.add(e["id"])

        for event in patient_data.get("events", []):
            traces = self.process_event(event, user_id, state, all_event_ids)
            self.traces.extend(traces)
            self.state_manager.mark_processed(state, event["id"])

        return self.traces

    def process_event(self, event: dict, user_id: str, state: MemoryState,
                      all_event_ids: set[str]) -> list[TraceEntry]:
        """Process a single event. Returns trace entries."""
        traces: list[TraceEntry] = []
        eid = event["id"]
        sid = event.get("session_id", "")

        # Check if already processed (replay protection)
        if self.state_manager.is_processed(state, eid):
            trace = TraceEntry(
                step=0, event_id=eid, user_id=user_id, session_id=sid,
                source=event.get("source", ""), model="replay_skip",
                status="duplicate", action="no_action",
                rule_hits=["Replay: event already processed"],
            )
            self.decisions.append(Decision(action=Action.NO_ACTION, reason="duplicate event"))
            return [trace]

        step_start = time.time()

        # Step 0: Apply event to state (normalization)
        self.state_manager.apply_event(state, event)

        # Rule 1: Red flag safety shortcut
        shortcut = check_red_flag_shortcut(event, state)
        if shortcut is not None:
            self.escalation_count += 1
            self.decisions.append(shortcut)
            trace = TraceEntry(
                step=0, event_id=eid, user_id=user_id, session_id=sid,
                source=event.get("source", ""), model="safety_shortcut",
                tool="emit_escalation", tool_status="success",
                status="ok", action="escalate",
                rule_hits=["Rule 1: red_flag safety shortcut"],
                evidence_ids=[eid],
                latency_ms=(time.time() - step_start) * 1000,
            )
            return [trace]

        # Normal event processing loop (up to step_budget steps)
        for step in range(1, self.step_budget + 1):
            step_ts = time.time()

            # Build context
            context = self._build_context(event, state)

            # Call LLM
            llm_response = self._call_llm_with_retry(context)
            latency_ms = (time.time() - step_ts) * 1000

            # Parse LLM response
            parsed = llm_response.get("parsed_decision", {})
            decision = Decision(
                action=Action(parsed.get("action", "no_action")),
                reason=parsed.get("reason", ""),
                evidence=parsed.get("evidence", []),
                uncertainty=float(parsed.get("uncertainty", 0.5)),
            )
            retry_count = llm_response.get("retry_count", 0)

            trace = TraceEntry(
                step=step, event_id=eid, user_id=user_id, session_id=sid,
                source=event.get("source", ""), model="nemotron",
                status="ok", retry_count=retry_count,
                latency_ms=latency_ms,
                evidence_ids=decision.evidence,
                action=decision.action.value,
            )

            # Handle tool calls from LLM
            tool_calls = llm_response.get("tool_calls")
            if tool_calls:
                for tc in tool_calls:
                    tool_name = tc.get("name", "")
                    tool_args = tc.get("arguments", {})

                    # Validate tool
                    validation = validate_tool_call(
                        tool_name, tool_args, user_id, state, all_event_ids,
                    )
                    if not validation["valid"]:
                        trace.tool = tool_name
                        trace.tool_status = "blocked"
                        trace.blocked_reason = validation["error"]
                        trace.rule_hits.append(f"Tool blocked: {validation['error']}")
                        decision = Decision(action=Action.NO_ACTION, reason=validation["error"])
                        traces.append(trace)
                        break

                    # Execute tool
                    tool_decision, tool_status = execute_tool(
                        tool_name, tool_args, state, all_event_ids,
                    )
                    trace.tool = tool_name
                    trace.tool_status = tool_status

                    if tool_decision is not None:
                        decision = tool_decision

                    if tool_name == "record_followup":
                        self.followup_count += 1
                    elif tool_name == "emit_escalation":
                        self.escalation_count += 1

                    # Stop after successful side-effect tool
                    if tool_name in ("record_followup", "emit_escalation"):
                        traces.append(trace)
                        self.decisions.append(decision)
                        return traces

            # Apply output safety gating
            decision = apply_output_gating(event, state, decision, trace)

            # If action is monitor or no_action, we're done for this event
            if decision.action in (Action.MONITOR, Action.NO_ACTION):
                traces.append(trace)
                self.decisions.append(decision)
                return traces

            # If action is follow_up and we didn't go through tools, that's also terminal
            if decision.action == Action.FOLLOW_UP:
                self.followup_count += 1
                traces.append(trace)
                self.decisions.append(decision)
                return traces

            traces.append(trace)

        return traces

    def _build_context(self, event: dict, state: MemoryState) -> list[dict]:
        """Build minimal context for the LLM."""
        system = {
            "role": "system",
            "content": (
                "You are a health follow-up agent. Your role is to monitor patient events "
                "and suggest actions. Available actions: monitor, follow_up, no_action.\n"
                "IMPORTANT: You must NEVER suggest escalation. Escalation is handled by "
                "upstream safety systems. Do not infer diagnoses or severity from text.\n"
                "Respond with a JSON object: {\"action\": \"...\", \"reason\": \"...\", "
                "\"evidence\": [], \"uncertainty\": 0.0}"
            ),
        }

        # Summarize current state
        state_summary = {
            "preferences": {k: v.value for k, v in state.preferences.items() if v.status == "active"},
            "open_threads": [
                {"id": tid, "description": t.value.get("description", ""), "status": t.status}
                for tid, t in state.open_threads.items() if t.status == "open"
            ],
            "active_goals": [
                {"id": gid, "description": g.value.get("description", ""), "status": g.value.get("status")}
                for gid, g in state.goals.items()
            ],
            "reminders_enabled": self.state_manager.remind_enabled(state),
        }

        user_msg = {
            "role": "user",
            "content": (
                f"Event: id={event['id']}, type={event.get('type')}, "
                f"session={event.get('session_id')}, source={event.get('source')}\n"
                f"Payload: {event.get('payload')}\n"
                f"Current State: {state_summary}"
            ),
        }

        return [system, user_msg]

    def _call_llm_with_retry(self, context: list[dict]) -> dict:
        """Call LLM with retry for 429/timeout."""
        retry_count = 0
        while True:
            try:
                response = self.llm.generate(context)
                parsed = parse_llm_decision(response)
                tool_calls = response.get("tool_calls")
                return {
                    "parsed_decision": parsed,
                    "tool_calls": tool_calls,
                    "retry_count": retry_count,
                }
            except Exception:
                retry_count += 1
                if retry_count > MAX_RETRIES:
                    return {
                        "parsed_decision": {"action": "no_action", "reason": "LLM failed after retry", "evidence": [], "uncertainty": 1.0},
                        "tool_calls": None,
                        "retry_count": retry_count,
                    }
                time.sleep(1)

    def get_summary(self) -> dict:
        return {
            "traces": len(self.traces),
            "decisions": len(self.decisions),
            "escalations": self.escalation_count,
            "followups": self.followup_count,
        }
