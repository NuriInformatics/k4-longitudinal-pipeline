import time
from collections.abc import Callable

from app.database import pipeline as pipeline_repo
from app.database.connection import connect


class GitHubCooldown:
    def __init__(self, progress: Callable[..., None] | None = None):
        self._progress = progress

    def report(self, state: str, **fields) -> None:
        if self._progress is not None:
            self._progress(state=state, **fields)

    # Recheck after sleeping because another worker may extend the deadline.
    def wait(self, max_wait: float) -> bool:
        deadline = time.monotonic() + max_wait
        with connect(autocommit=True) as db:
            while (delay := pipeline_repo.github_cooldown(db)) > 0:
                if delay > deadline - time.monotonic():
                    return False
                self.report("github_cooldown", wait_seconds=round(delay, 1))
                time.sleep(delay)
        return True

    def extend(self, seconds: float) -> None:
        with connect(autocommit=True) as db:
            pipeline_repo.extend_github_cooldown(db, seconds)
