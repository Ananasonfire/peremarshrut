from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    create_engine,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from peremarshrut.application.dispatch import Claim, Conflict, Job, Missing, Record
from peremarshrut.domain.models import Incident, Plan, Shift, Strategy

from .codec import pack, unpack_incident, unpack_plan, unpack_shift

MAX_ATTEMPTS = 3
MAX_INCIDENTS = 24
LEASE_SECONDS = 30
DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class ShiftRow(Base):
    __tablename__ = "shifts"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(80))
    initial: Mapped[dict[str, Any]] = mapped_column(DOCUMENT)
    state: Mapped[dict[str, Any]] = mapped_column(DOCUMENT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class HistoryRow(Base):
    __tablename__ = "shift_history"
    __table_args__ = (Index("ix_history_shift_id", "shift_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shift_id: Mapped[UUID] = mapped_column(ForeignKey("shifts.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(24))
    actor: Mapped[str] = mapped_column(String(24))
    payload: Mapped[dict[str, Any]] = mapped_column(DOCUMENT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class JobRow(Base):
    __tablename__ = "plan_jobs"
    __table_args__ = (
        UniqueConstraint("shift_id", "revision", "strategy", name="uq_job_shift_revision_strategy"),
        Index("ix_jobs_claim", "status", "created_at"),
        CheckConstraint("attempts >= 0 AND attempts <= 3", name="ck_job_attempts"),
        CheckConstraint(
            "status IN ('queued','running','ready','stale','failed')", name="ck_job_status"
        ),
        CheckConstraint("decision IN ('accepted','rejected')", name="ck_job_decision"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    shift_id: Mapped[UUID] = mapped_column(ForeignKey("shifts.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    strategy: Mapped[Strategy] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12))
    attempts: Mapped[int] = mapped_column(Integer)
    state: Mapped[dict[str, Any]] = mapped_column(DOCUMENT)
    plan: Mapped[dict[str, Any] | None] = mapped_column(DOCUMENT)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None] = mapped_column(Uuid)
    decision: Mapped[str | None] = mapped_column(String(12))
    compute_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def _record(row: ShiftRow) -> Record:
    return Record(row.id, row.revision, unpack_shift(row.state))


def _job(row: JobRow) -> Job:
    return Job(
        row.id,
        row.shift_id,
        row.revision,
        row.strategy,
        row.status,
        row.attempts,
        row.decision,
        unpack_plan(row.plan) if row.plan else None,
        row.compute_ms,
    )


class SQLStore:
    def __init__(self, url: str, *, lease_seconds: int = LEASE_SECONDS):
        self.engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
        self.session = sessionmaker(self.engine)
        self.lease_seconds = lease_seconds

    def ready(self) -> None:
        with self.session() as session:
            session.execute(select(ShiftRow.id).limit(1))

    def _now(self, session: Session) -> datetime:
        if self.engine.dialect.name == "postgresql":
            return session.execute(text("SELECT clock_timestamp()")).scalar_one()
        return datetime.now(UTC)

    def _shift(self, session: Session, shift_id: UUID, lock: bool = False) -> ShiftRow:
        statement = select(ShiftRow).where(ShiftRow.id == shift_id)
        row = session.scalar(statement.with_for_update() if lock else statement)
        if row is None:
            raise Missing("Смена не найдена.")
        return row

    @staticmethod
    def _revision(row: ShiftRow, expected: int) -> None:
        if row.revision != expected:
            raise Conflict("Смена изменилась. Обновите данные и повторите действие.")

    def _audit(
        self, session: Session, row: ShiftRow, kind: str, actor: str, payload: dict[str, Any]
    ) -> None:
        session.add(
            HistoryRow(
                shift_id=row.id,
                revision=row.revision,
                kind=kind,
                actor=actor,
                payload=payload,
                created_at=self._now(session),
            )
        )

    def create(self, shift: Shift, actor: str) -> Record:
        with self.session.begin() as session:
            state = pack(shift)
            row = ShiftRow(
                id=uuid4(),
                revision=1,
                name=shift.name,
                initial=state,
                state=state,
                created_at=self._now(session),
            )
            session.add(row)
            session.flush()
            self._audit(session, row, "created", actor, {})
            return _record(row)

    def read(self, shift_id: UUID) -> Record:
        with self.session() as session:
            return _record(self._shift(session, shift_id))

    def list_shifts(self) -> list[dict[str, Any]]:
        with self.session() as session:
            rows = session.execute(
                select(ShiftRow.id, ShiftRow.name, ShiftRow.revision)
                .order_by(ShiftRow.created_at.desc(), ShiftRow.id)
                .limit(30)
            )
            return [dict(row._mapping) for row in rows]

    def change(
        self,
        shift_id: UUID,
        revision: int,
        actor: str,
        kind: str,
        payload: dict[str, Any],
        action: Callable[[Shift], None],
    ) -> Record:
        with self.session.begin() as session:
            row = self._shift(session, shift_id, True)
            self._revision(row, revision)
            if kind == "incident":
                count = session.scalar(
                    select(func.count())
                    .select_from(HistoryRow)
                    .where(HistoryRow.shift_id == shift_id, HistoryRow.kind == "incident")
                )
                if count is not None and count >= MAX_INCIDENTS:
                    raise Conflict("Достигнут лимит событий смены.")
            shift = unpack_shift(row.state)
            action(shift)
            row.state = pack(shift)
            row.revision += 1
            self._audit(session, row, kind, actor, payload)
            return _record(row)

    def history(self, shift_id: UUID) -> list[dict[str, Any]]:
        with self.session() as session:
            self._shift(session, shift_id)
            rows = session.scalars(
                select(HistoryRow)
                .where(HistoryRow.shift_id == shift_id)
                .order_by(HistoryRow.id.desc())
                .limit(100)
            )
            return [
                {
                    "revision": row.revision,
                    "kind": row.kind,
                    "actor": row.actor,
                    "data": row.payload,
                    "at": row.created_at,
                }
                for row in reversed(list(rows))
            ]

    def replay_input(self, shift_id: UUID) -> tuple[Shift, list[Incident]]:
        with self.session.begin() as session:
            shift = self._shift(session, shift_id)
            rows = session.scalars(
                select(HistoryRow.payload)
                .where(
                    HistoryRow.shift_id == shift_id,
                    HistoryRow.kind == "incident",
                    HistoryRow.revision <= shift.revision,
                )
                .order_by(HistoryRow.id)
            )
            return unpack_shift(shift.initial), [unpack_incident(payload) for payload in rows]

    def enqueue(self, shift_id: UUID, revision: int, strategy: Strategy, actor: str) -> Job:
        with self.session.begin() as session:
            shift = self._shift(session, shift_id, True)
            self._revision(shift, revision)
            existing = session.scalar(
                select(JobRow).where(
                    JobRow.shift_id == shift_id,
                    JobRow.revision == revision,
                    JobRow.strategy == strategy,
                )
            )
            if existing is not None:
                return _job(existing)
            pending = session.scalar(
                select(func.count())
                .select_from(JobRow)
                .where(JobRow.shift_id == shift_id, JobRow.status.in_(["queued", "running"]))
            )
            if pending is not None and pending >= 4:
                raise Conflict("Очередь расчётов смены заполнена.")
            job = JobRow(
                id=uuid4(),
                shift_id=shift_id,
                revision=revision,
                strategy=strategy,
                status="queued",
                attempts=0,
                state=shift.state,
                created_at=self._now(session),
            )
            session.add(job)
            self._audit(
                session, shift, "queued", actor, {"strategy": strategy, "job_id": str(job.id)}
            )
            return _job(job)

    def jobs(self, shift_id: UUID) -> list[Job]:
        with self.session() as session:
            self._shift(session, shift_id)
            return [
                _job(row)
                for row in session.scalars(
                    select(JobRow)
                    .where(JobRow.shift_id == shift_id)
                    .order_by(JobRow.created_at.desc(), JobRow.id)
                    .limit(20)
                )
            ]

    def decide(
        self,
        shift_id: UUID,
        job_id: UUID,
        revision: int,
        accept: bool,
        actor: str,
        apply: Callable[[Shift, Plan], None],
    ) -> Record:
        with self.session.begin() as session:
            shift = self._shift(session, shift_id, True)
            job = session.scalar(
                select(JobRow)
                .where(JobRow.id == job_id, JobRow.shift_id == shift_id)
                .with_for_update()
            )
            if job is None:
                raise Missing("Расчёт не найден.")
            decision = "accepted" if accept else "rejected"
            if job.decision == decision:
                return _record(shift)
            self._revision(shift, revision)
            if job.status != "ready" or job.decision or job.plan is None:
                raise Conflict("Предложение уже обработано или ещё не готово.")
            if accept:
                self._revision(shift, job.revision)
                current = unpack_shift(shift.state)
                apply(current, unpack_plan(job.plan))
                shift.state = pack(current)
                shift.revision += 1
            job.decision = decision
            self._audit(
                session, shift, decision, actor, {"job_id": str(job_id), "strategy": job.strategy}
            )
            return _record(shift)

    def claim(self) -> Claim | None:
        with self.session.begin() as session:
            now = self._now(session)
            rows = session.scalars(
                select(JobRow)
                .where(
                    or_(
                        JobRow.status == "queued",
                        (JobRow.status == "running") & (JobRow.lease_until <= now),
                    )
                )
                .order_by(JobRow.created_at, JobRow.id)
                .limit(8)
                .with_for_update(skip_locked=True)
            )
            for row in rows:
                if row.attempts >= MAX_ATTEMPTS:
                    row.status, row.lease_until, row.lease_token = "failed", None, None
                    continue
                row.status = "running"
                row.attempts += 1
                row.lease_token = uuid4()
                row.lease_until = now + timedelta(seconds=self.lease_seconds)
                return Claim(_job(row), unpack_shift(row.state), row.lease_token)
        return None

    def finish(self, claim: Claim, plan: Plan | None, compute_ms: int) -> bool:
        with self.session.begin() as session:
            shift = self._shift(session, claim.job.shift_id, True)
            row = session.scalar(
                select(JobRow)
                .where(
                    JobRow.id == claim.job.id,
                    JobRow.status == "running",
                    JobRow.lease_token == claim.token,
                    JobRow.lease_until > self._now(session),
                )
                .with_for_update()
            )
            if row is None:
                return False
            if row.revision != shift.revision:
                row.status = "stale"
            elif plan is not None:
                row.status = "ready"
                row.plan = pack(plan)
            else:
                row.status = "queued" if row.attempts < MAX_ATTEMPTS else "failed"
            row.compute_ms = compute_ms
            row.lease_token, row.lease_until = None, None
            return row.status == "ready"
