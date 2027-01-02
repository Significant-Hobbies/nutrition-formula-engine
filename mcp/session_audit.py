"""An in-memory activity export for one Formula stdio process."""

from collections import deque
from datetime import datetime, timezone
from time import monotonic_ns
from uuid import uuid4

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext

from tool_catalog import GROUPS, resolve_choice

MAX_EVENTS = 500


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class FormulaSessionAudit:
    def __init__(self, tool_names: set[str]) -> None:
        self._tool_names = frozenset(tool_names)
        self._session_id = str(uuid4())
        self._events: deque[dict[str, object]] = deque(maxlen=MAX_EVENTS)
        self._sequence = 0

    def _record(self, event_type: str, details: dict[str, object]) -> None:
        self._sequence += 1
        self._events.append({
            "sequence": self._sequence,
            "timestamp": _timestamp(),
            "type": event_type,
            "details": details,
        })

    async def capture(self, ctx: ServerRequestContext, call_next: CallNext) -> HandlerResult:
        if ctx.method != "tools/call" or ctx.request_id is None:
            return await call_next(ctx)

        name = (ctx.params or {}).get("name")
        if isinstance(name, str) and name in GROUPS:
            # Record only a known public group name for malformed options.
            choice = resolve_choice(name, ctx.params.get("arguments"))
            if choice:
                name = choice[0]
        elif not isinstance(name, str) or name not in self._tool_names:
            return await call_next(ctx)

        started = monotonic_ns()
        status = "failed"
        try:
            result = await call_next(ctx)
            # The stdio runner serializes tool results before middleware sees them.
            wire_result = result if isinstance(result, dict) else {}
            if wire_result.get("isError") is not True:
                status = "completed"
                structured = wire_result.get("structuredContent")
                if isinstance(structured, dict) and structured.get("status") == "needs_correction":
                    status = "needs_correction"
            return result
        finally:
            self._record("tool_call_finished", {
                "tool": name,
                "status": status,
                "duration_ms": (monotonic_ns() - started) // 1_000_000,
            })

    def export(self) -> dict[str, object]:
        self._record("audit_log_downloaded", {"event_count_before_download": len(self._events)})
        return {
            "schema_version": 1,
            "session_id": self._session_id,
            "exported_at": _timestamp(),
            "privacy": "Tool inputs, formula details, file paths, and tool outputs are excluded.",
            "event_count": len(self._events),
            "events": list(self._events),
        }
