from datetime import datetime, timedelta

import pytest

from dcim_import import clock

NOW = datetime(2026, 11, 30, 12, 0, 0)


def test_is_suspect():
    assert clock.is_suspect(datetime(2024, 7, 17), NOW, 90)
    assert clock.is_suspect(NOW + timedelta(days=3), NOW, 90)
    assert not clock.is_suspect(NOW - timedelta(days=10), NOW, 90)
    assert not clock.is_suspect(NOW + timedelta(hours=5), NOW, 90)


def test_parse_real_datetime():
    assert clock.parse_real_datetime("", NOW) is None
    assert clock.parse_real_datetime("maintenant", NOW) == NOW
    assert clock.parse_real_datetime("2026-11-30 11:20:00", NOW) == datetime(2026, 11, 30, 11, 20)
    assert clock.parse_real_datetime("2026-11-30 11:20", NOW) == datetime(2026, 11, 30, 11, 20)
    with pytest.raises(ValueError):
        clock.parse_real_datetime("2026-11-30", NOW)  # l'heure est obligatoire
    with pytest.raises(ValueError):
        clock.parse_real_datetime("hier", NOW)


def test_describe_delta():
    assert clock.describe_delta(timedelta(days=500, hours=2, minutes=3, seconds=4)) == "+500 j 02:03:04"
    assert clock.describe_delta(timedelta(days=-1, hours=-1)) == "-1 j 01:00:00"


def run_ask(answers):
    queue = list(answers)
    lines = []

    def ask(prompt):
        if not queue:
            raise EOFError
        return queue.pop(0)

    delta = clock.ask_delta("FILE0650.JPG", datetime(2024, 7, 17, 21, 1, 21), NOW, 90, ask, lines.append)
    return delta, lines


def test_ask_delta_confirmed():
    delta, lines = run_ask(["2026-11-30 11:20:00", "o"])
    assert delta == datetime(2026, 11, 30, 11, 20) - datetime(2024, 7, 17, 21, 1, 21)
    assert "il y a" in lines[0]


def test_ask_delta_retry_after_bad_format_and_refusal():
    delta, _ = run_ask(["n'importe quoi", "2026-11-30 11:20:00", "non", "maintenant", "oui"])
    assert delta == NOW - datetime(2024, 7, 17, 21, 1, 21)


def test_ask_delta_keep_and_eof():
    assert run_ask([""])[0] == timedelta(0)
    assert run_ask([])[0] == timedelta(0)
