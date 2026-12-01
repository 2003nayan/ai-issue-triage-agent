"""Process queued jobs one at a time in a background thread."""

import logging
import time
from threading import Event, Thread

from psycopg.types.json import Jsonb

from app.llm.groq import RateLimitError

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 4
# A running job untouched for this long is assumed abandoned by a crashed or stopped worker.
LEASE_SECONDS = 600
OWNED = "id = %s and status = 'running' and attempts = %s"


class JobFailed(Exception):
    """A failure that retrying cannot fix. The message is shown to the person who queued the job."""


def update_progress(pool, job, progress):
    """Record progress and renew the lease so long jobs are not reclaimed."""
    with pool.connection() as connection:
        connection.execute(
            f"update jobs set progress = %s, updated_at = now() where {OWNED}",
            (Jsonb(progress), job["id"], job["attempts"]),
        )


def fail_job(pool, job, message):
    with pool.connection() as connection:
        connection.execute(
            f"""
            update jobs set status = 'failed', error = %s, updated_at = now(),
              progress = coalesce(progress, '{{}}'::jsonb) || jsonb_build_object('error', %s::text)
            where {OWNED}
            """,
            (message, message, job["id"], job["attempts"]),
        )


def claim_job(pool):
    with pool.connection() as connection:
        return connection.execute(
            """
            update jobs set status = 'running', attempts = attempts + 1, updated_at = now()
            where id = (
              select id from jobs
              where (status = 'queued' and run_after <= now())
                 or (status = 'running' and updated_at < now() - make_interval(secs => %s))
              order by created_at for update skip locked limit 1
            )
            returning id, kind, input, attempts
            """,
            (LEASE_SECONDS,),
        ).fetchone()


def finish_job(pool, job, result, latency_ms):
    """Save the result unless another worker has since reclaimed the job."""
    with pool.connection() as connection:
        owned = connection.execute(
            f"update jobs set status = 'done', error = null, updated_at = now() where {OWNED} returning id",
            (job["id"], job["attempts"]),
        ).fetchone()
        if owned:
            connection.execute(
                "insert into triage_runs (job_id, result, latency_ms) values (%s, %s, %s)",
                (job["id"], Jsonb(result), latency_ms),
            )
        return owned is not None


def retry_job(pool, job, delay_seconds, error, count_attempt=True):
    with pool.connection() as connection:
        if not count_attempt or job["attempts"] < MAX_ATTEMPTS:
            connection.execute(
                """
                update jobs set status = 'queued', error = %s, updated_at = now(),
                  attempts = attempts - %s, run_after = now() + make_interval(secs => %s)
                where {OWNED}
                """.format(OWNED=OWNED),
                (error, 0 if count_attempt else 1, delay_seconds, job["id"], job["attempts"]),
            )
        else:
            connection.execute(
                f"update jobs set status = 'failed', error = %s, updated_at = now() where {OWNED}",
                (error, job["id"], job["attempts"]),
            )


def run_once(pool, process):
    job = claim_job(pool)
    if job is None:
        return False
    started = time.monotonic()
    try:
        result = process(job)
    except RateLimitError as error:
        retry_job(pool, job, error.retry_after, str(error), count_attempt=False)
    except JobFailed as error:
        fail_job(pool, job, str(error))
    except Exception as error:
        log.exception("Job %s failed", job["id"])
        retry_job(pool, job, 5 * 2 ** job["attempts"], f"{type(error).__name__}: {error}")
    else:
        try:
            finish_job(pool, job, result, int((time.monotonic() - started) * 1000))
        except Exception as error:
            log.exception("Saving job %s failed", job["id"])
            retry_job(pool, job, 5 * 2 ** job["attempts"], f"{type(error).__name__}: {error}")
    return True


class Worker:
    def __init__(self, pool, process, poll_seconds=1.0):
        self.pool = pool
        self.process = process
        self.poll_seconds = poll_seconds
        self.stopping = Event()
        self.thread = Thread(target=self.loop, name="triage-worker", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.thread.join(timeout=10)

    def loop(self):
        while not self.stopping.is_set():
            try:
                if not run_once(self.pool, self.process):
                    self.stopping.wait(self.poll_seconds)
            except Exception:
                log.exception("Worker loop error")
                self.stopping.wait(self.poll_seconds * 5)
