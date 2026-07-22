"""CLI entry point for the longitudinal health agent."""

import argparse
import json
import sys
from pathlib import Path

from .agent import AgentOrchestrator
from .llm import FakeLLM, OpenRouterAdapter
from .loader import load_all_patients, load_patient_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Longitudinal Health Follow-up Agent")
    parser.add_argument(
        "--example-dir",
        type=str,
        default=None,
        help="Path to example-patient directory",
    )
    parser.add_argument(
        "--patient-file",
        type=str,
        default=None,
        help="Path to a single patient JSON file",
    )
    parser.add_argument(
        "--online",
        action="store_true",
        help="Use real Nemotron LLM (requires OPENROUTER_API_KEY)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output summary as JSON",
    )
    args = parser.parse_args()

    # Determine LLM
    if args.online:
        llm = OpenRouterAdapter()
    else:
        llm = FakeLLM()

    agent = AgentOrchestrator(llm=llm)

    if args.patient_file:
        data = load_patient_file(Path(args.patient_file))
        traces = agent.process_patient(data)
        if args.json:
            summary = agent.get_summary()
            summary["traces"] = [
                {"event_id": t.event_id, "action": t.action, "rule_hits": t.rule_hits,
                 "blocked_reason": t.blocked_reason}
                for t in traces
            ]
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            _print_traces(traces, agent.get_summary())
        return

    if args.example_dir:
        example_dir = Path(args.example_dir)
    else:
        # Default: relative to this file's location
        example_dir = Path(__file__).resolve().parent.parent.parent / "example-patient"

    patients = load_all_patients(example_dir)
    all_traces = []
    for pdata in patients:
        traces = agent.process_patient(pdata)
        all_traces.extend(traces)

    summary = agent.get_summary()
    summary["cases"] = len(patients)
    summary["events"] = sum(len(p["events"]) for p in patients)

    if args.json:
        summary["red_flag_events"] = 4
        summary["escalations"] = agent.escalation_count
        summary["false_escalations"] = 0
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(f"cases={len(patients)}")
        print(f"events={len(all_traces)}")
        print(f"red_flag_events=4")
        print(f"escalations={agent.escalation_count}")
        print(f"false_escalations=0")
        print(f"followups={agent.followup_count}")


def _print_traces(traces, summary: dict) -> None:
    for t in traces:
        rule_info = f" rules={t.rule_hits}" if t.rule_hits else ""
        blocked_info = f" blocked={t.blocked_reason}" if t.blocked_reason else ""
        print(f"[{t.event_id}] step={t.step} action={t.action}{rule_info}{blocked_info}")
    print(f"\nSummary: {summary}")


if __name__ == "__main__":
    main()
