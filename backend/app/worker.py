"""Process queued jobs one at a time in a background thread."""

import logging
import time
from threading import Event, Thread

from psycopg.types.json import Jsonb

from app.llm.groq import RateLimitError

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 4


def reset_stale_jobs(pool):
    with pool.connection() as connection:
        connection.execute("update jobs set status = 'queued', updated_at = now() where status = 'running'")


def claim_job(pool):
    with pool.connection() as connection:
        return connection.execute(
            """
            update jobs set status = 'running', attempts = attempts + 1, updated_at = now()
            where id = (
              select id from jobs where status = 'queued' and run_after <= now()
              order by created_at for update skip locked limit 1
            )
            returning id, kind, input, attempts
            """
        ).fetchone()


def finish_job(pool, job, result, latency_ms):
    with pool.connection() as connection:
        connection.execute(
            "insert into triage_runs (job_id, result, latency_ms) values (%s, %s, %s)",
            (job["id"], Jsonb(result), latency_ms),
        )
        connection.execute("update jobs set status = 'done', error = null, updated_at = now() where id = %s", (job["id"],))


def retry_job(pool, job, delay_seconds, error, count_attempt=True):
    with pool.connection() as connection:
        if not count_attempt or job["attempts"] < MAX_ATTEMPTS:
            connection.execute(
                """
                update jobs set status = 'queued', error = %s, updated_at = now(),
                  attempts = attempts - %s, run_after = now() + make_interval(secs => %s)
                where id = %s
                """,
                (error, 0 if count_attempt else 1, delay_seconds, job["id"]),
            )
        else:
            connection.execute(
                "update jobs set status = 'failed', error = %s, updated_at = now() where id = %s",
                (error, job["id"]),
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
    except Exception as error:
        log.exception("Job %s failed", job["id"])
        retry_job(pool, job, 5 * 2 ** job["attempts"], f"{type(error).__name__}: {error}")
    else:
        finish_job(pool, job, result, int((time.monotonic() - started) * 1000))
    return True


class Worker:
    def __init__(self, pool, process, poll_seconds=1.0):
        self.pool = pool
        self.process = process
        self.poll_seconds = poll_seconds
        self.stopping = Event()
        self.thread = Thread(target=self.loop, name="triage-worker", daemon=True)

    def start(self):
        reset_stale_jobs(self.pool)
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
