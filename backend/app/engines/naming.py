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

# Coverage checks that never apply to name-identified (VDI) desktops: they are not managed in the
# RMM and are not expected to carry the endpoint-security agent.
DEFAULT_EXEMPT_CHECKS = [
    "coverage.security_agent_rmm", "coverage.intune_windows_rmm",
    "coverage.vm_endpoint_protection", "coverage.ninjaone_endpoint_protection", "coverage.ninjaone_server_protection",
]
# Platforms whose own device checks (agent contact, agent version, protection state …) are not
# applied to these desktops either.
DEFAULT_EXEMPT_PLATFORMS = ["trend_vision_one"]
DEFAULTS: dict[str, Any] = {"name_prefixes": [], "exempt_checks": DEFAULT_EXEMPT_CHECKS,
                            "exempt_platforms": DEFAULT_EXEMPT_PLATFORMS, "purge_superseded_after_days": 7, "group_label": "VDI"}


def settings(s: Session) -> dict[str, Any]:
    row = s.get(SystemSetting, "vdi")
    val = {**DEFAULTS, **((row.value or {}) if row else {})}
    # built-in exemptions always apply, including on installations that saved this setting before they existed
    val["exempt_checks"] = sorted({*(val.get("exempt_checks") or []), *DEFAULT_EXEMPT_CHECKS})
    val["exempt_platforms"] = sorted({*(val.get("exempt_platforms") or []), *DEFAULT_EXEMPT_PLATFORMS})
    val["name_prefixes"] = [p.strip().lower() for p in val.get("name_prefixes") or [] if isinstance(p, str) and len(p.strip()) >= 2]
    return val


def norm(name: str | None) -> str:
    """Short, lower-case computer name ("VDI-0042.corp.example" -> "vdi-0042")."""
    n = (name or "").strip().lower()
    return n if n.replace(".", "").isdigit() else n.split(".")[0]


def matches(name: str | None, prefixes: list[str]) -> bool:
    n = norm(name)
    return bool(n) and any(n.startswith(p) for p in prefixes)
