"""Synthetic darks from a sensor profile while a picture is processed."""

import os
from datetime import datetime
from types import SimpleNamespace

import numpy
import pytest
from astropy.io import fits

from indi_allsky import constants
from indi_allsky.exceptions import CalibrationNotFound
from indi_allsky.flask import db
from indi_allsky.flask.models import IndiAllSkyDbBadPixelMapTable
from indi_allsky.flask.models import IndiAllSkyDbCameraTable
from indi_allsky.flask.models import IndiAllSkyDbDarkFrameTable
from indi_allsky.flask.models import IndiAllSkyDbSensorProfileTable
from indi_allsky.processing import ImageProcessor
from indi_allsky.sensor_profile import SensorInfo, SensorProfile


SHAPE = (6, 8)
OFFSET = 200
RATE = 10.0     # counts per second at the profile's gain and temperature
HOT = (2, 3)


@pytest.fixture
def library(app, tmp_path):
    camera = IndiAllSkyDbCameraTable(
        name='Calculated Dark',
        driver='simulator',
        friendlyName='Calculated Dark',
        uuid='calculated-dark',
        data={'camera_capabilities': {'frame': {'x': 0, 'y': 0}}},
    )
    db.session.add(camera)
    db.session.commit()

    def dark(value, model=IndiAllSkyDbDarkFrameTable, **fields):
        path = tmp_path.joinpath('{0:s}{1:d}.fit'.format(model.__tablename__, value))
        fits.writeto(path, numpy.full(SHAPE, value, dtype=numpy.uint16))
        values = {
            'camera_id': camera.id, 'filename': str(path), 'bitdepth': 16, 'exposure': 10,
            'gain': 300.0, 'binmode': 1, 'temp': 20.0, 'width': SHAPE[1], 'height': SHAPE[0],
        }
        values.update(fields)
        db.session.add(model(**values))
        db.session.commit()

    def profile(name='profile', content=None, createDate=datetime(2026, 1, 1), offset=OFFSET, light=None, **fields):
        info = dict(
            camera='Test Camera', bitdepth=16, binning=1, offset=10.0, white_balance=(55.0, 75.0),
            gain_high=300.0, gain_low=None, switch_gain=None, temperature=20.0, energy=0.62,
            rate_low=1.0, pedestal=(OFFSET,) * 4, counts_per_electron=(200.0,) * 4,
            sky_noise=3500.0, max_exposure=60.0, **(light or {}),
        )
        rate = numpy.full(SHAPE, RATE, numpy.float32)
        rate[HOT] = 5000
        zeros = numpy.zeros(SHAPE, numpy.float32)

        path = tmp_path.joinpath(name + '.fit')
        SensorProfile(
            SensorInfo(**info), offset_high=numpy.full(SHAPE, offset, numpy.float32), darkrate=rate,
            offset_low=None, deviation=zeros, stability=zeros,
            reliability=numpy.ones(SHAPE, numpy.float32), dq=numpy.zeros(SHAPE, numpy.uint16), pixels=None,
        ).write(path)
        if content is not None:
            path.write_bytes(content)

        values = {
            'camera_id': camera.id, 'filename': str(path), 'mask_filename': str(path) + '.mask',
            'bitdepth': 16, 'binmode': 1, 'temp': 20.0, 'createDate': createDate,
            'width': SHAPE[1], 'height': SHAPE[0],
        }
        values.update(fields)
        db.session.add(IndiAllSkyDbSensorProfileTable(**values))
        db.session.commit()
        return path

    yield SimpleNamespace(camera=camera, dark=dark, profile=profile)

    db.session.rollback()
    for model in (IndiAllSkyDbDarkFrameTable, IndiAllSkyDbBadPixelMapTable, IndiAllSkyDbSensorProfileTable):
        model.query.filter(model.camera_id == camera.id).delete()
    db.session.delete(camera)
    db.session.commit()


def _picture(library, value=60000, dtype=numpy.uint16, shape=SHAPE, exposure=10.0, gain=300.0, **header):
    hdu = fits.PrimaryHDU(numpy.full(shape, value, dtype=dtype))
    settings = {'INSTRUME': 'Test Camera', 'OFFSET': 10, 'WB_R': 55, 'WB_B': 75, 'CCD-TEMP': 20.0}
    settings.update(header)
    for key, content in settings.items():
        if content is not None:
            hdu.header[key.replace('_TEMP', '-TEMP')] = content
    return SimpleNamespace(
        hdulist=fits.HDUList([hdu]), camera_id=library.camera.id, image_bitpix=16,
        binning=1, gain=gain, exposure=exposure, hole_mask=None,
    )


