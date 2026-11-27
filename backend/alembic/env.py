from alembic import context
from sqlalchemy import create_engine, pool

import app.models  # noqa: F401 - register tables
from app.core.config import get_settings
from app.core.db import Base

target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to):
    # monthly partitions are managed at runtime by app.engines.retention
    if type_ == "table" and reflected and compare_to is None and (
        name.startswith("check_results_") or name.startswith("metric_observations_")
    ):
        return False
    return True


def run_migrations_online() -> None:
    engine = create_engine(get_settings().database_url, poolclass=pool.NullPool)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, include_object=include_object,
                          compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(url=get_settings().database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_migrations_online()
