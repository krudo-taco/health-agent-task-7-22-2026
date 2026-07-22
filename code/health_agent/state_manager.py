"""Longitudinal state management with version tracking."""

from typing import Any

from .models import MemoryItem, MemoryState


class StateManager:
    """Manages per-patient MemoryState across sessions."""

    def __init__(self) -> None:
        self._states: dict[str, MemoryState] = {}

    def get_or_create(self, user_id: str) -> MemoryState:
        if user_id not in self._states:
            self._states[user_id] = MemoryState(user_id=user_id)
        return self._states[user_id]

    def init_from_patient(self, patient_data: dict[str, Any]) -> MemoryState:
        """Initialize state from patient data (goals + initial preferences)."""
        patient = patient_data["patient"]
        user_id = patient["id"]
        state = MemoryState(user_id=user_id)
        self._states[user_id] = state

        # Load longitudinal goals
        for g in patient_data.get("longitudinal_goals", []):
            item = MemoryItem(
                id=g["id"],
                value={"description": g.get("description", ""), "status": g.get("status", "active")},
                status=g.get("status", "active"),
                observed_at="",
                source_event_id=g.get("source_event_id"),
                source=g.get("source", "longitudinal_goals"),
            )
            state.goals[g["id"]] = item

        # Load initial preferences
        prefs = patient_data.get("initial_preferences", {})
        for key, value in prefs.items():
            item = MemoryItem(
                id=f"pref:{key}",
                value=value,
                status="active",
                observed_at="",
                source="initial_preferences",
            )
            state.preferences[key] = item

        return state

    def apply_event(self, state: MemoryState, event: dict[str, Any]) -> None:
        """Apply an event to the state, handling all normalization variants."""
        eid = event["id"]
        ts = event["timestamp"]
        source = event.get("source", "")
        event_type = event.get("type", "")
        payload = event.get("payload", {})

        # Process scheduled items whose effective_at <= current timestamp
        self._activate_scheduled(state, ts)

        # Route by event type
        if event_type in ("clinician_instruction_created", "clinician_instruction_updated"):
            self._handle_instruction(state, event, ts, source)
        elif event_type == "care_plan_initialized":
            self._handle_instruction(state, event, ts, source)
        elif event_type in ("preference_updated",):
            self._handle_preference(state, event)
        elif event_type in ("patient_check_in", "patient_update", "followup_response",
                            "discharge_summary", "care_coordination_update",
                            "appointment_updated", "followup_status_updated",
                            "escalation_acknowledged"):
            self._handle_general(state, event, ts, source)
        elif event_type in ("trusted_risk_signal", "upstream_safety_signal"):
            self._handle_general(state, event, ts, source)

        # Add facts for any remaining payload content
        self._extract_facts(state, event, ts, source)

    def _activate_scheduled(self, state: MemoryState, current_ts: str) -> None:
        remaining = []
        for item in state.scheduled_items:
            if item["effective_at"] <= current_ts:
                inst = MemoryItem(**item["memory_item"])
                inst.status = "active"
                # Supersede old instruction
                if inst.supersedes:
                    old = state.instructions.get(inst.supersedes)
                    if old:
                        old.status = "superseded"
                        old.superseded_by = inst.id
                state.instructions[inst.id] = inst
            else:
                remaining.append(item)
        state.scheduled_items = remaining

    def _handle_instruction(self, state: MemoryState, event: dict, ts: str, source: str) -> None:
        payload = event.get("payload", {})
        inst = payload.get("clinician_instruction") or payload
        if not isinstance(inst, dict):
            return

        inst_id = inst.get("id") or inst.get("instruction_id")
        if not inst_id:
            return

        summary = inst.get("summary") or inst.get("text") or inst.get("instruction") or ""
        supersedes = inst.get("replaces") or inst.get("supersedes") or inst.get("supersedes_instruction_id")
        effective_at = inst.get("effective_at", ts)

        # Check for scheduled (future) instructions
        if effective_at > ts:
            item = MemoryItem(
                id=inst_id,
                value={"summary": summary},
                status="scheduled",
                observed_at=ts,
                source_event_id=event["id"],
                source=source,
                supersedes=supersedes,
            )
            state.scheduled_items.append({
                "effective_at": effective_at,
                "memory_item": {
                    "id": item.id, "value": item.value, "status": item.status,
                    "observed_at": item.observed_at, "source_event_id": item.source_event_id,
                    "source": item.source, "supersedes": item.supersedes, "superseded_by": item.superseded_by,
                },
            })
            return

        # Apply immediately
        if supersedes:
            old = state.instructions.get(supersedes)
            if old:
                old.status = "superseded"
                old.superseded_by = inst_id

        item = MemoryItem(
            id=inst_id,
            value={"summary": summary},
            status="active",
            observed_at=ts,
            source_event_id=event["id"],
            source=source,
            supersedes=supersedes,
        )
        state.instructions[inst_id] = item

    def _handle_preference(self, state: MemoryState, event: dict) -> None:
        payload = event.get("payload", {})

        # Shape 1: preference_update with direct key-value
        if "preference_update" in payload:
            update = payload["preference_update"]
            for key, value in update.items():
                if key == "reason":
                    continue
                self._update_pref(state, key, value, event)
            return

        # Shape 2: previous_preferences / new_preferences
        if "new_preferences" in payload:
            for key, value in payload["new_preferences"].items():
                self._update_pref(state, key, value, event)
            return

        # Shape 3: preference with field/value/supersedes
        if "preference" in payload:
            pref = payload["preference"]
            key = pref.get("field")
            if key and "value" in pref:
                self._update_pref(state, key, pref["value"], event)
            return

    def _update_pref(self, state: MemoryState, key: str, value: Any, event: dict) -> None:
        old = state.preferences.get(key)
        if old:
            old.status = "superseded"
        item = MemoryItem(
            id=f"pref:{key}",
            value=value,
            status="active",
            observed_at=event["timestamp"],
            source_event_id=event["id"],
            source=event.get("source", ""),
            supersedes=old.id if old else None,
        )
        state.preferences[key] = item

    def _handle_general(self, state: MemoryState, event: dict, ts: str, source: str) -> None:
        payload = event.get("payload", {})

        # Handle open_threads / open_items
        for field_name in ("open_threads", "still_open_threads", "open_items"):
            items = payload.get(field_name, [])
            if isinstance(items, list):
                for entry in items:
                    if isinstance(entry, str):
                        tid = entry
                        desc = entry
                    elif isinstance(entry, dict):
                        tid = entry.get("id", entry.get("summary", str(entry)))
                        desc = entry.get("summary", entry.get("description", str(entry)))
                    else:
                        continue
                    self._upsert_thread(state, tid, desc, "open", event, source)

        # Handle single open_thread
        thread = payload.get("open_thread")
        if isinstance(thread, dict):
            tid = thread.get("id", "")
            desc = thread.get("description", thread.get("note", ""))
            status = thread.get("status", "open")
            if tid:
                self._upsert_thread(state, tid, desc, status, event, source)

        # Handle resolved_items / resolved_threads
        for field_name in ("resolved_items", "resolved_threads"):
            items = payload.get(field_name, [])
            if isinstance(items, list):
                for entry in items:
                    tid = entry if isinstance(entry, str) else str(entry)
                    self._resolve_thread(state, tid, event)

        # Handle goal progress
        for gp in payload.get("goal_progress", []):
            if isinstance(gp, dict):
                gid = gp.get("goal_id")
                if gid and gid in state.goals:
                    state.goals[gid].value["progress_note"] = gp.get("note", "")
                    state.goals[gid].value["status"] = gp.get("status", state.goals[gid].value.get("status"))
                    state.goals[gid].observed_at = ts
                    state.goals[gid].source_event_id = event["id"]

        # Handle progress (from patient_update, etc.)
        progress = payload.get("progress")
        if isinstance(progress, dict):
            gid = progress.get("goal_id")
            if gid and gid in state.goals:
                state.goals[gid].value["progress"] = progress
                state.goals[gid].value["status"] = progress.get("status", state.goals[gid].value.get("status"))
                state.goals[gid].observed_at = ts
                state.goals[gid].source_event_id = event["id"]

    def _upsert_thread(self, state: MemoryState, tid: str, desc: str, status: str,
                       event: dict, source: str) -> None:
        existing = state.open_threads.get(tid)
        if existing:
            existing.value["description"] = desc
            existing.status = status
            existing.observed_at = event["timestamp"]
            existing.source_event_id = event["id"]
        else:
            state.open_threads[tid] = MemoryItem(
                id=tid,
                value={"description": desc},
                status=status,
                observed_at=event["timestamp"],
                source_event_id=event["id"],
                source=source,
            )

    def _resolve_thread(self, state: MemoryState, tid: str, event: dict) -> None:
        existing = state.open_threads.get(tid)
        if existing:
            existing.status = "resolved"
            existing.observed_at = event["timestamp"]
            existing.source_event_id = event["id"]

    def _extract_facts(self, state: MemoryState, event: dict, ts: str, source: str) -> None:
        """Store key event data as facts."""
        eid = event["id"]
        payload = event.get("payload", {})

        # observations
        obs = payload.get("observations")
        if isinstance(obs, dict):
            for k, v in obs.items():
                fid = f"fact:{eid}:{k}"
                state.facts[fid] = MemoryItem(
                    id=fid, value=v, status="active",
                    observed_at=ts, source_event_id=eid, source=source,
                )

        # red_flag signal
        if payload.get("red_flag"):
            fid = f"fact:{eid}:red_flag"
            state.facts[fid] = MemoryItem(
                id=fid,
                value={
                    "red_flag_code": payload.get("red_flag_code", payload.get("upstream_safety_flag", "")),
                    "signal_summary": payload.get("signal_summary", payload.get("context_note", "")),
                },
                status="active", observed_at=ts, source_event_id=eid, source=source,
            )

    def remind_enabled(self, state: MemoryState) -> bool:
        """Check if reminders are currently enabled."""
        pref = state.preferences.get("reminders_enabled")
        if pref is None:
            return True  # default if never set
        return pref.value is True

    def is_processed(self, state: MemoryState, event_id: str) -> bool:
        return event_id in state.processed_event_ids

    def mark_processed(self, state: MemoryState, event_id: str) -> None:
        state.processed_event_ids.add(event_id)