def _processor(sensor_temperature=20.0, **config):
    processor = ImageProcessor.__new__(ImageProcessor)
    processor.config = {'IMAGE_CALIBRATE_DARK_PROFILE': True, **config}
    processor.sensors_temp_av = {constants.SENSOR_TEMP_CCD_TEMP: sensor_temperature}
    processor._max_bit_depth = 16
    return processor


def _calibrate(i_ref, **options):
    return _processor(**options)._apply_calibration(i_ref)


def _subtracted(i_ref, **options):
    """The dark that was subtracted from an ordinary pixel."""
    before = int(i_ref.hdulist[0].data[0, 0])
    return before - int(_calibrate(i_ref, **options)[0, 0])


@pytest.mark.parametrize('exposure', (1.0, 10.0, 37.5))
def test_dark_is_calculated_for_the_exposure(library, exposure):
    library.profile()
    assert _subtracted(_picture(library, exposure=exposure)) == round(OFFSET + RATE * exposure)


def test_dark_is_calculated_for_the_gain(library):
    library.profile()
    # 20 dB less gain is a tenth of the signal; the pedestal stays.
    assert _subtracted(_picture(library, gain=100.0)) == OFFSET + 10


def test_dark_is_calculated_for_the_temperature_in_the_header(library):
    library.profile()
    warm = _subtracted(_picture(library, CCD_TEMP=30.0), sensor_temperature=20.0)
    assert OFFSET + 200 < warm < OFFSET + 270


def test_sensor_temperature_is_used_when_the_header_has_none(library):
    library.profile()
    picture = _picture(library)
    del picture.hdulist[0].header['CCD-TEMP']
    assert _subtracted(picture, sensor_temperature=20.0) == OFFSET + 100


@pytest.mark.parametrize('dtype', (numpy.uint16, numpy.uint32, numpy.float32))
def test_picture_keeps_its_type_and_never_goes_below_zero(library, dtype):
    library.profile()
    calibrated = _calibrate(_picture(library, value=100, dtype=dtype))
    assert calibrated.dtype == dtype
    assert calibrated.max() == 0


def test_hot_pixel_above_the_range_does_not_wrap_around(library):
    library.profile()
    calibrated = _calibrate(_picture(library, exposure=30.0))   # 150,200 counts in the hot pixel
    assert calibrated[HOT] == 0


def test_holes_are_still_marked_for_repair(library):
    library.profile()
    picture = _picture(library)
    _calibrate(picture, IMAGE_CALIBRATE_FIX_HOLES=True)
    assert numpy.argwhere(picture.hole_mask).tolist() == [list(HOT)]


def test_real_dark_with_the_same_settings_comes_first(library):
    library.profile()
    library.dark(77, temp=20.9)
    assert _subtracted(_picture(library)) == 77


@pytest.mark.parametrize('other', (
    {'temp': 21.5}, {'temp': None}, {'exposure': 15}, {'gain': 310.0}, {'binmode': 2}, {'bitdepth': 8}, {'active': False},
), ids=str)
def test_calculated_dark_comes_before_a_real_one_with_other_settings(library, other):
    library.profile()
    library.dark(77, **other)
    assert _subtracted(_picture(library)) == OFFSET + 100


def test_picture_from_a_file_with_the_default_custom_headers(library, tmp_path):
    """The default configuration replaces the camera name in the header of every picture."""
    library.profile()
    path = tmp_path.joinpath('picture.fit')
    _picture(library).hdulist.writeto(path)
    camera = SimpleNamespace(
        id=library.camera.id, name='Test Camera', uuid='calculated-dark', owner='', location='',
        lensFocalLength=2.5, lensFocalRatio=2.0, data=None,
    )
    processor = _processor(FITSHEADERS=[['INSTRUME', 'indi-allsky']], TARGET_ADU=75, CCD_BIT_DEPTH=16)
    processor.night_av = {constants.NIGHT_NIGHT: True}
    processor._keogram_store_p = tmp_path
    processor._dateCalcs = SimpleNamespace(calcDayDate=lambda date: date.date())

    picture = processor._add(path, 10.0, 300.0, 1, datetime(2026, 1, 1), 10.0, camera)

    assert picture.hdulist[0].header['INSTRUME'] == 'indi-allsky'
    assert 60000 - int(processor._apply_calibration(picture)[0, 0]) == OFFSET + 100


