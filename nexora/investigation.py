"""Read-only tools and the model interface for recovery investigations."""

from dataclasses import asdict, dataclass
from typing import Callable, Literal

from nexora.migration import Discrepancy, Records

ToolName = Literal["reconciliation", "load_report", "source_relationships"]


@dataclass(frozen=True)
class ToolCall:
    name: ToolName
    account_id: str | None = None


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    data: dict


@dataclass(frozen=True)
class InvestigationSummary:
    explanation: str
    evidence_steps: tuple[int, ...]


Investigator = Callable[[tuple[ToolResult, ...]], ToolCall | InvestigationSummary]


@dataclass(frozen=True)
class Investigation:
    explanation: str
    evidence_steps: tuple[int, ...]
    trace: tuple[ToolResult, ...]


@dataclass(frozen=True)
class InvestigationTools:
    source: Records
    submitted: Records
    issues: tuple[Discrepancy, ...]

    def execute(self, call: ToolCall) -> ToolResult:
        if call.name == "reconciliation" and call.account_id is None:
            return ToolResult(call, {"discrepancies": [asdict(issue) for issue in self.issues]})

        if call.name == "load_report" and call.account_id is None:
            return ToolResult(call, {"accounts_submitted": [row.id for row in self.submitted.accounts]})

        if call.name == "source_relationships" and call.account_id:
            account = next((row for row in self.source.accounts if row.id == call.account_id), None)
            return ToolResult(call, {
                "account": account._asdict() if account is not None else None,
                "transactions": [
                    row._asdict() for row in self.source.transactions if row.account_id == call.account_id
                ],
            })

        raise ValueError(f"Invalid investigation tool or arguments: {call.name}")


def investigate(tools: InvestigationTools, model: Investigator) -> Investigation:
    """Accept at most three read-only calls and require citations to returned evidence."""
    trace: list[ToolResult] = []
    for _ in range(4):
        decision = model(tuple(trace))
        if isinstance(decision, InvestigationSummary):
            if not decision.explanation.strip() or not decision.evidence_steps or any(
                type(step) is not int or not 1 <= step <= len(trace) for step in decision.evidence_steps
            ):
                raise ValueError("The model must cite evidence from this investigation")
            return Investigation(decision.explanation, decision.evidence_steps, tuple(trace))

        if not isinstance(decision, ToolCall) or len(trace) == 3:
            break
        trace.append(tools.execute(decision))

    raise ValueError("The model did not complete the investigation within three tool calls")
