"""Runs the capture loop and the INDI client against a simulated driver with a simulated clock.

The driver follows indiccd.cpp:  with fast exposure enabled, the exposure is reported complete
and the next one is started before the image is sent.
"""

import io
import queue
import sys
import tempfile
from multiprocessing import Array
from types import SimpleNamespace

import PyIndi
import pytest

from indi_allsky import capture
from indi_allsky import constants
from indi_allsky.camera.indi import IndiClient
from indi_allsky.focus import controller as focus_controller
from .test_capture_daytime_disabled import _make_worker


EXPOSURE = 15.0
READOUT = 0.3    # time between exposures when the driver starts them
TRANSFER = 1.6   # time to send an image


class _EndOfTest(Exception):
    pass


class Clock:
    def __init__(self):
        self.now = 1000000.0
        self.end = None
        self.events = []

    def time(self):
        return self.now

    def at(self, delay, func):
        self.events.append((self.now + delay, len(self.events), func))

    def sleep(self, seconds):
        wake = self.now + seconds

        while True:
            due = sorted(e for e in self.events if e[0] <= wake)
            if not due:
                break
            self.events.remove(due[0])
            self.now = max(self.now, due[0][0])
            due[0][2]()

        self.now = max(self.now, wake)

        if self.end and self.now > self.end:
            raise _EndOfTest()


class Element:
    def __init__(self, name, value=0, state=PyIndi.ISS_OFF):
        self.name, self.value, self.state = name, value, state

    def getName(self):
        return self.name

    getLabel = getName

    def getValue(self):
        return self.value

    def setValue(self, value):
        self.value = value

    def getState(self):
        return self.state

    def setState(self, state):
        self.state = state


class Vector(list):
    def __init__(self, name, elements):
        super().__init__(elements)
        self.name = name
        self.state = PyIndi.IPS_IDLE

    def getName(self):
        return self.name

    def getState(self):
        return self.state

    def getPermission(self):
        return PyIndi.IP_RW

    def getRule(self):
        return PyIndi.ISR_1OFMANY


class Driver:
    """The CCD device, and the driver behind it"""

    def __init__(self, clock, fast=True):
        self.clock = clock
        self.client = None
        self.gain = None
        self.exposing = None
        self.fail_after = None
        self.exposures = []    # what the camera really did
        self.aborted = []
        self.toggles = []

        self.exposure_ctl = Vector('CCD_EXPOSURE', [Element('CCD_EXPOSURE_VALUE')])
        self.toggle_ctl = Vector('CCD_FAST_TOGGLE', [Element('INDI_ENABLED'), Element('INDI_DISABLED', state=PyIndi.ISS_ON)])
        self.count_ctl = Vector('CCD_FAST_COUNT', [Element('FRAMES', 1)])

        self.numbers = {'CCD_EXPOSURE': self.exposure_ctl}
        self.switches = {}
        if fast:
            self.numbers['CCD_FAST_COUNT'] = self.count_ctl
            self.switches['CCD_FAST_TOGGLE'] = self.toggle_ctl

    def getNumber(self, name):
        return self.numbers.get(name)

    def getSwitch(self, name):
        return self.switches.get(name)

    @property
    def fast_enabled(self):
        return self.toggle_ctl[0].state == PyIndi.ISS_ON

    def abort(self):
        if self.exposing:
            self.aborted.append(self.exposing)
            self.exposing = None

    def new_number(self, ctl):
        if ctl is self.exposure_ctl:
            self.abort()
            self.start(ctl[0].value)
        elif ctl is self.count_ctl:
            ctl.state = PyIndi.IPS_OK

    def new_switch(self, ctl):
        self.toggles.append(self.fast_enabled)
        if not self.fast_enabled:
            self.abort()
            self.count_ctl.state = PyIndi.IPS_IDLE
        ctl.state = PyIndi.IPS_OK

    def start(self, duration):
        exposure = SimpleNamespace(start=self.clock.now, duration=duration, gain=self.gain, fast=self.fast_enabled)
        self.exposing = exposure
        self.exposures.append(exposure)
        self.exposure_ctl.state = PyIndi.IPS_BUSY
        self.clock.at(duration, lambda: self.complete(exposure))

    def complete(self, exposure):
        if self.exposing is not exposure:
            return  # aborted

        self.exposing = None
        exposure.end = self.clock.now

        if not self.fast_enabled:
            self.clock.at(TRANSFER, lambda: self.send(exposure, ready=True))
            return

        if self.fail_after == len(self.exposures):
            self.exposure_ctl.state = PyIndi.IPS_ALERT
            self.count_ctl.state = PyIndi.IPS_IDLE
            return

        self.exposure_ctl.state = PyIndi.IPS_OK

        if self.count_ctl[0].value > 1:
            self.count_ctl[0].value -= 1
            self.count_ctl.state = PyIndi.IPS_BUSY
            # the driver looks at the switch again when it starts the next one
            self.clock.at(READOUT, lambda: self.fast_enabled and self.start(exposure.duration))
        else:
            self.count_ctl.state = PyIndi.IPS_IDLE

        self.clock.at(TRANSFER, lambda: self.send(exposure))

    def send(self, exposure, ready=False):
        self.client.receiveBlob(self.blob)
        if ready:
            self.exposure_ctl.state = PyIndi.IPS_OK

    @property
    def gaps(self):
        return [round(b.start - a.end, 2) for a, b in zip(self.exposures, self.exposures[1:])]


