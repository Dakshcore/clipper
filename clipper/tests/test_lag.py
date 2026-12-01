"""The warning for a stream that stays behind live."""
from clipper.watch import lag_alarm


def test_one_slow_segment_is_not_an_alarm():
    assert not lag_alarm([30, 200, 40], 120, 3)
    assert not lag_alarm([200, 200], 120, 3)


def test_a_run_of_slow_segments_is_an_alarm():
    assert lag_alarm([10, 130, 150, 121], 120, 3)
    assert not lag_alarm([130, 150, 120], 120, 3)       # exactly at the limit is fine


def test_alarm_can_be_turned_off():
    assert not lag_alarm([500, 500, 500], 0, 3)
    assert not lag_alarm([500, 500, 500], 120, 0)
