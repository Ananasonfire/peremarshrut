import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.engine import make_url

from peremarshrut.adapters.database import Base, JobRow, SQLStore
from peremarshrut.adapters.http import create_app
from peremarshrut.application.dispatch import Conflict, Dispatch, run_job
from peremarshrut.application.scenario import demo_shift
from peremarshrut.domain.planning import greedy

DISPATCHER = "dispatcher-for-test-only-000000000000000"
OBSERVER = "observer-for-test-only-00000000000000000"
WRITE = {"Authorization": f"Bearer {DISPATCHER}"}
READ = {"Authorization": f"Bearer {OBSERVER}"}


@pytest.fixture
def sqlite_store(tmp_path):
    database = SQLStore(f"sqlite:///{(tmp_path / 'dispatch.db').as_posix()}")
    Base.metadata.create_all(database.engine)
    yield database
    database.engine.dispose()


@pytest.fixture
def postgres_store():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL tests")
    name = make_url(url).database
    if not name or not name.endswith("_test"):
        pytest.fail("PostgreSQL integration tests require a dedicated database ending in _test")
    store = SQLStore(url)
    with store.engine.begin() as connection:
        connection.execute(text("TRUNCATE plan_jobs, shift_history, shifts RESTART IDENTITY"))
    yield store
    store.engine.dispose()


def test_http_roles_row_scope_validation_and_security_headers(sqlite_store):
    with TestClient(create_app(sqlite_store, DISPATCHER, OBSERVER, ("testserver",))) as client:
        assert client.get("/api/v1/shifts").status_code == 401
        assert client.post("/api/v1/shifts/demo", headers=READ).status_code == 403
        created = client.post("/api/v1/shifts/demo", headers=WRITE)
        assert created.status_code == 201
        assert "frame-ancestors 'none'" in created.headers["Content-Security-Policy"]
        assert created.headers["Cache-Control"] == "no-store"
        assert created.headers["X-Request-ID"]
        base = f"/api/v1/shifts/{created.json()['id']}"
        assert client.get(base, headers=READ).status_code == 200
        assert client.get(f"/api/v1/shifts/{uuid4()}", headers=READ).status_code == 404
        assert client.get("/health/ready", headers={"Host": "unknown.example"}).status_code == 400
        assert client.get("/openapi.json").status_code == 404
        bad = client.post(f"{base}/clock", json={"revision": 1, "minute": "20"}, headers=WRITE)
        assert bad.status_code == 422
        assert bad.headers["Content-Type"] == "application/problem+json"
        oversized = client.post(f"{base}/clock", content='"' + "x" * 65536 + '"', headers=WRITE)
        assert oversized.status_code == 413


def test_http_import_plan_incident_and_replay(sqlite_store):
    with TestClient(create_app(sqlite_store, DISPATCHER, OBSERVER, ("testserver",))) as client:
        orders = [
            {
                "id": "A1",
                "destination": "east_n",
                "weight": 2,
                "earliest": 0,
                "latest": 50,
                "service": 2,
            }
        ]
        payload = {
            "name": "Тестовая смена",
            "orders": orders,
            "vehicles": [{"id": "V1", "capacity": 10}],
        }
        created = client.post("/api/v1/shifts", json=payload, headers=WRITE)
        assert created.status_code == 201
        base = f"/api/v1/shifts/{created.json()['id']}"
        initial = client.post(
            f"{base}/plans", json={"revision": 1, "strategy": "global"}, headers=WRITE
        )
        assert initial.status_code == 202
        assert run_job(sqlite_store, greedy)
        decision = f"{base}/plans/{initial.json()['id']}/decision"
        active = client.post(decision, json={"revision": 1, "accept": True}, headers=WRITE)
        assert active.status_code == 200 and active.json()["revision"] == 2
        assert (
            client.post(decision, json={"revision": 1, "accept": True}, headers=WRITE).json()[
                "revision"
            ]
            == 2
        )
        close = {"revision": 2, "minute": 5, "kind": "close_road", "target": "northern_bridge"}
        assert client.post(f"{base}/incidents", json=close, headers=WRITE).status_code == 200
        assert client.post(f"{base}/incidents", json=close, headers=WRITE).status_code == 409
        assert client.post(f"{base}/replay", json={}, headers=READ).status_code == 403
        report = client.post(f"{base}/replay", json={}, headers=WRITE).json()
        assert {"local", "global", "keep"} == report["runs"].keys()
        assert report["events"][0]["minute"] == 5
        journal = client.get(f"{base}/history", headers=READ).json()
        assert [row["kind"] for row in journal] == ["created", "queued", "accepted", "incident"]


@pytest.mark.postgres
def test_postgres_concurrent_enqueue_and_worker_claim_are_unique(postgres_store):
    store = postgres_store
    record = store.create(demo_shift(), "dispatcher")
    gate = Barrier(2, timeout=5)

    def enqueue():
        gate.wait()
        return store.enqueue(record.id, 1, "global", "dispatcher")

    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [executor.submit(enqueue), executor.submit(enqueue)]
        assert len({future.result(timeout=10).id for future in jobs}) == 1
    gate = Barrier(2, timeout=5)

    def claim():
        gate.wait()
        return store.claim()

    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = [executor.submit(claim), executor.submit(claim)]
        assert sum(future.result(timeout=10) is not None for future in claims) == 1


@pytest.mark.postgres
def test_postgres_blocks_outdated_plan_at_publish_and_decision(postgres_store):
    store = postgres_store
    dispatch = Dispatch(store)
    record = store.create(demo_shift(), "dispatcher")
    stale = store.enqueue(record.id, 1, "global", "dispatcher")
    claim = store.claim()
    assert claim is not None
    dispatch.move_clock(record.id, 1, 1, "dispatcher")
    assert not store.finish(claim, greedy(claim.shift), 10)
    assert next(item for item in store.jobs(record.id) if item.id == stale.id).status == "stale"
    ready = store.enqueue(record.id, 2, "global", "dispatcher")
    assert run_job(store, greedy)
    assert store.jobs(record.id)[0].status == "ready"
    dispatch.move_clock(record.id, 2, 2, "dispatcher")
    with pytest.raises(Conflict):
        dispatch.decide(record.id, ready.id, 3, True, "dispatcher")
    assert store.read(record.id).shift.routes == {}


@pytest.mark.postgres
def test_postgres_expired_lease_recovers_and_fences_old_worker(postgres_store):
    store = postgres_store
    record = store.create(demo_shift(), "dispatcher")
    job = store.enqueue(record.id, 1, "local", "dispatcher")
    old = store.claim()
    assert old is not None
    with store.session.begin() as session:
        session.execute(
            update(JobRow)
            .where(JobRow.id == job.id)
            .values(lease_until=datetime.now(UTC) - timedelta(minutes=1))
        )
    new = store.claim()
    assert new is not None and new.job.attempts == 2 and new.token != old.token
    assert not store.finish(old, greedy(old.shift), 1)
    assert store.finish(new, greedy(new.shift), 1)
    assert not store.finish(new, greedy(new.shift), 1)
    assert store.jobs(record.id)[0].status == "ready"