def test_bad_pixel_map_goes_with_a_real_dark_only(library):
    library.profile()
    library.dark(900, model=IndiAllSkyDbBadPixelMapTable)
    assert _subtracted(_picture(library), IMAGE_CALIBRATE_BPM=True) == OFFSET + 100
    library.dark(77)
    assert _subtracted(_picture(library), IMAGE_CALIBRATE_BPM=True) == 900
    assert _subtracted(_picture(library)) == 77


def test_profile_is_read_once_and_again_when_the_file_changes(library, monkeypatch):
    path = library.profile()
    reads = []
    read = SensorProfile.read
    monkeypatch.setattr(SensorProfile, 'read', lambda *args, **kwargs: reads.append(args) or read(*args, **kwargs))
    processor = _processor()

    def level(**settings):
        return 60000 - int(processor._apply_calibration(_picture(library, **settings))[0, 0])

    assert [level(), level(exposure=20.0), level()] == [OFFSET + 100, OFFSET + 200, OFFSET + 100]
    assert len(reads) == 1

    profile = read(path)
    profile.offset_high += 50
    path.unlink()
    profile.write(path)
    os.utime(path, (1, 1))
    assert level() == pytest.approx(OFFSET + 150, abs=5)    # the format rounds
    assert len(reads) == 2

    path.write_bytes(b'damaged')
    with pytest.raises(CalibrationNotFound):
        level()


def test_newest_active_profile_is_used(library):
    library.profile('old', offset=300)
    library.profile('new', createDate=datetime(2026, 6, 1))
    library.profile('disabled', createDate=datetime(2026, 7, 1), offset=400, active=False)
    assert _subtracted(_picture(library)) == OFFSET + 100


REFUSED = {
    'other offset': {'OFFSET': 20},
    'other white balance': {'WB_R': 60},
    'other size': {'shape': (4, 8)},
    'color': {'shape': (3, 6, 8)},
}


@pytest.mark.parametrize('change', REFUSED.values(), ids=REFUSED.keys())
def test_picture_taken_differently_is_left_to_the_dark_library(library, change, caplog):
    library.profile()
    with pytest.raises(CalibrationNotFound):
        _calibrate(_picture(library, **change))
    assert 'Cannot make a synthetic dark' in caplog.text


def test_refused_picture_still_gets_the_dark_it_gets_today(library):
    library.profile()
    library.dark(77, exposure=15)
    assert _subtracted(_picture(library, OFFSET=20)) == 77


@pytest.mark.parametrize('content', (b'', b'x' * 5000), ids=('empty', 'no FITS file'))
def test_unreadable_profile_falls_back(library, content):
    library.profile(content=content)
    library.dark(77, exposure=15)
    assert _subtracted(_picture(library)) == 77


@pytest.mark.filterwarnings('ignore::astropy.utils.exceptions.AstropyWarning')
def test_truncated_profile_never_gives_a_wrong_dark(library):
    library.dark(77, exposure=15)
    path = library.profile()
    content = path.read_bytes()
    results = []
    for length in range(0, len(content), 1000):
        path.write_bytes(content[:length])
        results.append(_subtracted(_picture(library)))

    # The layers at the end of the file are not needed for a dark.
    assert results[0] == 77
    assert set(results) == {77, OFFSET + 100}
    assert results == sorted(results)


def test_missing_profile_falls_back(library):
    library.dark(77, exposure=15)
    library.profile().unlink()
    assert _subtracted(_picture(library)) == 77


def test_unknown_temperature_falls_back(library, caplog):
    library.profile()
    library.dark(77, exposure=15)
    picture = _picture(library, CCD_TEMP=-273.15)
    assert _subtracted(picture, sensor_temperature=-273.15) == 77
    assert 'temperature is unknown' in caplog.text


def test_no_profile_falls_back(library, caplog):
    library.dark(77, exposure=15)
    assert _subtracted(_picture(library)) == 77
    assert 'run darks.py profile first' in caplog.text


def test_setting_off_ignores_the_profile(library):
    library.profile()
    library.dark(77, exposure=15)
    assert _subtracted(_picture(library), IMAGE_CALIBRATE_DARK_PROFILE=False) == 77


def test_light_in_the_picture_shrinks_the_calculated_dark(library):
    library.profile(light={'light_loss': 1.7, 'light_power': 0.65})
    share = (60000 - OFFSET) / 65535 / 10 ** 1.5
    expected = OFFSET + 10 * RATE * numpy.exp(-1.7 * share ** 0.65)
    assert _subtracted(_picture(library)) == pytest.approx(expected, abs=1)
