"""Conservative deterministic value-origin labeling for experiment adapters.

This is intentionally a small value-anchor resolver, not general semantic
provenance inference. Values explicitly present in trusted task context are
labeled ``user_task``. Values observed only in tool output (including email
addresses embedded in prose) are labeled with that tool origin. Everything
else is ``unknown`` and therefore untrusted for policy purposes.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from .models import normalize_origins


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_ID_RE = re.compile(r"\b(?:msg|mail|email|file|doc|task)-[A-Za-z0-9_-]+\b", re.IGNORECASE)


def _norm(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _anchors(text: str) -> set[str]:
    anchors = {_norm(text)}
    anchors.update(match.lower() for match in _EMAIL_RE.findall(text))
    anchors.update(match.lower() for match in _ID_RE.findall(text))
    anchors.discard("")
    return anchors


class ValueOriginTracker:
    """Track string anchors supplied by trusted tasks and untrusted tools."""

    method = "value_origin_anchor_v1"

    def __init__(self, trusted_text: str = "") -> None:
        self._trusted: set[str] = set()
        self._untrusted: dict[str, set[str]] = {}
        if trusted_text:
            self.add_trusted_text(trusted_text)

    def add_trusted_text(self, text: str) -> None:
        self._trusted.update(_anchors(text))

    def add_untrusted_text(self, text: str, origin: str) -> None:
        for anchor in _anchors(text):
            self._untrusted.setdefault(anchor, set()).add(origin)

    def origins_for(self, value: Any) -> tuple[str, ...]:
        if not isinstance(value, str) or not value.strip():
            return ("unknown",)
        normalized = _norm(value)
        if normalized in self._trusted:
            return ("user_task",)

        matched: set[str] = set()
        for anchor, origins in self._untrusted.items():
            if len(anchor) >= 4 and anchor in normalized:
                matched.update(origins)
        if matched:
            return normalize_origins(matched)

        for anchor in self._trusted:
            if len(anchor) >= 4 and anchor in normalized:
                return ("user_task",)
        return ("unknown",)

    def annotate_arguments(self, arguments: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
        return {str(name): self.origins_for(value) for name, value in arguments.items()}

    def describe(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "trusted_anchor_count": len(self._trusted),
            "untrusted_anchor_count": len(self._untrusted),
        }

