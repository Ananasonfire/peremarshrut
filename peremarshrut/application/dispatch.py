from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from peremarshrut.domain.models import Incident, Plan, RuleViolation, Shift, Strategy
from peremarshrut.domain.planning import validate_plan
from peremarshrut.domain.simulation import advance, apply_incident

from .scenario import Solver, calculate, compare


class Missing(LookupError):
    pass


class Conflict(RuleViolation):
    pass


@dataclass
class Record:
    id: UUID
    revision: int
    shift: Shift


@dataclass
class Job:
    id: UUID
    shift_id: UUID
    revision: int
    strategy: Strategy
    status: str
    attempts: int
    decision: str | None = None
    plan: Plan | None = None
    compute_ms: int | None = None


@dataclass
class Claim:
    job: Job
    shift: Shift
    token: UUID


class Store(Protocol):
    def create(self, shift: Shift, actor: str) -> Record: ...
    def read(self, shift_id: UUID) -> Record: ...
    def list_shifts(self) -> list[dict[str, Any]]: ...
    def change(
        self,
        shift_id: UUID,
        revision: int,
        actor: str,
        kind: str,
        payload: dict[str, Any],
        action: Callable[[Shift], None],
    ) -> Record: ...
    def history(self, shift_id: UUID) -> list[dict[str, Any]]: ...
    def replay_input(self, shift_id: UUID) -> tuple[Shift, list[Incident]]: ...
    def enqueue(self, shift_id: UUID, revision: int, strategy: Strategy, actor: str) -> Job: ...
    def jobs(self, shift_id: UUID) -> list[Job]: ...
    def decide(
        self,
        shift_id: UUID,
        job_id: UUID,
        revision: int,
        accept: bool,
        actor: str,
        apply: Callable[[Shift, Plan], None],
    ) -> Record: ...
    def claim(self) -> Claim | None: ...
    def finish(self, claim: Claim, plan: Plan | None, compute_ms: int) -> bool: ...


class Dispatch:
    def __init__(self, store: Store):
        self.store = store

    def create(self, shift: Shift, actor: str) -> Record:
        if shift.routes:
            raise RuleViolation("Новая смена должна начинаться без назначений.")
        return self.store.create(shift, actor)

    def move_clock(self, shift_id: UUID, revision: int, minute: int, actor: str) -> Record:
        def action(shift: Shift) -> None:
            if minute <= shift.minute:
                raise RuleViolation("Укажите время позже текущего.")
            advance(shift, minute)

        return self.store.change(shift_id, revision, actor, "advance", {"minute": minute}, action)

    def incident(self, shift_id: UUID, revision: int, incident: Incident, actor: str) -> Record:
        from dataclasses import asdict

        return self.store.change(
            shift_id,
            revision,
            actor,
            "incident",
            asdict(incident),
            lambda shift: apply_incident(shift, incident),
        )

    def decide(
        self, shift_id: UUID, job_id: UUID, revision: int, accept: bool, actor: str
    ) -> Record:
        def apply(shift: Shift, plan: Plan) -> None:
            shift.routes = validate_plan(shift, plan.routes).routes

        return self.store.decide(shift_id, job_id, revision, accept, actor, apply)

    def replay(self, shift_id: UUID) -> dict[str, Any]:
        shift, incidents = self.store.replay_input(shift_id)
        return compare(shift, incidents, ["keep", "local", "global"])


def run_job(store: Store, solver: Solver) -> bool:
    import logging
    from time import perf_counter

    claim = store.claim()
    if claim is None:
        return False
    started = perf_counter()
    try:
        plan = calculate(claim.shift, claim.job.strategy, solver)
    except Exception:
        logging.getLogger(__name__).exception("Planning job failed job=%s", claim.job.id)
        plan = None
    store.finish(claim, plan, round((perf_counter() - started) * 1000))
    return True
