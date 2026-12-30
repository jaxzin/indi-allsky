"""Fitting a sensor profile to simulated sets of darks."""

import numpy as np
import pytest

from indi_allsky.sensor_profile import DQ_FULL, DQ_HOT, DQ_MISSED, DQ_UNSTABLE, gain_factor, warmth_factor
from indi_allsky.sensor_profile_fit import DarkSet, fit_sensor_profile, flicker_threshold


SHAPE = (128, 160)
SWITCH = 180
SKY = 61156     # its noise is 3500 counts
CAMERA = dict(camera='Test Camera', bitdepth=16, binning=1, offset=10, white_balance=(55.0, 75.0))


class Sensor:
    """A camera that behaves as the model says, with black level jumps, noise and a few awkward pixels."""

    def __init__(self, switch=SWITCH, energy=0.62):
        r = self.rng = np.random.default_rng(7)
        self.switch, self.energy = switch, energy
        self.rate = r.exponential(2, SHAPE)
        self.hot = r.random(SHAPE) < 0.05
        self.rate[self.hot] = r.uniform(100, 1200, self.hot.sum())
        self.pattern = r.normal(0, 100, SHAPE)
        self.rate[10, 10], self.rate[20, 20] = 5000, 600    # one fills up, one is steady and hot
        self.rate[30, 30] = self.rate[41, 41] = self.rate[50, 50] = 1

    def frames(self, exposure, gain, temperatures, flicker=None, hits=()):
        out = []
        low = self.switch is not None and gain < self.switch
        g = gain_factor(gain, 300)
        for n, t in enumerate(temperatures):
            level = 637 + (1900 if low else 1430) * g + self.rng.choice([-16, 0, 16])
            # the camera takes off its own idea of the dark signal
            level -= 8 * exposure * g * warmth_factor(t, 30, self.energy)
            signal = self.rate * exposure * g * (0.95 if low else 1) * warmth_factor(t, 30, self.energy)
            if flicker is not None and flicker[n]:
                signal[30, 30] += 15000 * exposure / 30 * g
            noise = np.sqrt((137 * g) ** 2 + 200 * g * signal)
            frame = level + self.pattern * g + signal + self.rng.normal(size=SHAPE) * noise
            if n in hits:
                frame[50, 50] += 30000
            out.append(np.clip(frame, 0, 65535).astype(np.uint16))
        return DarkSet(exposure, gain, list(temperatures), out)

    def sets(self, count=56, hits=()):
        flicker = self.rng.random(count) < 0.3
        sets = [self.frames(30, 300, np.linspace(26, 31, count), flicker), self.frames(1, 300, [30] * 10)]
        if self.switch is not None:
            sets += [self.frames(60, 175, [30] * 3, hits=hits), self.frames(1, 175, [30] * 10)]
        return sets + [self.frames(1, 0, [30] * 10)]


@pytest.fixture(scope='module')
def sensor():
    return Sensor()


@pytest.fixture(scope='module')
def profile(sensor):
    return fit_sensor_profile(sensor.sets(hits=(1,)), sky_level=SKY, max_exposure=60, switch_gain=SWITCH, **CAMERA)


def test_recovers_the_rate_the_low_side_correction_and_the_pedestal(sensor, profile):
    m = sensor.hot & ((profile.dq & DQ_FULL) == 0)
    true = (sensor.rate[m] - 8) * warmth_factor(profile.info.temperature, 30, sensor.energy)
    assert np.median(profile.darkrate[m] / true) == pytest.approx(1, abs=0.01)
    assert profile.info.rate_low == pytest.approx(0.95, abs=0.01)
    assert profile.info.pedestal == pytest.approx((637,) * 4, abs=15)
    assert profile.info.counts_per_electron == pytest.approx((200,) * 4, rel=0.15)


def test_temperature_constant_is_fitted_only_when_the_darks_span_enough():
    warm = Sensor(energy=0.8)
    p = fit_sensor_profile(warm.sets(), sky_level=SKY, max_exposure=60, switch_gain=SWITCH, **CAMERA)
    assert p.info.energy == pytest.approx(0.8, abs=0.03)
    flat = [warm.frames(30, 300, [30] * 12), warm.frames(1, 300, [30] * 10), warm.frames(1, 0, [30] * 10)]
    assert fit_sensor_profile(flat, sky_level=SKY, max_exposure=60, switch_gain=None, **CAMERA).info.energy == 0.62


@pytest.mark.parametrize('exposure, gain, temperature', [(15, 250, 27), (45, 300, 24), (30, 100, 29), (5, 0, 30)])
def test_predicts_settings_it_never_saw(sensor, profile, exposure, gain, temperature):
    real = np.mean(sensor.frames(exposure, gain, [temperature] * 20).frames, 0)
    miss = profile.dark(exposure, gain, temperature) - real
    good = ~profile.mask
    assert abs(np.median(miss[good])) < 40
    m = sensor.hot & good
    assert np.median(np.abs(miss[m])) < 0.03 * np.median(real[m])


def test_flags(profile):
    assert profile.dq[30, 30] & DQ_UNSTABLE
    assert profile.dq[10, 10] & DQ_FULL
    assert profile.dq[20, 20] == DQ_HOT
    assert 0 < profile.reliability[30, 30] < 1 and profile.reliability[10, 10] == 0 and profile.reliability[20, 20] == 1
    np.testing.assert_array_equal(profile.mask, profile.reliability < 1)
    row = profile.pixels[(profile.pixels['X'] == 30) & (profile.pixels['Y'] == 30)]
    assert len(row) == 1 and row['EXPOSURE'] == 30 and row['GAIN'] == 300 and row['HIGH'] > row['LOW'] + 9000


