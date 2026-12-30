"""Sensor file: the calculated dark, the refusals, the mask and the FITS round trip."""

import io

import numpy as np
import pytest
from astropy.io import fits

from indi_allsky.sensor_profile import DQ_FULL, DQ_HOT, DQ_MISSED, DQ_UNSTABLE, SensorInfo, SensorProfile, camera_settings


SHAPE = (8, 12)


def make_profile(**changes):
    info = dict(
        camera='Test Camera', bitdepth=16, binning=1, offset=10, white_balance=(55.0, 75.0),
        gain_high=300.0, gain_low=175.0, switch_gain=180.0, temperature=30.0, energy=0.62,
        rate_low=0.95, pedestal=(600.0, 600.0, 600.0, 600.0), counts_per_electron=(200.0,) * 4,
        sky_noise=3500.0, max_exposure=60.0,
    )
    info.update(changes)
    rng = np.random.default_rng(1)
    dq = np.zeros(SHAPE, np.uint16)
    dq[0, 0], dq[1, 1], dq[2, 2], dq[3, 3] = DQ_MISSED, DQ_HOT, DQ_UNSTABLE | DQ_HOT, DQ_FULL
    reliability = np.ones(SHAPE, np.float32)
    reliability[0, 0], reliability[2, 2], reliability[3, 3] = 0, 0.5, 0
    return SensorProfile(
        SensorInfo(**info),
        offset_low=None if info['switch_gain'] is None else rng.normal(1000, 30, SHAPE).astype(np.float32),
        offset_high=rng.normal(2000, 100, SHAPE).astype(np.float32),
        darkrate=rng.exponential(50, SHAPE).astype(np.float32),
        deviation=rng.exponential(1, SHAPE).astype(np.float32),
        stability=rng.exponential(1, SHAPE).astype(np.float32),
        reliability=reliability, dq=dq,
    )


def test_dark_at_the_measured_settings_is_offset_plus_rate():
    p = make_profile()
    dark = p.dark(30, 300, 30.0)
    assert dark.dtype == np.float32
    np.testing.assert_allclose(dark, p.offset_high + 30 * p.darkrate, rtol=1e-5)
    np.testing.assert_allclose(p.dark(60, 175, 30.0), p.offset_low + 60 * p.darkrate * 0.95 * 10 ** (-125 / 200), rtol=1e-5)


def test_offset_grows_with_gain_above_the_pedestal():
    p = make_profile()
    g = 10 ** (-100 / 200)
    np.testing.assert_allclose(p.dark(0, 200, 30.0), 600 + (p.offset_high - 600) * g, rtol=1e-5)


def test_switch_gain_itself_uses_the_high_side():
    p = make_profile()
    assert np.median(p.dark(0, 180, 30.0)) < np.median(p.dark(0, 179, 30.0))


def test_warmer_sensor_gives_more_dark_signal():
    p = make_profile()
    cold, warm = (p.dark(30, 300, t) - p.offset_high for t in (20.0, 30.0))
    expected = np.exp(-0.62 / 8.617333e-5 * (1 / 293.15 - 1 / 303.15))
    np.testing.assert_allclose(cold / warm, expected, rtol=1e-3)


def test_camera_without_a_switch_uses_one_offset_everywhere():
    p = make_profile(switch_gain=None, gain_low=None)
    np.testing.assert_allclose(p.dark(0, 0, 30.0), 600 + (p.offset_high - 600) * 10 ** -1.5, rtol=1e-5)


def test_mask_holds_bad_pixels_but_not_stable_hot_ones():
    p = make_profile()
    assert sorted(zip(*map(list, np.nonzero(p.mask)))) == [(0, 0), (2, 2), (3, 3)]
    np.testing.assert_array_equal(p.mask, p.reliability < 1)


@pytest.mark.parametrize('field, value', [
    ('bitdepth', 12), ('binning', 2), ('offset', 20), ('white_balance', (50.0, 75.0)), ('shape', (12, 8)),
])
def test_mismatch_names_what_differs(field, value):
    same = dict(bitdepth=16, binning=1, offset=10, white_balance=(55.0, 75.0), shape=SHAPE)
    p = make_profile()
    assert p.mismatch(**same) is None
    assert field.replace('_', ' ') in p.mismatch(**dict(same, **{field: value}))


def test_round_trip_keeps_every_layer_within_a_tenth_of_its_noise():
    p = make_profile()
    buf = io.BytesIO()
    p.write(buf)
    buf.seek(0)
    q = SensorProfile.read(buf)
    assert q.info == p.info
    for name, step in (('offset_low', 2), ('offset_high', 4), ('darkrate', .1), ('deviation', .1), ('stability', .02)):
        assert np.abs(getattr(q, name) - getattr(p, name)).max() <= step / 2 * 1.01, name
    np.testing.assert_array_equal(q.reliability, p.reliability)
    np.testing.assert_array_equal(q.dq, p.dq)


def test_round_trip_without_a_switch():
    p = make_profile(switch_gain=None, gain_low=None)
    buf = io.BytesIO()
    p.write(buf)
    buf.seek(0)
    q = SensorProfile.read(buf)
    assert q.offset_low is None and q.info == p.info


def test_file_can_be_read_in_part_and_names_its_layers():
    buf = io.BytesIO()
    make_profile().write(buf)
    with fits.open(io.BytesIO(buf.getvalue())) as hdus:
        assert [h.name for h in hdus][1:] == ['OFFSET_LOW', 'OFFSET_HIGH', 'DARKRATE', 'DEVIATION', 'STABILITY', 'RELIABILITY', 'DQ', 'PIXELS']
    buf.seek(0)
    q = SensorProfile.read(buf, layers=('OFFSET_HIGH', 'DARKRATE'))
    assert q.dq is None and q.dark(30, 300, 30.0).shape == SHAPE


