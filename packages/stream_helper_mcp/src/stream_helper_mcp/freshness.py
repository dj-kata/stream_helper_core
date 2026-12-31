"""Bounded, conservative wall/monotonic observation guard for synthetic and Live views."""
from dataclasses import dataclass
import time
from typing import Callable, Literal

TTL_MS = {"iidx": 5000, "sdvx": 1000}
# Tolerance only detects clock discontinuity; it never contributes to TTL.
CLOCK_TOLERANCE_MS = 20
MAX_TIMESTAMP_MS = 253402300799999
MAX_REJECTED = 2048

@dataclass(frozen=True)
class Sample:
    wall_ms: int
    mono_ns: int
    # Bracket of wall sampling; a long preemption makes the pair unsuitable.
    uncertainty_ns: int = 0

def system_clock() -> Sample:
    before = time.monotonic_ns()
    wall = time.time_ns() // 1_000_000
    after = time.monotonic_ns()
    return Sample(wall, after, after-before)

@dataclass(frozen=True)
class Fresh:
    state: Literal["valid", "expired", "unavailable", "timestamp_invalid"]
    age_ms: int | None = None
    valid_for_ms: int | None = None

@dataclass(frozen=True)
class Observation:
    context: tuple[str, str, str, str]  # game/session/generation/play
    observed_ms: int | None

class FreshnessGuard:
    """One bounded entry per game; never treat arrival/heartbeat as new evidence."""
    def __init__(self, clock: Callable[[], Sample] = system_clock):
        self.clock = clock
        self._last: dict[str, tuple[Observation, Sample, int, bool]] = {}
        self._watermark: dict[str, int] = {}
        self._rejected: dict[str, set[int]] = {}
        self._last_clock: dict[str, Sample] = {}
        self._saturated: set[str] = set()

    @staticmethod
    def valid_sample(s: Sample) -> bool:
        return (type(s.wall_ms) is int and 0 <= s.wall_ms <= MAX_TIMESTAMP_MS
                and type(s.mono_ns) is int and s.mono_ns >= 0
                and type(s.uncertainty_ns) is int and 0 <= s.uncertainty_ns <= CLOCK_TOLERANCE_MS*1_000_000)

    def invalidate(self, game: str) -> None:
        if game in self._last:
            o, s, deadline, _ = self._last[game]
            self._last[game] = (o, s, deadline, True)

    def _reject_observation(self, obs: Observation) -> None:
        # An unauthentic future timestamp must not advance the watermark,
        # nor become valid later just because the wall clock catches up.
        if type(obs.observed_ms) is not int:
            return
        game = obs.context[0]
        rejected = self._rejected.setdefault(game, set())
        if len(rejected) >= MAX_REJECTED:
            self._saturated.add(game)
        else:
            rejected.add(obs.observed_ms)

    def _sample_continuous(self, game: str, now: Sample) -> bool:
        if not self.valid_sample(now):
            return False
        previous = self._last_clock.get(game)
        self._last_clock[game] = now
        return previous is None or self._continuous(previous, now)

    def reject_ineligible(self, obs: Observation) -> None:
        self.invalidate(obs.context[0])
        self._reject_observation(obs)

    def receive(self, obs: Observation, *, eligible: bool = True, sample: Sample | None = None) -> Fresh:
        game = obs.context[0]
        ttl = TTL_MS[game]
        # Anchor at original play reception, not after other topics/close.
        now = self.clock() if sample is None else sample
        old = self._last.get(game)
        timestamp = obs.observed_ms
        continuous = self._sample_continuous(game, now)
        if not eligible:
            self.reject_ineligible(obs)
            return Fresh("unavailable")
        if game in self._saturated or (type(timestamp) is int and timestamp in self._rejected.get(game, ())):
            self.invalidate(game)
            return Fresh("timestamp_invalid")
        if (not continuous or type(timestamp) is not int
                or not 0 <= timestamp <= MAX_TIMESTAMP_MS or timestamp > now.wall_ms):
            self.invalidate(game)
            self._reject_observation(obs)
            return Fresh("timestamp_invalid")
        if old and old[0] == obs:
            # Repeated snapshot/heartbeat cannot re-anchor the deadline.
            return self.evaluate(obs)
        # Old evidence, including an equal timestamp on another session/play,
        # can never revive a previous observation. Fresh monotonic evidence is
        # required even if the application reuses the score or play ID.
        if timestamp <= self._watermark.get(game, -1):
            self.invalidate(game)
            return Fresh("timestamp_invalid")
        self._watermark[game] = timestamp
        if old and not self._continuous(old[1], now):
            self._last[game] = (obs, now, now.mono_ns, True)
            return Fresh("timestamp_invalid")
        age = now.wall_ms-timestamp
        deadline = now.mono_ns + (ttl-age)*1_000_000 - now.uncertainty_ns
        blocked = age >= ttl or deadline <= now.mono_ns
        self._last[game] = (obs, now, deadline, blocked)
        return Fresh("expired", min(age,2**31-1), 0) if blocked else self.evaluate(obs)

    @classmethod
    def _continuous(cls, start: Sample, now: Sample) -> bool:
        if not cls.valid_sample(start) or not cls.valid_sample(now):
            return False
        wall = now.wall_ms-start.wall_ms
        elapsed = now.mono_ns-start.mono_ns
        return (wall >= 0 and elapsed >= 0
                and abs(wall*1_000_000-elapsed) <= CLOCK_TOLERANCE_MS*1_000_000)

    def evaluate(self, obs: Observation, *, eligible: bool = True, sample: Sample | None = None) -> Fresh:
        game = obs.context[0]
        old = self._last.get(game)
        if not eligible:
            self.reject_ineligible(obs)
            return Fresh("unavailable")
        if old is None or obs != old[0]:
            return Fresh("unavailable")
        _, start, deadline, blocked = old
        now = self.clock() if sample is None else sample
        if not self._sample_continuous(game, now) or not self._continuous(start, now):
            self.invalidate(game)
            return Fresh("timestamp_invalid")
        assert obs.observed_ms is not None
        age = now.wall_ms-obs.observed_ms
        ttl = TTL_MS[game]
        if age < 0:
            self.invalidate(game)
            return Fresh("timestamp_invalid")
        # Compare the exact monotonic deadline first; a positive sub-ms
        # remainder is still valid. Wall age is a separate strict boundary.
        remaining_ns = deadline-now.mono_ns
        if blocked or age >= ttl or remaining_ns <= 0:
            self.invalidate(game)
            return Fresh("expired", min(age,2**31-1), 0)
        # Only the response's display duration is rounded down. A valid
        # observation with valid_for_ms=0 has less than 1 ms remaining;
        # rounding never contributes to the expiry decision.
        remaining = min(ttl-age, remaining_ns//1_000_000)
        return Fresh("valid", age, remaining)
