import os

from .adapters.database import SQLStore
from .adapters.http import create_app


def store_from_env() -> SQLStore:
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError("DATABASE_URL должен указывать на PostgreSQL через psycopg.")
    return SQLStore(url)


def app_factory():
    hosts = tuple(os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(","))
    return create_app(
        store_from_env(),
        os.environ.get("DISPATCHER_TOKEN", ""),
        os.environ.get("OBSERVER_TOKEN", ""),
        tuple(host.strip() for host in hosts),
        docs=os.environ.get("ENABLE_OPENAPI") == "1",
    )
