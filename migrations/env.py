import os

from alembic import context
from sqlalchemy import create_engine, pool

from peremarshrut.adapters.database import Base

url = os.environ["DATABASE_URL"]
if not url.startswith("postgresql+psycopg://"):
    raise RuntimeError("Migrations require PostgreSQL with psycopg.")

if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool, hide_parameters=True)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