def test_interrupted_write_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / 'sensor.fit'
    make_profile().write(path)
    before = path.read_bytes()

    def broken(self, target, **kwargs):
        target.write(b'partial')
        raise OSError('disk full')

    monkeypatch.setattr(fits.HDUList, 'writeto', broken)
    with pytest.raises(OSError):
        make_profile(energy=0.8).write(path)
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_merging_an_older_file_never_clears_a_flag():
    old, new = make_profile(), make_profile()
    new.dq = np.zeros(SHAPE, np.uint16)
    new.dq[2, 2] = DQ_HOT
    new.dq[5, 5] = DQ_UNSTABLE
    new.reliability = np.ones(SHAPE, np.float32)
    new.reliability[5, 5] = 0.25
    new.merge_flags(old)
    assert new.dq[0, 0] & DQ_MISSED and new.dq[2, 2] & DQ_UNSTABLE and new.dq[3, 3] & DQ_FULL and new.dq[5, 5] & DQ_UNSTABLE
    assert new.reliability[2, 2] == 0.5 and new.reliability[5, 5] == 0.25
    assert not new.dq[1, 1]


def test_gain_scale_survives_the_file_and_converts_the_setting():
    p = make_profile(gain_scale='linear', gain_high=600.0, switch_gain=None, gain_low=None)
    buffer = io.BytesIO()
    p.write(buffer)
    buffer.seek(0)
    again = SensorProfile.read(buffer)
    assert again.info.gain_scale == 'linear'
    np.testing.assert_allclose(again.dark(0, 1000, 30.0), again.offset_high, rtol=1e-5)


def test_camera_settings_from_a_header():
    header = fits.Header({'OFFSET': 10, 'WB_R': 55, 'WB_B': 75})
    assert camera_settings(header, 16, 1) == dict(bitdepth=16, binning=1, offset=10.0, white_balance=(55.0, 75.0))
    assert camera_settings(fits.Header(), -32, 2) == dict(bitdepth=32, binning=2, offset=0.0, white_balance=(0.0, 0.0))


LIGHT = dict(light_loss=1.7, light_power=0.65)


def test_dark_ignores_the_picture_without_light_values():
    p = make_profile()
    picture = np.full(SHAPE, 40000, np.uint16)
    np.testing.assert_array_equal(p.dark(30, 300, 30.0, picture), p.dark(30, 300, 30.0))


@pytest.mark.parametrize('gain, offset, scale', [(300, 'offset_high', 1.0), (175, 'offset_low', 0.95 * 10 ** (-125 / 200))])
def test_hot_signal_shrinks_with_the_light_around_the_pixel(gain, offset, scale):
    p = make_profile(**LIGHT)
    offset = getattr(p, offset)
    picture = offset + 20000
    share = 20000 / 65535 / 10 ** (gain / 200)
    expected = offset + 30 * p.darkrate * scale * np.exp(-1.7 * share ** 0.65)
    np.testing.assert_allclose(p.dark(30, gain, 30.0, picture), expected, rtol=1e-5)


def test_light_does_not_change_the_dark_of_a_covered_camera_or_the_offset():
    p = make_profile(**LIGHT)
    covered = np.full(SHAPE, 1500, np.uint16)       # below the black level
    np.testing.assert_allclose(p.dark(30, 300, 30.0, covered), p.dark(30, 300, 30.0), rtol=1e-6)
    np.testing.assert_allclose(p.dark(0, 300, 30.0, np.full(SHAPE, 60000, np.uint16)), p.offset_high, rtol=1e-6)


def test_light_comes_from_the_same_colour_and_not_from_the_hot_pixel_itself():
    p = make_profile(**LIGHT)
    p.offset_high[:] = 2000
    picture = np.full(SHAPE, 20000, np.uint16)
    picture[1::2, 1::2] = 5000
    even = p.dark(30, 300, 30.0, picture)
    picture[2, 4] = 65535
    np.testing.assert_array_equal(p.dark(30, 300, 30.0, picture), even)
    np.testing.assert_allclose(even[1::2, 1::2], p.dark(30, 300, 30.0, np.full(SHAPE, 5000, np.uint16))[1::2, 1::2], rtol=1e-6)


@pytest.mark.parametrize('dtype', (np.uint8, np.uint32, '>u2', np.float64))
def test_light_works_for_every_type_of_picture(dtype):
    p = make_profile(**LIGHT)
    p.offset_high[:] = 100
    dark = p.dark(30, 300, 30.0, np.full(SHAPE, 250, dtype))
    assert dark.dtype == np.float32
    np.testing.assert_allclose(dark, p.dark(30, 300, 30.0, np.full(SHAPE, 250, np.uint16)), rtol=1e-6)
    assert np.all(dark < p.dark(30, 300, 30.0))


def test_light_values_survive_the_file_and_are_optional():
    for changes in ({}, LIGHT):
        p = make_profile(**changes)
        buf = io.BytesIO()
        p.write(buf)
        buf.seek(0)
        assert ('LIGHTAMT' in fits.getheader(io.BytesIO(buf.getvalue()))) == bool(changes)
        assert SensorProfile.read(buf).info == p.info


def test_new_profile_keeps_the_light_values_of_an_older_one():
    old, new = make_profile(**LIGHT), make_profile()
    new.merge_flags(old)
    assert (new.info.light_loss, new.info.light_power) == (1.7, 0.65)
    measured = make_profile(light_loss=2.0, light_power=0.5)
    measured.merge_flags(old)
    assert measured.info.light_loss == 2.0
