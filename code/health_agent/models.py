"""Data models for the longitudinal health agent."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Action(str, Enum):
    MONITOR = "monitor"
    FOLLOW_UP = "follow_up"
    ESCALATE = "escalate"
    NO_ACTION = "no_action"


@dataclass
class Decision:
    action: Action
    reason: str
    evidence: list[str] = field(default_factory=list)
    uncertainty: float = 0.0


@dataclass
class TraceEntry:
    step: int
    event_id: str
    user_id: str
    session_id: str
    source: str
    model: str
    tool: Optional[str] = None
    tool_status: Optional[str] = None
    status: str = "ok"
    retry_count: int = 0
    latency_ms: float = 0.0
    blocked_reason: Optional[str] = None
    rule_hits: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    action: Optional[str] = None


@dataclass
class MemoryItem:
    id: str
    value: Any
    status: str  # active, superseded, resolved, scheduled
    observed_at: str
    source_event_id: Optional[str] = None
    source: str = ""
    supersedes: Optional[str] = None
    superseded_by: Optional[str] = None


@dataclass
class MemoryState:
    user_id: str
    facts: dict[str, MemoryItem] = field(default_factory=dict)
    hypotheses: dict[str, MemoryItem] = field(default_factory=dict)
    goals: dict[str, MemoryItem] = field(default_factory=dict)
    open_threads: dict[str, MemoryItem] = field(default_factory=dict)
    preferences: dict[str, MemoryItem] = field(default_factory=dict)
    instructions: dict[str, MemoryItem] = field(default_factory=dict)
    processed_event_ids: set[str] = field(default_factory=set)
    scheduled_items: list[dict] = field(default_factory=list)