class Rig:
    def __init__(self, monkeypatch, tmp_path, fast=True, **config):
        from astropy.io import fits
        import numpy

        buf = io.BytesIO()
        fits.PrimaryHDU(numpy.zeros((4, 4), dtype=numpy.uint16)).writeto(buf)

        monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))

        self.clock = Clock()
        self.driver = Driver(self.clock, fast=fast)
        self.driver.blob = SimpleNamespace(getblobdata=buf.getvalue)

        fake_time = SimpleNamespace(time=self.clock.time, sleep=self.clock.sleep)
        monkeypatch.setattr(capture, 'time', fake_time)
        monkeypatch.setattr(sys.modules[IndiClient.__module__], 'time', fake_time)
        monkeypatch.setattr(focus_controller, 'time', fake_time)  # capture waits in focus_wait_turn()

        self.config = {
            'CAMERA_INTERFACE': 'indi',
            'CAPTURE_MODE_NIGHT': 'fast',
            'DAYTIME_CAPTURE': True,
            'EXPOSURE_PERIOD': 15.0,
            'EXPOSURE_PERIOD_DAY': 15.0,
            'INDI_CONFIG_DEFAULTS': {},
        }
        self.config.update(config)

        self.image_q = queue.Queue()
        self.client = IndiClient(
            self.config,
            self.image_q,
            Array('d', [0.0] * 5),
            Array('i', [1000000] * 7),
            Array('i', [100000] * 10),
            Array('i', [1] * 6),
            Array('i', [1, 0]),
        )
        monkeypatch.setattr(self.client, 'sendNewNumber', self.driver.new_number, raising=False)
        monkeypatch.setattr(self.client, 'sendNewSwitch', self.driver.new_switch, raising=False)
        self.client.ccd_device = self.driver
        self.client.setCcdGain = self.set_gain
        self.client.setCcdBinning = lambda binning: setattr(self.client, 'binning', binning)
        self.client.disableCcdCooler = lambda: None
        self.client.configureCcdDevice = self.needs_idle
        self.disconnects = 0
        self.client.disconnectServer = self.disconnect
        self.driver.client = self.client

        self.worker, _ = _make_worker(monkeypatch, self.config, [(True, False)])
        del self.worker.shoot
        self.worker.capture_mode_night = self.config['CAPTURE_MODE_NIGHT']
        self.worker.indiclient = self.client
        self.worker.image_q = SimpleNamespace(qsize=lambda: self.queue_depth)
        self.worker.image_queue_max = 5
        self.worker.image_queue_min = 1
        self.worker.image_queue_backoff = 0.5
        self.worker.astro_av = Array('d', [-40.0] * 10)
        self.worker.night_av[constants.NIGHT_NIGHT] = 1
        self.worker.detectNight = lambda: None
        self.worker.camera_server = 'indi_asi_ccd'
        self.worker.camera_name = 'ZWO CCD ASI676MC'
        self.worker._expUtils.EXPOSURE_NEXT = EXPOSURE
        self.worker._expUtils.GAIN_NEXT = 300
        self.worker._expUtils.GAIN_MAX_NIGHT = 300
        self.worker._expUtils.EXPOSURE_SQM = 10.0
        self.worker._expUtils.GAIN_SQM = 0.0
        self.worker._expUtils.BINNING_SQM = 1
        self.queue_depth = 0
        self.notifications = []
        self.worker._miscDb.addNotification = lambda category, item, text, expire: self.notifications.append(item)

    def needs_idle(self, *_args):
        assert self.driver.exposing is None, 'camera configured during an exposure'

    def set_gain(self, gain):
        self.needs_idle()
        self.driver.gain = gain
        self.client.gain = gain

    def disconnect(self):
        self.needs_idle()
        self.disconnects += 1

    def run(self, seconds):
        self.clock.end = self.clock.now + seconds
        try:
            self.worker.saferun()
        except _EndOfTest:
            pass

    @property
    def jobs(self):
        return list(self.image_q.queue)

    def assert_labels(self):
        """Every image is saved with the settings it was taken with"""
        assert not self.driver.aborted
        assert self.jobs
        taken = [(e.duration, e.gain) for e in self.driver.exposures]
        labels = [(j['exposure'], j['gain']) for j in self.jobs]
        assert labels == taken[:len(labels)]


