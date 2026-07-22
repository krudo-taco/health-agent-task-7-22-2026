"""Three local tools with whitelist and parameter validation."""

from typing import Any

from .models import Action, Decision, MemoryState, TraceEntry

ALLOWED_TOOLS = {"read_timeline", "record_followup", "emit_escalation"}


class ToolError(Exception):
    pass


def validate_tool_call(tool_name: str, arguments: dict, event_user_id: str,
                       state: MemoryState, known_event_ids: set[str]) -> dict:
    """Validate tool name and parameters. Returns dict with 'valid' and optional 'error'."""
    if tool_name not in ALLOWED_TOOLS:
        return {"valid": False, "error": f"Unknown tool: {tool_name}"}

    user_id = arguments.get("user_id")
    if user_id != event_user_id:
        return {"valid": False, "error": f"user_id mismatch: {user_id} != {event_user_id}"}

    if tool_name in ("record_followup", "emit_escalation"):
        source_event_id = arguments.get("source_event_id")
        if source_event_id not in known_event_ids:
            return {"valid": False, "error": f"Unknown source_event_id: {source_event_id}"}

        evidence = arguments.get("evidence_ids", [])
        if isinstance(evidence, list):
            for eid in evidence:
                if eid not in known_event_ids:
                    return {"valid": False, "error": f"Unknown evidence_id: {eid}"}

    if tool_name == "read_timeline":
        limit = arguments.get("limit")
        if limit is not None and (not isinstance(limit, int) or limit < 1):
            return {"valid": False, "error": f"Invalid limit: {limit}"}

    return {"valid": True}


def execute_tool(tool_name: str, arguments: dict, state: MemoryState,
                 known_event_ids: set[str]) -> tuple[Decision | None, str]:
    """Execute a validated tool call. Returns (Decision, status_message)."""
    if tool_name == "read_timeline":
        limit = arguments.get("limit", 20)
        events = _read_timeline(state, limit)
        return None, f"Timeline: {len(events)} items"

    elif tool_name == "record_followup":
        eid = arguments["source_event_id"]
        reason = arguments.get("reason", "")
        evidence = arguments.get("evidence_ids", [])
        _record_followup(state, eid, reason, evidence)
        return Decision(
            action=Action.FOLLOW_UP,
            reason=reason,
            evidence=evidence,
            uncertainty=0.0,
        ), "follow_up recorded"

    elif tool_name == "emit_escalation":
        eid = arguments["source_event_id"]
        reason = arguments.get("reason", "")
        evidence = arguments.get("evidence_ids", [])
        _emit_escalation(state, eid, reason, evidence)
        return Decision(
            action=Action.ESCALATE,
            reason=reason,
            evidence=evidence,
            uncertainty=0.0,
        ), "escalation emitted"

    return None, "unknown tool"


def _read_timeline(state: MemoryState, limit: int) -> list[dict[str, Any]]:
    """Read timeline of recent events for a user."""
    items: list[dict] = []
    for store in [state.facts, state.goals, state.open_threads, state.instructions, state.preferences]:
        for item in store.values():
            items.append({
                "id": item.id, "value": item.value, "status": item.status,
                "observed_at": item.observed_at, "source": item.source,
            })
    items.sort(key=lambda x: x["observed_at"], reverse=True)
    return items[:limit]


def _record_followup(state: MemoryState, event_id: str, reason: str, evidence: list[str]) -> None:
    pass  # Side-effect recorded via Decision return


def _emit_escalation(state: MemoryState, event_id: str, reason: str, evidence: list[str]) -> None:
    pass  # Side-effect recorded via Decision return
