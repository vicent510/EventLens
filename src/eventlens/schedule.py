"""Chronological split of a dataset into warm-up, fit, validation, test and stability periods.

Every boundary is aligned to the 300-second scoring window. The LANL profile uses the fixed
calendar documented in ``docs/evaluation.md``; other datasets derive proportional cut points
from the observed authentication range.
"""
from dataclasses import dataclass

WINDOW = 300
DAY = 86400


@dataclass(frozen=True)
class Schedule:
    origin: int
    fit_start: int
    validation_start: int
    test_start: int
    test_end: int | None
    default_lanl: bool = False
    fusion_start: int | None = None
    fusion_second: int | None = None

    def model_cuts(self):
        if self.fusion_start is not None:
            cuts = [self.fusion_start]
            if self.fusion_second is not None:
                cuts.append(self.fusion_second)
            return (*cuts, self.validation_start)
        windows = (self.validation_start - self.fit_start) // WINDOW
        if windows < 3:
            return (self.validation_start,)
        if self.default_lanl:
            return (self.origin + 8 * DAY, self.origin + 11 * DAY, self.validation_start)
        return (self.fit_start + max(1, windows // 2) * WINDOW,
                self.fit_start + max(2, 3 * windows // 4) * WINDOW,
                self.validation_start) if windows >= 5 else (
                    self.fit_start + WINDOW, self.validation_start,
                )

    def phase(self, time):
        if time < self.fit_start:
            return "warmup"
        if time < self.validation_start:
            return "fit"
        if time < self.test_start:
            return "validation"
        if self.test_end is not None and time >= self.test_end:
            return "stability"
        return "test"


def make_schedule(first, last, profile, interval=None):
    if interval is not None:
        first, stop = interval
        last = stop - 1
    elif profile == "lanl":
        return Schedule(1, 1 + DAY, 1 + 14 * DAY, 1 + 26 * DAY, 1 + 30 * DAY, True)
    windows = (last - first) // WINDOW + 1
    if windows < 4:
        return Schedule(first, first, first, first, None)
    fit = max(1, windows // 10)
    validation = max(fit + 1, (windows * 70) // 100)
    test = min(windows - 1, max(validation + 1, (windows * 85) // 100))
    return Schedule(first, first + fit * WINDOW, first + validation * WINDOW,
                    first + test * WINDOW, None)