@pytest.fixture
def rig(monkeypatch, tmp_path):
    return lambda **kwargs: Rig(monkeypatch, tmp_path, **kwargs)


def test_standard_does_not_use_fast_exposure(rig):
    r = rig(CAPTURE_MODE_NIGHT='standard')
    r.run(120)

    assert r.driver.toggles == []
    assert min(r.driver.gaps) >= TRANSFER
    r.assert_labels()


def test_fast_exposure_does_not_wait_for_the_transfer(rig):
    r = rig()
    r.run(600)  # several times the frame count given to the driver

    assert set(r.driver.gaps) == {READOUT}
    assert r.driver.toggles == [True]
    assert not r.notifications
    r.assert_labels()

    # measured from one image to the next
    assert all(abs(j['exp_elapsed'] - EXPOSURE - READOUT) < 0.1 for j in r.jobs[1:])


def test_gain_change_applies_to_the_next_run(rig):
    r = rig()
    r.clock.at(100, lambda: setattr(r.worker._expUtils, 'GAIN_NEXT', 200))
    r.run(300)

    gains = [e.gain for e in r.driver.exposures]
    assert sorted(gains, reverse=True) == gains
    assert set(gains) == {300, 200}
    assert len([g for g in r.driver.gaps if g > READOUT]) == 1  # one normal gap
    assert max(r.driver.gaps) < TRANSFER + 0.2  # no longer than standard capture
    r.assert_labels()


def test_sqm_frame_between_runs(rig):
    r = rig()
    w = r.worker
    w.sqm_camera_enable = True
    w.sqm_tasks_offset = 900
    w.sqm_tasks_time = r.clock.now + 100
    r.run(300)

    sqm = [i for i, j in enumerate(r.jobs) if j['sqm_exposure']]
    assert len(sqm) == 1

    exposure = r.driver.exposures[sqm[0]]
    assert (exposure.duration, exposure.gain, exposure.fast) == (10.0, 0.0, False)
    assert r.driver.exposures[-1].fast
    r.assert_labels()


def test_shutdown_waits_for_the_last_image(rig):
    r = rig()
    r.clock.at(100, lambda: setattr(r.worker, '_shutdown', True))
    r.run(300)

    assert r.disconnects == 1
    assert not r.driver.fast_enabled
    assert len(r.jobs) == len(r.driver.exposures)
    r.assert_labels()


@pytest.mark.parametrize('daytime', [True, False])
@pytest.mark.parametrize('delay', range(100, 116))  # any time during an exposure
def test_day_ends_the_run(rig, daytime, delay):
    r = rig(DAYTIME_CAPTURE=daytime)

    def sunrise():
        r.worker.night = False
        r.worker.reconfigure_camera = True

    r.clock.at(delay, sunrise)
    r.run(300)

    assert not r.driver.fast_enabled
    assert r.driver.exposures[-1].fast is not daytime
    r.assert_labels()


