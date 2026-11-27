"""Operational command line: ``python -m app.cli <command>``."""
from __future__ import annotations

import argparse
import json
import sys


def main() -> None:
    p = argparse.ArgumentParser(prog="opsiq")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed", help="idempotently seed reference data (check library, rules, retention, partitions)")
    sub.add_parser("generate-key", help="print a new credential encryption key")
    sub.add_parser("rotate-keys", help="re-encrypt all stored credentials under the first key in OPSIQ_CREDENTIAL_KEYS")
    sub.add_parser("verify-audit", help="verify the audit log hash chain")
    sub.add_parser("verify-snapshots", help="verify integrity hashes of all daily snapshots")
    sub.add_parser("check-config", help="validate runtime configuration")
    args = p.parse_args()

    from app.core.config import get_settings
    from app.core.db import session_scope

    if args.cmd == "generate-key":
        from app.core.crypto import generate_key
        print(generate_key())
    elif args.cmd == "check-config":
        get_settings().validate_for_runtime()
        print("configuration ok")
    elif args.cmd == "seed":
        from app.engines import bootstrap
        with session_scope() as s:
            print(json.dumps(bootstrap.seed(s)))
    elif args.cmd == "rotate-keys":
        from sqlalchemy import select

        from app.core import audit
        from app.core.crypto import reencrypt
        from app.models import IntegrationInstance, NotificationChannel
        n = 0
        with session_scope() as s:
            for inst in s.execute(select(IntegrationInstance).where(IntegrationInstance.secrets_encrypted.is_not(None))).scalars():
                inst.secrets_encrypted = reencrypt(inst.secrets_encrypted)
                n += 1
            for ch in s.execute(select(NotificationChannel).where(NotificationChannel.secret_encrypted.is_not(None))).scalars():
                ch.secret_encrypted = reencrypt(ch.secret_encrypted)
                n += 1
            audit.record(s, audit.Actor(None, "cli", "service"), "credentials.key_rotation", "system", "", None, {"reencrypted": n})
        print(f"re-encrypted {n} credential blobs; the old key can now be removed from OPSIQ_CREDENTIAL_KEYS")
    elif args.cmd == "verify-audit":
        from app.core import audit
        with session_scope() as s:
            r = audit.verify_chain(s)
        print(json.dumps(r))
        sys.exit(0 if r["ok"] else 2)
    elif args.cmd == "verify-snapshots":
        from sqlalchemy import select

        from app.engines.reporting import verify_snapshot
        from app.models import DailySnapshot
        bad = []
        with session_scope() as s:
            total = 0
            for snap in s.execute(select(DailySnapshot)).scalars().yield_per(100):
                total += 1
                if not verify_snapshot(snap):
                    bad.append(str(snap.id))
        print(json.dumps({"checked": total, "failed": bad}))
        sys.exit(0 if not bad else 2)


if __name__ == "__main__":
    main()
