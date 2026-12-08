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


def _strings(v: Any) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def settings(s: Session) -> dict[str, Any]:
    """The setting as every collection, check and correlation run reads it. Whatever is stored, this
    returns something usable: a value of the wrong kind is ignored (the built-in default applies)
    rather than raised, because an error here would stop every integration at once."""
    row = s.get(SystemSetting, "vdi")
    val = {**DEFAULTS, **(row.value if row is not None and isinstance(row.value, dict) else {})}
    # built-in exemptions always apply, including on installations that saved this setting before they existed
    val["exempt_checks"] = sorted({*_strings(val.get("exempt_checks")), *DEFAULT_EXEMPT_CHECKS})
    val["exempt_platforms"] = sorted({*_strings(val.get("exempt_platforms")), *DEFAULT_EXEMPT_PLATFORMS})
    val["name_prefixes"] = [p.strip().lower() for p in _strings(val.get("name_prefixes")) if len(p.strip()) >= 2]
    days = val.get("purge_superseded_after_days")
    if not isinstance(days, int) or isinstance(days, bool) or days < 0:
        val["purge_superseded_after_days"] = DEFAULTS["purge_superseded_after_days"]
    if not isinstance(val.get("group_label"), str) or not val["group_label"].strip():
        val["group_label"] = DEFAULTS["group_label"]
    return val


def norm(name: str | None) -> str:
    """Short, lower-case computer name ("VDI-0042.corp.example" -> "vdi-0042")."""
    n = (name or "").strip().lower()
    return n if n.replace(".", "").isdigit() else n.split(".")[0]


def matches(name: str | None, prefixes: list[str]) -> bool:
    n = norm(name)
    return bool(n) and any(n.startswith(p) for p in prefixes)
