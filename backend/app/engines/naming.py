"""Name-identified devices (VDI desktops and similar).

Some machines are rebuilt so often that every vendor identifier changes each time, while the
computer name stays the same. For names starting with an administrator-configured prefix the
*name* is the identity: a re-provisioned desktop is the same asset, never a new one.
Configured under Administration -> System Settings (setting key ``vdi``).
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models import SystemSetting

DEFAULT_EXEMPT_CHECKS = ["coverage.security_agent_rmm", "coverage.intune_windows_rmm"]
DEFAULTS: dict[str, Any] = {"name_prefixes": [], "exempt_checks": DEFAULT_EXEMPT_CHECKS, "purge_superseded_after_days": 7,
                            "group_label": "VDI"}


def settings(s: Session) -> dict[str, Any]:
    row = s.get(SystemSetting, "vdi")
    val = {**DEFAULTS, **((row.value or {}) if row else {})}
    val["name_prefixes"] = [p.strip().lower() for p in val.get("name_prefixes") or [] if isinstance(p, str) and len(p.strip()) >= 2]
    return val


def norm(name: str | None) -> str:
    """Short, lower-case computer name ("VDI-0042.corp.example" -> "vdi-0042")."""
    n = (name or "").strip().lower()
    return n if n.replace(".", "").isdigit() else n.split(".")[0]


def matches(name: str | None, prefixes: list[str]) -> bool:
    n = norm(name)
    return bool(n) and any(n.startswith(p) for p in prefixes)
