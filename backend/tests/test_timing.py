from timing import Timer, boot_ages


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


def write_proc(tmp_path, uptime, stat):
    (tmp_path / "self").mkdir()
    (tmp_path / "uptime").write_text(uptime)
    (tmp_path / "self" / "stat").write_text(stat)
    return tmp_path


def test_boot_ages_read_machine_uptime_and_process_start(tmp_path):
    # 22 fields; the command name holds a space and a parenthesis, and the
    # process started 950 ticks (9.5 s at 100 a second) after boot.
    fields = ["S"] + ["0"] * 18 + ["950", "0"]
    proc = write_proc(tmp_path, "12.25 40.00\n", "7 (python (3 x) " + " ".join(fields))
    assert boot_ages(proc, ticks_per_second=100) == {"machine up": 12.25, "process up": 2.75}


def test_boot_ages_are_empty_without_proc(tmp_path):
    assert boot_ages(tmp_path / "missing") == {}
    proc = write_proc(tmp_path, "garbage", "1 (x) S")
    assert boot_ages(proc, ticks_per_second=100) == {}


def test_boot_ages_on_this_machine_are_sane():
    ages = boot_ages()
    if ages:
        assert 0 <= ages["process up"] <= ages["machine up"]
