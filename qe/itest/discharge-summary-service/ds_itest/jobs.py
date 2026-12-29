"""Makes jobs in any state through the real logins, and names the ways in which the database refuses.

Everything is plain SQL: these tests check the schema, not the repository (T-212).

Implements: T-234
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest

from ds_itest.database import Database

API, WORKER, RESTORE = "ds_api", "ds_worker", "ds_restore"
STATES = (
    "queued", "drafting", "draft ready", "approved", "filing", "filing failed", "failed", "filed by hand",
    "not needed", "closed", "filed", "rejected", "expired", "cancelled",
)  # fmt: skip
APPROVED_ONCE = {"approved", "filing", "filing failed", "filed", "filed by hand", "not needed", "closed"}
SETTLED = {"filed by hand", "not needed", "closed"}
FINISHED = {"filed", "filed by hand", "not needed", "closed", "rejected", "expired", "cancelled", "failed"}
REASON = {"failed": "text lost", "filing failed": "ehr unavailable"}

Statement = tuple[str, Sequence[object]]


@dataclass(frozen=True)
class NewJob:
    job_id: str
    encounter_id: str
    filing_key: str


def new_job(encounter_id: str | None = None) -> NewJob:
    token = secrets.token_hex(16)
    return NewJob(f"job_{token}", encounter_id or f"SYN-{token}", f"fil_{secrets.token_hex(16)}")


@contextmanager
def refused(database: Database, rule: str) -> Iterator[None]:
    """The rule itself must refuse, not just any error."""
    with pytest.raises(database.psycopg.Error) as caught:
        yield
    assert (caught.value.diag.sqlstate, caught.value.diag.message_primary) == ("DS001", rule)  # noqa: S101


@contextmanager
def not_permitted(database: Database) -> Iterator[None]:
    with pytest.raises(database.psycopg.Error) as caught:
        yield
    assert caught.value.diag.sqlstate == "42501"  # noqa: S101


class Jobs:
    def __init__(self, database: Database) -> None:
        self.database = database

    def run(self, role: str, *statements: Statement) -> list[int]:
        """All statements in one transaction as ``role``; the number of rows of each."""
        with self.database.connect(role) as conn, conn.transaction():
            return [conn.execute(sql, params).rowcount for sql, params in statements]

    def value(self, job: NewJob, column: str) -> Any:
        return self.database.admin(f"SELECT {column} FROM ds.jobs WHERE job_id = %s", (job.job_id,))[0][0]  # noqa: S608

    def age(self, job: NewJob, interval: str) -> None:
        """Move all times of a job back. Triggers are off for this one session of the administrator."""
        with self.database.connect() as conn, conn.transaction():
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute(
                "UPDATE ds.jobs SET created_at = created_at - %(by)s::interval, "
                "first_failed_at = first_failed_at - %(by)s::interval, finished_at = finished_at - %(by)s::interval, "
                "last_lift_at = last_lift_at - %(by)s::interval WHERE job_id = %(job)s",
                {"by": interval, "job": job.job_id},
            )

    # --- Statements

    def insert(self, job: NewJob, state: str = "queued") -> Statement:
        return (
            "INSERT INTO ds.jobs (job_id, encounter_id, requester_id, filing_key, state) "
            "VALUES (%s, %s, 'clinician-1', %s, %s)",
            (job.job_id, job.encounter_id, job.filing_key, state),
        )

    def restored(self, job: NewJob, state: str, first_failed: str = "40 days", finished: str = "5 days") -> Statement:
        """A job that the backup lacks, with its archived times (given as time ago)."""
        return (
            "INSERT INTO ds.jobs (job_id, encounter_id, requester_id, filing_key, state, exact_reason, created_at, "
            "first_failed_at, finished_at) VALUES (%s, %s, 'clinician-1', %s, %s, %s, now() - interval '500 days', "
            "date_trunc('day', now()) - %s::interval, date_trunc('day', now()) - %s::interval)",
            (
                job.job_id,
                job.encounter_id,
                job.filing_key,
                state,
                REASON.get(state),
                first_failed if state in APPROVED_ONCE else None,
                finished if state in FINISHED else None,
            ),
        )

    def move(self, job: NewJob, to: str, reason: str | None = None) -> Statement:
        return (
            "UPDATE ds.jobs SET state = %s, exact_reason = %s WHERE job_id = %s",
            (to, reason or REASON.get(to), job.job_id),
        )

    def restore_move(self, job: NewJob, to: str, first_failed: str = "40 days", finished: str = "5 days") -> Statement:
        """With archived times. They count from the start of the day, so two statements give the same time."""
        return (
            "UPDATE ds.jobs SET state = %s, exact_reason = %s, "
            "first_failed_at = date_trunc('day', now()) - %s::interval, "
            "finished_at = date_trunc('day', now()) - %s::interval WHERE job_id = %s",
            (
                to,
                REASON.get(to),
                first_failed if to in APPROVED_ONCE else None,
                finished if to in FINISHED else None,
                job.job_id,
            ),
        )

    def version(self, job: NewJob, number: int = 1, content_hash: str = "sha256:v1") -> Statement:
        return (
            "INSERT INTO ds.summary_versions (job_id, version, content, content_hash) VALUES (%s, %s, %s, %s)",
            (job.job_id, number, json.dumps({"text": "Invented text."}), content_hash),
        )

    def approval(self, job: NewJob, version: int = 1, content_hash: str = "sha256:v1") -> Statement:
        return (
            "INSERT INTO ds.approvals (job_id, encounter_id, filing_key, version, content_hash, approver_id, "
            "approved_at, flags, changes, random_value, record_hash) "
            "VALUES (%s, %s, %s, %s, %s, 'clinician-1', now(), '[]', '[]', %s, 'sha256:record')",
            (job.job_id, job.encounter_id, job.filing_key, version, content_hash, secrets.token_bytes(32)),
        )

    def filing(self, job: NewJob) -> Statement:
        return "INSERT INTO ds.filings (job_id, send_until) VALUES (%s, now() + interval '1 day')", (job.job_id,)

    def attempt(self, job: NewJob) -> Statement:
        return "INSERT INTO ds.filing_attempts (job_id, attempt) VALUES (%s, 1)", (job.job_id,)

    def settlement(self, job: NewJob, choice: str, decided: str | None = None) -> Statement:
        """``decided`` is time ago, for a restore. Everyone else gets now from the database."""
        return (
            "INSERT INTO ds.settlements (job_id, choice, decided_by, reason, search_result, decided_at) "
            "VALUES (%s, %s, %s, 'other', 'no_copy', date_trunc('day', now()) - %s::interval)",
            (job.job_id, choice, None if choice == "closed" else "clinician-1", decided),
        )

    def hold(self, job: NewJob, hold_id: str) -> Statement:
        return (
            "INSERT INTO ds.legal_holds (hold_id, job_id, reason, placed_by, placed_at) "
            "VALUES (%s, %s, 'audit', 'reviewer-1', now())",
            (hold_id, job.job_id),
        )

    def lift(self, hold_id: str) -> Statement:
        return (
            "UPDATE ds.legal_holds SET lift_reason = 'other', lifted_by = 'reviewer-1' WHERE hold_id = %s",
            (hold_id,),
        )

    def set_time(self, job: NewJob, column: str) -> Statement:
        return f"UPDATE ds.jobs SET {column} = now() WHERE job_id = %s", (job.job_id,)  # noqa: S608

    def clear(self, job: NewJob, column: str) -> Statement:
        return f"UPDATE ds.jobs SET {column} = NULL WHERE job_id = %s", (job.job_id,)  # noqa: S608

    def delete_content(self, job: NewJob) -> Statement:
        return "SELECT ds.delete_content(%s)", (job.job_id,)

    # --- Jobs in a state

    def place_hold(self, job: NewJob) -> str:
        hold_id = f"hold_{secrets.token_hex(16)}"
        self.run(API, self.hold(job, hold_id))
        return hold_id

    def approve(self, job: NewJob) -> None:
        self.run(API, self.approval(job), self.filing(job), self.move(job, "approved"))

    def reach(self, state: str) -> NewJob:
        """A new job in ``state``, taken there by the logins that do it in normal running."""
        job = new_job()
        self.run(API, self.insert(job))
        if state == "queued":
            return job
        if state in {"cancelled", "failed"}:
            self.run(API, self.move(job, state))
            return job
        self.run(WORKER, self.move(job, "drafting"))
        if state == "drafting":
            return job
        self.run(WORKER, self.version(job), self.move(job, "draft ready"))
        if state == "draft ready":
            return job
        if state in {"rejected", "expired"}:
            self.run(API, self.move(job, state))
            return job
        self.approve(job)
        if state == "approved":
            return job
        self.run(WORKER, self.move(job, "filing"))
        if state == "filing":
            return job
        self.run(WORKER, self.move(job, "filed" if state == "filed" else "filing failed"))
        if state == "closed":
            self.age(job, "30 days")
        if state in SETTLED:
            login = WORKER if state == "closed" else API
            self.run(login, self.settlement(job, state), self.move(job, state))
        return job
