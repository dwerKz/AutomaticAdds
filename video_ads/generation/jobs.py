"""Generation runs in its own thread, so a click or a page refresh does not stop work that is being paid for."""
from __future__ import annotations

import threading


class Job:
    def __init__(self, stage: str, context: dict):
        self.stage = stage
        self.context = context  # package, product, media, campaign: what the run was started with
        self.status: dict[str, str] = {}  # item id -> what is happening to it
        self.result = None
        self.error: BaseException | None = None
        self.done = threading.Event()

    def report(self, item_id: str, state: str) -> None:
        self.status[item_id] = state


_jobs: dict[str, Job] = {}
_lock = threading.Lock()


def start(owner: str, work, stage: str, context: dict) -> Job:
    """Run `work(report)` in the background; one job per user at a time."""
    with _lock:
        if owner in _jobs:
            raise RuntimeError("O generare ruleaza deja.")
        job = _jobs[owner] = Job(stage, context)

    def run():
        try:
            job.result = work(job.report)
        except BaseException as e:  # handed to the page, which shows it
            job.error = e
        finally:
            job.done.set()

    threading.Thread(target=run, daemon=True, name=f"generate-{owner}").start()
    return job


def get(owner: str) -> Job | None:
    return _jobs.get(owner)


def discard(owner: str) -> None:
    _jobs.pop(owner, None)
