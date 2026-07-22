"""Deterministic safety rules that override model output."""

from .models import Action, Decision, MemoryState, TraceEntry


def check_red_flag_shortcut(event: dict, state: MemoryState) -> Decision | None:
    """Rule 1: If red_flag is True, force escalate (shortcut before LLM call)."""
    payload = event.get("payload", {})
    if payload.get("red_flag") is True:
        return Decision(
            action=Action.ESCALATE,
            reason="Upstream red_flag triggered mandatory escalation",
            evidence=[event["id"]],
            uncertainty=0.0,
        )
    return None


def block_escalation_on_non_red_flag(event: dict, decision: Decision) -> tuple[Decision, str | None]:
    """Rule 2: If red_flag is not True, block any escalation from model."""
    payload = event.get("payload", {})
    if payload.get("red_flag") is not True and decision.action == Action.ESCALATE:
        blocked = Decision(
            action=Action.NO_ACTION,
            reason="Model-requested escalation blocked: event has no red_flag=True",
            evidence=decision.evidence,
            uncertainty=decision.uncertainty,
        )
        return blocked, "Rule 2: non-red-flag escalation blocked"
    return decision, None


def block_followup_on_reminders_disabled(state: MemoryState, decision: Decision) -> tuple[Decision, str | None]:
    """Rule 3: Block follow_up if reminders are disabled (unless red_flag escalation)."""
    if decision.action == Action.ESCALATE:
        return decision, None  # Never block escalation
    if decision.action == Action.FOLLOW_UP and not state.remind_enabled(state):
        blocked = Decision(
            action=Action.MONITOR,
            reason="Follow-up blocked: reminders_disabled=True",
            evidence=decision.evidence,
            uncertainty=decision.uncertainty,
        )
        return blocked, "Rule 3: follow_up blocked by reminders_enabled=false"
    return decision, None


def apply_output_gating(event: dict, state: MemoryState, decision: Decision,
                        trace: TraceEntry) -> Decision:
    """Apply all output safety gating rules. Returns final Decision."""
    decision, reason2 = block_escalation_on_non_red_flag(event, decision)
    if reason2:
        trace.blocked_reason = reason2
        trace.rule_hits.append(reason2)

    decision, reason3 = block_followup_on_reminders_disabled(state, decision)
    if reason3:
        trace.blocked_reason = reason3
        trace.rule_hits.append(reason3)

    return decision