def test_backlog_ends_the_run(rig):
    r = rig()
    r.clock.at(100, lambda: setattr(r, 'queue_depth', 6))
    r.clock.at(200, lambda: setattr(r, 'queue_depth', 0))
    r.run(400)

    fast = [e.fast for e in r.driver.exposures]
    assert fast[0] and fast[-1]
    assert False in fast
    r.assert_labels()


def test_driver_failure_falls_back(rig):
    r = rig()
    r.driver.fail_after = 4
    r.run(300)

    assert r.notifications == ['fast_exposure']
    assert not r.driver.fast_enabled
    assert not any(e.fast for e in r.driver.exposures[4:])
    assert len(r.driver.exposures) > 8


def test_lost_image_falls_back(rig):
    r = rig()
    r.worker.exposure_timeout = 60

    def lose_images():
        r.driver.send = lambda exposure, ready=False: None

    r.client.abortCcdExposure = r.driver.abort
    r.clock.at(100, lose_images)
    r.run(300)

    assert 'fast_exposure' in r.notifications
    assert not r.driver.fast_enabled


@pytest.mark.parametrize('kwargs', [
    {'fast': False},
    {'CAPTURE_HOOK_PRE': '/bin/true'},
])
def test_unsupported_falls_back_once(rig, kwargs):
    r = rig(**kwargs)
    r.run(200)

    assert r.notifications == ['fast_exposure']
    assert r.driver.toggles == []
    r.assert_labels()


def test_not_used_when_exposure_is_shorter_than_the_period(rig):
    r = rig(EXPOSURE_PERIOD=20.0)
    r.run(200)

    assert r.driver.toggles == []
    assert not r.notifications
    r.assert_labels()


def test_reset_after_a_crash(rig):
    r = rig()
    r.client.resetFastExposure()
    assert r.driver.toggles == []

    r.driver.toggle_ctl[0].state = PyIndi.ISS_ON
    r.client.resetFastExposure()
    assert r.driver.toggles == [False]


class FocusSession:
    """A focus service that takes the camera the way FocusGlue does: it aborts the exposure in progress."""

    status_at = None
    status_before = None
    ended_unreported = False
    link = None
    controller = None

    def __init__(self, rig, start, end, aborts=True):
        self.rig, self.aborts = rig, aborts
        self.active = False
        self.attempted = False
        self.fast_at_start = None
        rig.clock.at(start, self.start)
        rig.clock.at(end, self.stop)

    def poll(self):
        return False

    def start(self):
        self.attempted = True
        if not self.aborts:
            return  # the session could not be set up
        self.rig.client.abortCcdExposure()
        self.fast_at_start = self.rig.driver.fast_enabled
        self.active = True

    def stop(self, reason='done'):
        self.active = False

    def take_start_attempt(self):
        attempted, self.attempted = self.attempted, False
        return attempted


@pytest.mark.parametrize('aborts', [True, False])
@pytest.mark.parametrize('start', [100, 107, 114.9, 115.5])
def test_focus_session_ends_the_run(rig, monkeypatch, start, aborts):
    r = rig()
    r.driver.switches['CCD_ABORT_EXPOSURE'] = Vector('CCD_ABORT_EXPOSURE', [Element('ABORT')])

    new_switch = r.driver.new_switch

    def switch(ctl):
        if ctl.getName() == 'CCD_ABORT_EXPOSURE':
            r.driver.abort()
        else:
            new_switch(ctl)

    monkeypatch.setattr(r.client, 'sendNewSwitch', switch, raising=False)
    monkeypatch.setitem(focus_controller.run_session_pass.__kwdefaults__, 'sleep', r.clock.sleep)
    r.worker._miscDb.setState = lambda *args: None
    r.worker._miscDb.getState = lambda *args: constants.STATUS_RUNNING

    session = r.worker.focus = FocusSession(r, start, 200, aborts=aborts)
    began = r.clock.now
    r.run(400)

    if aborts:
        assert session.fast_at_start is False  # the driver is not exposing on its own under the session
        during = [e for e in r.driver.exposures if began + start < e.start < began + 200]
        assert not during

    # switched off once: the driver aborts any exposure on that, also one a session started
    assert r.driver.toggles[:3] == [True, False, True]

    # one run before, one after; a session is not a camera fault
    assert r.driver.toggles.count(True) == 2
    assert not r.notifications
    assert r.driver.exposures[-1].fast
    assert len(r.driver.aborted) <= 1