def test_steady_pixels_are_not_called_unstable(profile):
    assert np.argwhere(profile.dq & DQ_UNSTABLE).tolist() == [[30, 30]]
    assert not (profile.dq & DQ_MISSED).any()


def test_a_particle_hit_in_a_three_frame_set_changes_nothing(sensor, profile):
    assert profile.dq[50, 50] == 0
    assert abs(profile.darkrate[50, 50] - (sensor.rate[50, 50] - 8)) < 5


def test_a_pixel_the_line_cannot_describe_is_flagged(sensor):
    sets = sensor.sets()
    for frame in sets[2].frames:
        frame[41, 41] = 30000
    p = fit_sensor_profile(sets, sky_level=SKY, max_exposure=60, switch_gain=SWITCH, **CAMERA)
    assert p.dq[41, 41] & DQ_MISSED and p.reliability[41, 41] == 0


def test_camera_without_a_switch():
    s = Sensor(switch=None)
    p = fit_sensor_profile(s.sets(), sky_level=SKY, max_exposure=60, switch_gain=None, **CAMERA)
    assert p.offset_low is None and p.info.rate_low == 1 and p.info.gain_low is None
    assert not (p.dq & DQ_MISSED).any()


def test_strip_height_does_not_change_the_result(sensor):
    sets = sensor.sets(count=12)
    a, b = (fit_sensor_profile(sets, sky_level=SKY, max_exposure=60, switch_gain=SWITCH, strip=n, **CAMERA) for n in (32, 128))
    np.testing.assert_array_equal(a.darkrate, b.darkrate)
    np.testing.assert_array_equal(a.dq, b.dq)


@pytest.mark.parametrize('drop, message', [(0, 'two exposures'), (2, 'below the switch'), (4, 'lowest gain')])
def test_missing_set_is_an_error(sensor, drop, message):
    sets = sensor.sets(count=12)
    del sets[drop]
    with pytest.raises(ValueError, match=message):
        fit_sensor_profile(sets, sky_level=SKY, max_exposure=60, switch_gain=SWITCH, **CAMERA)


def test_flicker_threshold_grows_with_the_number_of_frames():
    values = [flicker_threshold(n) for n in (3, 10, 56, 300, 1000)]
    assert values == sorted(values) and values[1] == pytest.approx(5.49) and values[2] == pytest.approx(6.5, abs=0.05)


def test_a_low_top_gain_has_enough_warm_pixels():
    """All sets below the switch, where even hot pixels are only some hundred counts."""
    s = Sensor()
    sets = [s.frames(15, 130, [30] * 12), s.frames(1, 130, [30] * 10), s.frames(1, 0, [30] * 10)]
    p = fit_sensor_profile(sets, sky_level=6500, max_exposure=60, switch_gain=None, **CAMERA)
    real = np.mean(s.frames(10, 60, [28] * 20).frames, 0)
    miss = p.dark(10, 60, 28) - real
    m = s.hot & ~p.mask
    assert abs(np.median(miss[~p.mask])) < 20
    assert np.median(np.abs(miss[m])) < 0.06 * np.median(real[m])


def test_sky_noise_comes_from_the_sky_level(profile):
    assert profile.info.sky_noise == pytest.approx(3500, rel=0.08)


def plain_ratio(sets):
    """The same darks from a camera that counts gain as a ratio, from 100 up."""
    return [DarkSet(s.exposure, 100 * 10 ** (s.gain / 200), s.temperatures, s.frames) for s in sets]


def test_a_camera_that_counts_gain_as_a_ratio(sensor):
    sets = sensor.sets()
    p = fit_sensor_profile(plain_ratio(sets), sky_level=SKY, max_exposure=60, switch_gain=100 * 10 ** (SWITCH / 200), **CAMERA)
    assert p.info.gain_scale == 'linear'
    real = np.mean(sensor.frames(15, 250, [27] * 20).frames, 0)
    miss = p.dark(15, 100 * 10 ** (250 / 200), 27) - real
    m = sensor.hot & ~p.mask
    assert np.median(np.abs(miss[m])) < 0.03 * np.median(real[m])
    row = p.pixels[(p.pixels['X'] == 30) & (p.pixels['Y'] == 30)]
    assert row['GAIN'] == pytest.approx(100 * 10 ** 1.5)


def test_a_camera_that_counts_gain_in_an_unknown_way_is_an_error(sensor):
    sets = [DarkSet(s.exposure, 10 + s.gain / 10, s.temperatures, s.frames) for s in sensor.sets()]
    with pytest.raises(ValueError, match='unknown way'):
        fit_sensor_profile(sets, sky_level=SKY, max_exposure=60, switch_gain=28, **CAMERA)


def test_full_level_below_the_bit_depth(sensor):
    sets = [DarkSet(s.exposure, s.gain, s.temperatures, [np.minimum(f, 14000) for f in s.frames]) for s in sensor.sets(count=12)]
    p = fit_sensor_profile(sets, sky_level=SKY, max_exposure=60, switch_gain=SWITCH, full_level=14000, **CAMERA)
    assert p.dq[10, 10] & DQ_FULL and p.dq[20, 20] & DQ_FULL
    assert p.info.bitdepth == 16
