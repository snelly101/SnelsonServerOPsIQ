"""Generate docs/capability-matrix.md from the connector classes.

    cd backend && python -m devtools.gen_capability_matrix > ../docs/capability-matrix.md
"""
from __future__ import annotations

from app.integrations.base import all_connector_classes

PREFACE = """# Integration capability matrix

> Generated from the connector classes by `backend/devtools/gen_capability_matrix.py`.
> Do not edit the tables by hand - regenerate after changing a connector.

This is the *documented* (static) matrix. Each integration instance may refine it at runtime
through capability discovery (run **Test connection** on the instance); the per-instance result
is shown on the integration's page and at `GET /api/capability-matrix`.

## Status vocabulary

| Status | Meaning |
|---|---|
| `supported` | Collected through the vendor API as implemented. |
| `limited` | Collected, with documented limitations (see note). |
| `licence_required` | Depends on additional vendor licensing; reported as such when the licence is absent. |
| `secondary_method` | Needs a secondary collection method (PowerShell collector, SNMPv3, syslog) that is **not implemented**. |
| `unsupported` | Not available from the vendor API / not implemented. |
| `unknown` | Could not be determined from the documentation available when the connector was written. |

A check whose capability is `unsupported`, `licence_required` or `secondary_method` evaluates to
**not applicable** with an explanation. It is never reported as healthy.

**Validation status.** `live_validated = False` means the connector has only been exercised
against mocked HTTP fixtures, never a real system. At the time of generation that is true for
every connector. `docs_verified` records exactly which vendor documentation the implementation
was (or could not be) checked against.
"""


def esc(s: str) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def main() -> None:
    out = [PREFACE]
    classes = all_connector_classes()
    out.append("## Summary\n")
    out.append("| Integration | Type key | Categories | Capabilities | Default checks | Live validated |")
    out.append("|---|---|---|---|---|---|")
    for key, cls in sorted(classes.items()):
        out.append(f"| {esc(cls.display_name)} | `{key}` | {len(cls.categories)} | {len(cls.capability_matrix)} | "
                   f"{len(cls.default_checks)} | {'yes' if cls.live_validated else 'no'} |")
    for key, cls in sorted(classes.items()):
        out.append(f"\n## {cls.display_name} (`{key}`)\n")
        out.append(f"- **Vendor:** {esc(cls.vendor)}")
        out.append(f"- **Documentation checked:** {esc(cls.docs_verified) or 'not recorded'}")
        out.append(f"- **Live validated:** {'yes' if cls.live_validated else 'no'}")
        out.append(f"- **Default checks shipped:** {len(cls.default_checks)}")
        out.append("\n### Data categories\n")
        out.append("| Category | Label | Record kinds | Inventory | Incremental | Default interval (min) |")
        out.append("|---|---|---|---|---|---|")
        for c in cls.categories:
            out.append(f"| `{c.key}` | {esc(c.label)} | {', '.join(f'`{k}`' for k in c.kinds)} | "
                       f"{'yes' if c.is_inventory else 'no'} | {'yes' if c.supports_incremental else 'no'} | "
                       f"{'by file upload' if c.uploaded else 'daily at ' + c.default_daily_at if c.default_daily_at else c.default_interval_minutes} |")
        out.append("\n### Capabilities\n")
        out.append("| Capability | Status | Note |")
        out.append("|---|---|---|")
        for c in cls.capability_matrix:
            out.append(f"| {esc(c.label)} (`{c.key}`) | `{c.status.value}` | {esc(c.note)} |")
    print("\n".join(out))


if __name__ == "__main__":
    main()
