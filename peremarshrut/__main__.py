import argparse
import json
import logging
import os
import signal
import subprocess
from pathlib import Path
from secrets import token_urlsafe
from threading import Event

from .adapters.optimizer import optimize
from .application.dispatch import run_job
from .application.scenario import compare, demo_incidents, demo_shift
from .domain.models import Strategy


def worker(once: bool) -> None:
    from sqlalchemy.exc import OperationalError

    from .bootstrap import store_from_env

    database = store_from_env()
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    logger = logging.getLogger("worker")
    while not stop.is_set():
        try:
            worked = run_job(database, optimize)
        except OperationalError:
            if once:
                raise
            logger.warning("Database connection interrupted. Retrying.")
            stop.wait(2)
            continue
        if once:
            return
        if not worked:
            stop.wait(0.5)


def init_env() -> None:
    path = Path(".env")
    if path.exists():
        print("Существующий .env используется повторно.")
        return
    variables = ["POSTGRES_PASSWORD", "APP_DB_PASSWORD", "DISPATCHER_TOKEN", "OBSERVER_TOKEN"]
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.writelines(f"{name}={token_urlsafe(36)}\n" for name in variables)
    print("Создан .env. Токены ролей находятся в этом файле.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="python -m peremarshrut")
    commands = parser.add_subparsers(dest="command", required=True)
    benchmark = commands.add_parser("benchmark", help="compare strategies on the fixture shift")
    benchmark.add_argument("--json", action="store_true", help="include per-order outcomes")
    benchmark.add_argument("--heuristics-only", action="store_true")
    commands.add_parser("init-env", help="generate local Compose credentials")
    commands.add_parser("up", help="generate local credentials and start Docker Compose")
    worker_command = commands.add_parser("worker", help="execute planning jobs")
    worker_command.add_argument("--once", action="store_true")
    arguments = parser.parse_args()
    if arguments.command == "benchmark":
        strategies: list[Strategy] = ["keep", "local", "global"]
        if not arguments.heuristics_only:
            strategies.append("optimize")
        result = compare(demo_shift(), demo_incidents(), strategies, optimize)
        if arguments.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("strategy  on-time  late  unserved  km      reassigned  planning ms")
            for name, run in result["runs"].items():
                print(
                    f"{name:9} {run['on_time']:7} {run['late']:5} {run['undelivered']:9} "
                    f"{run['meters'] / 1000:7.2f} {run['reassigned']:10} {run['planning_ms']:12.2f}"
                )
    elif arguments.command == "worker":
        worker(arguments.once)
    else:
        init_env()
        if arguments.command == "up":
            raise SystemExit(
                subprocess.run(
                    ["docker", "compose", "up", "--build", "-d", "--wait"], check=False
                ).returncode
            )


if __name__ == "__main__":
    main()
