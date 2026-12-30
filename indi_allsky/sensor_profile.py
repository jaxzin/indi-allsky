"""One measurement of a camera's sensor, from which the dark for any exposure, gain and temperature is calculated.

The data quality bits follow the Hubble WFC3 data handbook, section 2.2.
"""

import math
import os
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path

import cv2
import numpy
from astropy.io import fits


BOLTZMANN_EV = 8.617333e-5
KELVIN = 273.15

DQ_MISSED = 4       # the calculated dark misses the real one
DQ_HOT = 16         # hot but steady, so the calculated dark corrects it
DQ_UNSTABLE = 32    # jumps between levels
DQ_FULL = 256       # fills up
DQ_MASKED = DQ_MISSED | DQ_UNSTABLE | DQ_FULL

PIXEL_DTYPE = numpy.dtype([
    ('X', 'i4'), ('Y', 'i4'), ('REASON', 'i2'), ('EXPOSURE', 'f4'), ('GAIN', 'f4'),
    ('LOW', 'f4'), ('HIGH', 'f4'), ('JUMP_PCT', 'f4'), ('SKY_RATIO', 'f4'),
])

# Layer name -> rounding step in the file.  Each is a tenth of the layer's noise or finer; None is stored exactly.
LAYERS = {
    'OFFSET_LOW': 2.0,
    'OFFSET_HIGH': 4.0,
    'DARKRATE': 0.1,
    'DEVIATION': 0.1,
    'STABILITY': 0.02,
    'RELIABILITY': None,
    'DQ': None,
}

DARK_LAYERS = ('OFFSET_LOW', 'OFFSET_HIGH', 'DARKRATE')   # all that calculating a dark needs

FORMAT_VERSION = 1


def gain_factor(gain, reference):
    """Signal at one gain relative to another, for gains in steps of 0.1 dB."""
    return 10.0 ** ((gain - reference) / 200.0)


def tenth_decibels(gain, scale):
    """A camera's gain setting in steps of 0.1 dB.  Some cameras count that way already, others give the plain ratio."""
    if scale == 'decibel':
        return float(gain)
    if scale == 'linear' and gain > 0:
        return 200.0 * math.log10(gain)
    raise ValueError('Gain {0} is not possible on a {1} scale'.format(gain, scale))


def camera_settings(header, bitpix, binning):
    """The settings a profile must share with a picture, from the picture's header.  Zero stands for one the camera does not report."""
    return {
        'bitdepth': abs(int(bitpix)),
        'binning': int(binning),
        'offset': float(header.get('OFFSET', 0)),
        'white_balance': (float(header.get('WB_R', 0)), float(header.get('WB_B', 0))),
    }


def warmth_factor(temperature, reference, energy):
    """Dark current at one temperature (Celsius) relative to another."""
    return numpy.exp(-energy / BOLTZMANN_EV * (1.0 / (temperature + KELVIN) - 1.0 / (reference + KELVIN)))


