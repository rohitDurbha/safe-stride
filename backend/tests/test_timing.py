from timing import Timer


class StepClock:
    def __init__(self, step):
        self.now, self.step = 0.0, step

    def __call__(self):
        self.now += self.step
        return self.now


def test_phases_are_timed_in_order_and_rounded_for_json():
    timer = Timer(clock=StepClock(0.333))
    timer.add("import modules", 1.234)
    with timer.phase("read graph"):
        pass
    with timer.phase("score streets"):
        pass

    assert [name for name, _ in timer.phases] == ["import modules", "read graph", "score streets"]
    assert timer.as_dict() == {"import modules": 1.23, "read graph": 0.33, "score streets": 0.33}
    assert round(timer.total(), 3) == 1.9
    assert round(timer.total("read graph"), 3) == 1.567


def test_a_phase_that_raises_is_still_recorded():
    timer = Timer(clock=StepClock(1.0))
    try:
        with timer.phase("read crimes"):
            raise RuntimeError("Atlas is down")
    except RuntimeError:
        pass
    assert timer.as_dict() == {"read crimes": 1.0}
