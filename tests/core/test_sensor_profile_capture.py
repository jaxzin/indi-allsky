"""Planning the darks for a sensor profile: the gain switch, the sets and the night sky."""

import numpy as np
import pytest

from indi_allsky.sensor_profile_capture import capture_plan, dark_sky_level, find_gain_switch, read_noise, scan_gains


# Noise of 1 second darks of a ZWO ASI676MC, whose amplifier switches at gain 180
GAINS = (0, 100, 130.8, 150, 170, 175, 178, 179, 180, 181, 190, 200, 210, 250, 300)
NOISE = (22.7, 44.3, 57.7, 70.9, 87.4, 92.8, 94.1, 94.1, 51.0, 51.1, 55.0, 63.6, 68.4, 111.0, 184.2)


def measured_noise(gain):
    side = slice(0, 8) if gain < 180 else slice(8, None)
    return float(np.exp(np.interp(gain, GAINS[side], np.log(NOISE[side]))))


def counted(noise):
    asked = []

    def ask(gain):
        asked.append(gain)
        return noise(gain)
    return ask, asked


def test_read_noise_ignores_the_pattern_and_the_odd_pixel():
    rng = np.random.default_rng(3)
    pattern = rng.normal(2000, 300, (600, 700))
    a, b = (np.clip(pattern + rng.normal(0, 90, pattern.shape), 0, 65535).astype(np.uint16) for _ in range(2))
    a[rng.random(a.shape) < 0.001] = 60000
    assert read_noise(a, b) == pytest.approx(90, rel=0.02)


@pytest.mark.parametrize('lowest', [0, 7, 13])
def test_finds_the_switch_of_a_real_camera(lowest):
    ask, asked = counted(measured_noise)
    below, above = find_gain_switch(ask, lowest, 300)
    assert below < 180 <= above and above - below <= 2
    assert len(asked) <= 30


def test_whole_number_gains():
    assert find_gain_switch(measured_noise, 0, 300, snap=lambda g: float(round(g))) == (179, 180)


def test_no_switch_below_the_highest_gain_in_use():
    assert find_gain_switch(measured_noise, 0, 170) is None


def test_the_highest_gain_in_use_is_the_switch():
    assert find_gain_switch(measured_noise, 0, 180, snap=lambda g: float(round(g))) == (179, 180)


def test_a_camera_without_a_switch():
    assert find_gain_switch(lambda g: 20 * 10 ** (g / 200), 0, 300) is None


@pytest.mark.parametrize('lowest, highest', [(1, 22), (100, 10000)])
def test_a_camera_that_counts_gain_as_a_ratio(lowest, highest):
    def noise(gain):
        ratio = gain / lowest
        return 20 * ratio * (0.45 if ratio >= 8 else 1)
    ask, asked = counted(noise)
    below, above = find_gain_switch(ask, lowest, highest)
    assert below < 8 * lowest <= above and above / below < 1.02
    assert len(asked) <= 30


def test_scan_ends_at_the_highest_gain_even_with_coarse_steps():
    gains = scan_gains(1, 4, snap=lambda g: float(int(g)))
    assert gains[0] == 1 and gains[-1] == 4 and gains == sorted(set(gains))


def test_plan_with_and_without_a_switch():
    assert capture_plan(0, 300, 179, 0.001, 2000) == [(30, 300, 56), (1, 300, 10), (60, 179, 3), (1, 179, 10), (1, 0, 10)]
    assert capture_plan(0, 300, None, 0.001, 2000) == [(30, 300, 56), (1, 300, 10), (1, 0, 10)]
    assert capture_plan(0, 300, 179, 0.001, 20)[2] == (20, 179, 3)


def test_plan_that_cannot_work_is_an_error():
    with pytest.raises(ValueError, match='lowest the camera has'):
        capture_plan(100, 100, None, 0.001, 60)
    with pytest.raises(ValueError, match='long enough'):
        capture_plan(0, 300, None, 0.001, 2)


def test_sky_level_uses_the_darkest_nights_at_the_highest_gain():
    pictures = [(60, 300, a) for a in range(12, 112)] + [(30, 300, 10), (1, 300, 5), (60, 100, 3), (60, 300, 0)]
    assert dark_sky_level(pictures, 300, 60, 75) == pytest.approx(21, abs=1.5)
    assert dark_sky_level([(60, 100, 3)], 300, 60, 75) == 75
    assert dark_sky_level([(40, 300, 250)], 300, 60, 75) == 255