def surroundings(image):
    """Median of the 5x5 nearest pixels on the same Bayer site, which leaves out a hot pixel itself."""
    around = numpy.empty_like(image)
    for n in range(4):
        site = numpy.ascontiguousarray(image[n // 2::2, n % 2::2])
        around[n // 2::2, n % 2::2] = cv2.medianBlur(site, 5)
    return around


def per_site(values, shape):
    """Spread one value for each of the four Bayer sites over an image."""
    image = numpy.empty(shape, numpy.float32)
    for n in range(4):
        image[n // 2::2, n % 2::2] = values[n]
    return image


@dataclass
class SensorInfo:
    """What the profile was measured with.  Tuples of four hold one value for each Bayer site, row by row."""
    camera: str
    bitdepth: int
    binning: int
    offset: float
    white_balance: tuple
    gain_high: float            # reference gain of OFFSET_HIGH and DARKRATE
    gain_low: float             # reference gain of OFFSET_LOW, None without a switch
    switch_gain: float          # first gain on the high side, None without a switch
    temperature: float          # reference temperature, Celsius
    energy: float               # temperature constant, eV
    rate_low: float             # dark rate below the switch relative to above it
    pedestal: tuple             # part of the black level that does not grow with gain
    counts_per_electron: tuple  # at gain_high
    sky_noise: float            # at gain_high and max_exposure
    max_exposure: float
    gain_scale: str = 'decibel'     # how the camera counts gain; the gains above are in steps of 0.1 dB
    light_loss: float = None        # how much hot pixels weaken under light, None if not measured
    light_power: float = None       # how fast that loss grows with the light


KEYWORDS = {
    'camera': 'INSTRUME', 'bitdepth': 'BITDEPTH', 'binning': 'XBINNING', 'offset': 'OFFSET', 'white_balance': 'WB',
    'gain_high': 'GAINHIGH', 'gain_low': 'GAINLOW', 'switch_gain': 'GAINSW', 'temperature': 'TEMPREF',
    'energy': 'ENERGY', 'rate_low': 'RATELOW', 'pedestal': 'PEDEST', 'counts_per_electron': 'CNTELE',
    'sky_noise': 'SKYNOISE', 'max_exposure': 'EXPMAX', 'gain_scale': 'GAINUNIT',
    'light_loss': 'LIGHTAMT', 'light_power': 'LIGHTPOW',
}
TUPLES = {'white_balance': 2, 'pedestal': 4, 'counts_per_electron': 4}
OPTIONAL = ('gain_low', 'switch_gain', 'light_loss', 'light_power')     # not in every file


class SensorProfile:

    def __init__(self, info, offset_high=None, darkrate=None, offset_low=None, deviation=None, stability=None, reliability=None, dq=None, pixels=None):
        self.info = info
        self.offset_low = offset_low
        self.offset_high = offset_high
        self.darkrate = darkrate
        self.deviation = deviation
        self.stability = stability
        self.reliability = reliability
        self.dq = dq
        self.pixels = numpy.empty(0, PIXEL_DTYPE) if pixels is None else pixels


    @property
    def mask(self):
        """Pixels that cannot be trusted.  Steady hot pixels are not among them."""
        return (self.dq & DQ_MASKED) != 0


    def dark(self, exposure, gain, temperature, picture=None):
        """The dark for one picture, in camera counts.  Gain is the camera's own setting.

        Hot pixels add less signal under a bright sky.  With the picture itself, before any dark was
        subtracted, a profile that holds the light values allows for that.
        """
        i = self.info
        gain = tenth_decibels(gain, i.gain_scale)
        low = i.switch_gain is not None and gain < i.switch_gain
        offset, reference = (self.offset_low, i.gain_low) if low else (self.offset_high, i.gain_high)

        rate = exposure * gain_factor(gain, i.gain_high) * warmth_factor(temperature, i.temperature, i.energy)
        if low:
            rate *= i.rate_low

        growth = gain_factor(gain, reference)
        dark = self.darkrate * numpy.float32(rate)
        if picture is not None and i.light_loss is not None and i.light_power is not None:
            black = self._add_offset(numpy.zeros_like(dark), offset, growth)
            dark *= self._light_factor(picture, black, gain)

        return self._add_offset(dark, offset, growth)


    def _add_offset(self, dark, offset, growth):
        """Add what a pixel holds without any dark signal, in place."""
        dark += offset * numpy.float32(growth)
        for n in range(4):
            dark[n // 2::2, n % 2::2] += numpy.float32(self.info.pedestal[n] * (1.0 - growth))
        return dark


    def _light_factor(self, picture, black, gain):
        """What is left of each pixel's dark signal under the light around it: 1 in the dark, less when bright.

        Light is counted as a share of the full range at gain 0, so it does not depend on the gain.
        """
        i = self.info
        light = surroundings(numpy.subtract(picture, black, dtype=numpy.float32))
        numpy.maximum(light, 0, out=light)
        light *= numpy.float32(1.0 / ((2 ** i.bitdepth - 1) * gain_factor(gain, 0)))
        return numpy.exp(numpy.float32(-i.light_loss) * light ** numpy.float32(i.light_power))


    def mismatch(self, bitdepth, binning, offset, white_balance, shape):
        """Why this profile does not fit a picture, or None when it does.

        The caller picks a profile of the right camera: the name in a picture's header can be a custom one.
        """
        i = self.info
        for name, mine, theirs in (
            ('bitdepth', i.bitdepth, bitdepth),
            ('binning', i.binning, binning),
            ('offset', i.offset, offset),
            ('white balance', tuple(i.white_balance), tuple(white_balance)),
            ('shape', self.darkrate.shape, tuple(shape)),
        ):
            if mine != theirs:
                return '{0:s} is {1}, measured with {2}'.format(name, theirs, mine)

        return None


    def merge_flags(self, old):
        """Keep every bad pixel an earlier profile found, and its light values: a covered camera cannot measure those."""
        if self.info.light_loss is None and self.info.light_power is None:
            self.info.light_loss, self.info.light_power = old.info.light_loss, old.info.light_power

        kept = old.dq & DQ_MASKED
        added = (kept & ~self.dq) != 0

        self.dq = self.dq | kept
        self.reliability = numpy.minimum(self.reliability, numpy.where(kept != 0, old.reliability, 1.0)).astype(numpy.float32)

        if len(old.pixels):
            self.pixels = numpy.concatenate([self.pixels, old.pixels[added[old.pixels['Y'], old.pixels['X']]]])


    def write(self, target):
        """Write to a file object, or to a path without ever leaving a partial file there."""
        self._write(self._hdus(), target)


    def write_mask(self, target):
        """Write only the mask, for other programs: 1 for a pixel that cannot be trusted."""
        hdu = fits.PrimaryHDU(self.mask.astype(numpy.uint8))
        hdu.header['INSTRUME'] = self.info.camera
        hdu.header['XBINNING'] = self.info.binning
        hdu.header['IMAGETYP'] = 'Bad Pixel Mask'
        self._write(fits.HDUList([hdu]), target)


    @staticmethod
    def _write(hdus, target):
        if not isinstance(target, (str, os.PathLike)):
            hdus.writeto(target)
            return

        target = Path(target)
        fd, name = tempfile.mkstemp(dir=target.parent, prefix=target.name, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w+b') as f:
                hdus.writeto(f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(name, 0o644)
            os.replace(name, target)
        except BaseException:
            os.unlink(name)
            raise


    def _hdus(self):
        primary = fits.PrimaryHDU()
        primary.header['PROFVER'] = FORMAT_VERSION
        for f in fields(SensorInfo):
            value = getattr(self.info, f.name)
            if f.name in TUPLES:
                for n, v in enumerate(value):
                    primary.header['{0:s}{1:d}'.format(KEYWORDS[f.name], n)] = v
            elif value is not None:
                primary.header[KEYWORDS[f.name]] = value

        hdus = fits.HDUList([primary])
        for name, step in LAYERS.items():
            data = getattr(self, name.lower())
            if data is None:
                continue
            if step is None:
                hdus.append(fits.CompImageHDU(data, name=name, compression_type='GZIP_2', quantize_level=0.0))
            else:
                # a negative level is an absolute step
                hdus.append(fits.CompImageHDU(data, name=name, compression_type='RICE_1', quantize_level=-step, quantize_method=-1))
        hdus.append(fits.BinTableHDU(self.pixels, name='PIXELS'))
        return hdus


    @classmethod
    def read(cls, source, layers=None):
        """Read a profile.  Naming the layers needed saves time and memory; the others are None."""
        with fits.open(source, memmap=False) as hdus:
            header = hdus[0].header
            if header.get('PROFVER') != FORMAT_VERSION:
                raise ValueError('Not a sensor file, or an unknown version: {0}'.format(header.get('PROFVER')))

            info = {}
            for f in fields(SensorInfo):
                key = KEYWORDS[f.name]
                if f.name in TUPLES:
                    info[f.name] = tuple(header['{0:s}{1:d}'.format(key, n)] for n in range(TUPLES[f.name]))
                elif f.name in OPTIONAL:
                    info[f.name] = header.get(key)
                else:
                    info[f.name] = header[key]

            present = [h.name for h in hdus]
            data = {
                name.lower(): numpy.array(hdus[name].data)
                for name in LAYERS
                if name in present and (layers is None or name in layers)
            }
            for name in LAYERS if layers is None else layers:
                absent = name == 'OFFSET_LOW' and info['switch_gain'] is None
                if not absent and getattr(data.get(name.lower()), 'ndim', 0) != 2:
                    raise ValueError('The sensor file is damaged: {0:s} is missing'.format(name))

            if layers is None:
                data['pixels'] = numpy.array(hdus['PIXELS'].data).astype(PIXEL_DTYPE)

        return cls(SensorInfo(**info), **data)
