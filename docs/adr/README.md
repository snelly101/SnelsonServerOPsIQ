# Architectural decision records

- [0001 Synchronous SQLAlchemy 2 with psycopg 3 everywhere](0001-synchronous-sqlalchemy-psycopg3.md)
- [0002 Database-driven schedules with a single Celery beat tick](0002-database-driven-scheduler.md)
- [0003 PostgreSQL advisory locks prevent overlapping collections](0003-advisory-locks-for-overlap.md)
- [0004 Normalised JSONB source records and declarative checks](0004-normalised-jsonb-records-declarative-checks.md)
- [0005 Every inventory record gets a canonical asset; uncertain matches are suggestions](0005-every-record-gets-an-asset-suggest-not-merge.md)
- [0006 Server-side sessions in Redis with a CSRF header, not browser-held tokens](0006-server-side-sessions-csrf-header.md)
- [0007 Fernet (MultiFernet) credential encryption with the key outside the database](0007-fernet-credential-encryption.md)
- [0008 Append-only audit log and snapshots enforced by triggers and hash chains](0008-append-only-evidence.md)
- [0009 Check history is written on change plus a 24-hour heartbeat](0009-check-history-compression.md)
- [0010 Issue occurrences record transitions, not every re-detection](0010-issue-occurrences-are-transitions.md)
- [0011 Assurance "verified" requires an independent source count](0011-verified-requires-independent-count.md)
- [0012 Demonstration data lives in a development-only tool outside the application](0012-demo-data-isolated-in-devtools.md)
