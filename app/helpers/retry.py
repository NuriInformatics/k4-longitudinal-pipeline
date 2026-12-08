from time import monotonic, sleep


class RetryBudgetExhausted(RuntimeError):
    pass


class RetryWindow:
    def __init__(self, seconds: int | None):
        self.seconds = seconds
        self.deadline: float | None = None
        self.last_error = ""

    def remaining(self) -> float | None:
        if self.deadline is None:
            return None
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise self.exhausted()
        return remaining

    def exhausted(self) -> RetryBudgetExhausted:
        return RetryBudgetExhausted(
            f"Retry budget of {self.seconds}s exhausted: {self.last_error}"
        )

    def fail(self, reason: str) -> None:
        if self.seconds is not None and self.deadline is None:
            self.deadline = monotonic() + self.seconds
        self.last_error = reason

    def pause(self, delay: float) -> None:
        remaining = self.remaining()
        if remaining is not None and delay >= remaining:
            raise self.exhausted()
        sleep(delay)

    def recovered(self, progress) -> None:
        if self.deadline is not None:
            if progress is not None:
                progress("retry_recovered", retry_deadline=None)
            self.deadline = None
