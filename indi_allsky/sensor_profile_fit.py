"""Fit a sensor profile to a few sets of darks.

The method is the per-pixel straight line of the Roman Coronagraph pipeline (corgidrp, calibrate_darks_lsq), extended with
a temperature term, a gain switch and black levels matched for each frame and each Bayer site.
"""

from dataclasses import dataclass

import numpy

from .sensor_profile import (
    BOLTZMANN_EV, DQ_FULL, DQ_HOT, DQ_MASKED, DQ_MISSED, DQ_UNSTABLE, KELVIN, PIXEL_DTYPE,
    SensorInfo, SensorProfile, gain_factor, per_site, tenth_decibels, warmth_factor,
)


DEFAULT_ENERGY = 0.62       # eV, half the band gap of silicon plus the growth with temperature
MIN_TEMPERATURE_SPAN = 3.0  # degrees within one set, below which the default is kept
SKY_LIMIT = 5.0             # times the sky noise: a smaller jump or miss disappears in the picture
NOISE_LIMIT = 5.0           # times a pixel's own noise: a miss or a hit
FULL_FRACTION = 0.98
MIN_WARM_PIXELS = 50
WARM_LIMIT = 6.0            # times the read noise: warm enough to measure noise and dark rates
ENERGY_LIMIT = 9.0          # times the read noise: warm enough to follow with temperature

GAIN_TOLERANCE = 1.5        # factor between the measured response to gain and the one a scale predicts

# Jump, in units of its own noise, that a steady pixel passes once in a million
FLICKER_FRAMES = (10, 20, 40, 60, 120, 300)
FLICKER_THRESHOLDS = (5.49, 5.95, 6.33, 6.52, 6.97, 7.54)


@dataclass
class DarkSet:
    """Darks taken at one exposure and gain, as the camera counts it.  Frames are 2D arrays, or anything that returns rows when sliced."""
    exposure: float
    gain: float
    temperatures: list
    frames: list


def flicker_threshold(count):
    """Straight line in the logarithm of the count, continued past both ends of the table."""
    x = numpy.log(FLICKER_FRAMES)
    n = int(numpy.clip(numpy.searchsorted(x, numpy.log(count)), 1, len(x) - 1))
    slope = (FLICKER_THRESHOLDS[n] - FLICKER_THRESHOLDS[n - 1]) / (x[n] - x[n - 1])
    return float(FLICKER_THRESHOLDS[n - 1] + slope * (numpy.log(count) - x[n - 1]))


def black_levels(frame):
    """Median at each Bayer site."""
    levels = []
    for n in range(4):
        counts = numpy.bincount(numpy.asarray(frame[n // 2::2, n % 2::2]).ravel())
        levels.append(float(numpy.searchsorted(counts.cumsum(), counts.sum() / 2.0)))
    return levels


def _median_variance_bias(count):
    """Median of a variance estimated from this many frames, relative to the true one."""
    k = count - 1
    return (1.0 - 2.0 / (9.0 * k)) ** 3


class _Set:
    """One set of darks, levelled, scaled to its mean warmth and averaged without particle hits."""

    def __init__(self, dark_set, info):
        self.source = dark_set
        self.exposure = float(dark_set.exposure)
        self.count = len(dark_set.frames)
        if self.count < 3 or self.count != len(dark_set.temperatures):
            raise ValueError('A set needs at least three frames, each with a temperature')

        self.info = info
        self.levels = numpy.array([black_levels(f) for f in dark_set.frames], numpy.float32)
        self.level = self.levels.mean(axis=0)
        self.temperatures = numpy.array(dark_set.temperatures, float)
        self.read_variance = None

    @property
    def gain(self):
        return tenth_decibels(self.source.gain, self.info.gain_scale)

    @property
    def low(self):
        return self.info.switch_gain is not None and self.gain < self.info.switch_gain

    def set_energy(self, energy):
        warmth = warmth_factor(self.temperatures, self.info.temperature, energy)
        self.warmth = float(warmth.mean())
        self.scale = (self.warmth / warmth).astype(numpy.float32)
        # signal expected from a dark rate of one
        self.x = self.exposure * gain_factor(self.gain, self.info.gain_high) * self.warmth

    def short_share(self, short):
        return short.exposure / (self.exposure - short.exposure)

    def rows(self, start, stop, scaled=True):
        """Levelled frames, and the raw median, for a strip that starts on an even row."""
        raw = numpy.stack([numpy.asarray(f[start:stop]) for f in self.source.frames])
        data = raw.astype(numpy.float32)
        for n in range(4):
            data[:, n // 2::2, n % 2::2] -= self.levels[:, n, None, None]
        if scaled:
            data *= self.scale[:, None, None]
        return data, raw

    def noise(self, signal):
        """Expected noise of one frame at each pixel."""
        factor = gain_factor(self.gain, self.info.gain_high)
        variance = per_site(self.read_variance, signal.shape)
        variance += per_site([v * factor for v in self.info.counts_per_electron], signal.shape) * numpy.maximum(signal, 0)
        return numpy.sqrt(variance)


def _strips(height, strip):
    strip = max(2, strip - strip % 2)
    return [(n, min(n + strip, height)) for n in range(0, height, strip)]


def _fit_energy(dark_set, offset_set, height, strip, full):
    """Temperature constant from the warm-up within the longest set at the highest gain, from its steady hot pixels."""
    if numpy.ptp(dark_set.temperatures) < MIN_TEMPERATURE_SPAN:
        return DEFAULT_ENERGY

    t = -1.0 / (BOLTZMANN_EV * (dark_set.temperatures + KELVIN))
    t = (t - t.mean()).astype(numpy.float32)
    slopes = []
    for start, stop in _strips(height, strip):
        data, raw = dark_set.rows(start, stop, scaled=False)
        base = numpy.median(offset_set.rows(start, stop, scaled=False)[0], axis=0)
        middle = numpy.median(data, axis=0)
        read_noise = numpy.sqrt(numpy.median(data.var(axis=0, ddof=1)[middle <= 0]))
        use = (middle > ENERGY_LIMIT * read_noise) & (raw.max(axis=0) < full)
        signal = data[:, use] - base[use]
        # the short set holds a little of the same signal
        signal += numpy.median(signal, axis=0) * dark_set.short_share(offset_set)
        signal = signal[:, (signal > 0).all(axis=0)]
        slopes.append((t[:, None] * numpy.log(signal)).sum(axis=0) / (t ** 2).sum())

    slopes = numpy.concatenate(slopes)
    if len(slopes) < MIN_WARM_PIXELS:
        return DEFAULT_ENERGY
    return float(numpy.median(slopes))


def _measure_noise(sets, reference, info, height, strip, full):
    """Read noise of each set, and counts per electron from how noise grows with level."""
    samples = [None] * 4
    for s in sets:
        variances = [[] for _ in range(4)]
        warm = [[] for _ in range(4)]
        for start, stop in _strips(height, strip):
            data, raw = s.rows(start, stop)
            variance, mean = data.var(axis=0, ddof=1), data.mean(axis=0)
            usable = raw.max(axis=0) < full
            for n in range(4):
                site = numpy.s_[n // 2::2, n % 2::2]
                v, m, u = variance[site], mean[site], usable[site]
                # the median pixel has a mean of zero, so this keeps the ordinary half
                variances[n].append(v[m <= 0])
                if s is reference:
                    warm[n].append(numpy.stack([v[u & (m > 0)], m[u & (m > 0)]]))
        bias = _median_variance_bias(s.count)
        s.read_variance = [float(numpy.median(numpy.concatenate(v))) / bias for v in variances]
        if s is reference:
            for n in range(4):
                v, m = numpy.concatenate(warm[n], axis=1)
                samples[n] = numpy.stack([v, m])[:, m > WARM_LIMIT * numpy.sqrt(s.read_variance[n])]

    factor = gain_factor(reference.gain, info.gain_high)
    bias = _median_variance_bias(reference.count)
    result = []
    for n in range(4):
        v, m = samples[n]
        if len(v) < MIN_WARM_PIXELS:
            raise ValueError('Too few warm pixels to measure the counts per electron: use a warmer sensor')
        result.append(float(max(0.0, numpy.median((v / bias - reference.read_variance[n]) / m)) / factor))
    return tuple(result)


def _hits(data, middle, noise):
    """Where the highest frame is a particle hit: far above the median, and the only one that is."""
    second, highest = numpy.partition(data, len(data) - 2, axis=0)[-2:]
    limit = middle + NOISE_LIMIT * noise
    return (highest > limit) & (second <= limit), highest


def _average(s, data):
    """Mean without particle hits, and its error."""
    middle = numpy.median(data, axis=0)
    noise = s.noise(middle)
    hit, highest = _hits(data, middle, noise)
    total = data.sum(axis=0) - numpy.where(hit, highest, 0)
    count = s.count - hit
    return total / count, noise / numpy.sqrt(count)


def _line(sets, means, weights, x):
    """Weighted straight line with one offset for each side of the switch and one shared rate."""
    sxx = sxy = 0
    centres = {}
    for low in (False, True):
        side = [n for n, s in enumerate(sets) if s.low == low]
        if not side:
            continue
        w = sum(weights[n] for n in side)
        xm = sum(weights[n] * x[n] for n in side) / w
        ym = sum(weights[n] * means[n] for n in side) / w
        sxx = sxx + sum(weights[n] * (x[n] - xm) ** 2 for n in side)
        sxy = sxy + sum(weights[n] * (x[n] - xm) * (means[n] - ym) for n in side)
        centres[low] = (xm, ym)
    rate = sxy / sxx
    return rate, {low: ym - rate * xm for low, (xm, ym) in centres.items()}


def _choose_sets(sets):
    """The sets on each side of the switch for the line, and the one at the lowest gain for the pedestal."""
    high = [s for s in sets if not s.low]
    top = max(s.gain for s in high) if high else None
    high = [s for s in high if s.gain == top]
    if len({s.exposure for s in high}) < 2:
        raise ValueError('The highest gain needs sets at two exposures')

    low = [s for s in sets if s.low]
    if low:
        near = max(s.gain for s in low)
        low = [s for s in low if s.gain == near]
    if any(s.info.switch_gain is not None for s in high) and len({s.exposure for s in low}) < 2:
        raise ValueError('The gain just below the switch needs sets at two exposures')

    side = low or high
    lowest = min(sets, key=lambda s: (s.gain, s.exposure))
    if lowest.gain >= side[0].gain:
        raise ValueError('A set at the lowest gain is needed for the black level')
    return high, low, lowest


def _measure_gain_scale(sets, main, height, strip, full):
    """Whether the camera counts gain in steps of 0.1 dB or as a plain ratio, from how its hot pixels respond."""
    lowest = min(sets, key=lambda s: (s.source.gain, s.exposure))
    low, high = lowest.source.gain, main.source.gain
    if low >= high:
        raise ValueError('A set at the lowest gain is needed for the black level')

    sxx = sxy = 0.0
    count = 0
    for start, stop in _strips(height, strip):
        data, raw = main.rows(start, stop, scaled=False)
        signal = numpy.median(data, axis=0)
        read_noise = numpy.sqrt(numpy.median(data.var(axis=0, ddof=1)[signal <= 0]))
        warm = (signal > ENERGY_LIMIT * read_noise) & (raw.max(axis=0) < full)
        response = lowest.rows(start, stop, scaled=False)[0].mean(axis=0)
        for n in range(4):
            # a black level is only as fine as the camera's counts, too coarse for the few counts expected here
            site = numpy.s_[n // 2::2, n % 2::2]
            response[site] -= response[site][signal[site] <= 0].mean()
        sxx += float((signal[warm].astype(float) ** 2).sum())
        sxy += float((signal[warm].astype(float) * response[warm]).sum())
        count += int(warm.sum())
    if count < MIN_WARM_PIXELS:
        raise ValueError('Too few warm pixels to measure how the camera counts gain: use a warmer sensor')

    warmth = [float(warmth_factor(s.temperatures, 0.0, DEFAULT_ENERGY).mean()) for s in (lowest, main)]
    measured = sxy / sxx * main.exposure * warmth[1] / (lowest.exposure * warmth[0])

    expected = {'decibel': gain_factor(low, high)}
    if low > 0:
        expected['linear'] = low / high
    misses = {k: abs(numpy.log(max(measured, 1e-9) / v)) for k, v in expected.items()}
    scale = min(misses, key=misses.get)
    if misses[scale] > numpy.log(GAIN_TOLERANCE):
        raise ValueError(
            'The camera counts gain in an unknown way: gain {0} is {1:0.4f} times as strong as gain {2}'.format(low, measured, high))
    return scale


def fit_sensor_profile(dark_sets, sky_level, max_exposure, switch_gain=None, full_level=None, strip=64, **camera):
    """Fit a profile.

    sky_level is how far a dark night sky lies above black at the longest exposure and the highest gain, in counts.
    full_level is the highest count the camera can return, when that is less than its bit depth allows.
    camera takes the camera, bitdepth, binning, offset and white_balance the darks were taken with.
    """
    height, width = numpy.asarray(dark_sets[0].frames[0]).shape
    full = FULL_FRACTION * (full_level or 2 ** camera['bitdepth'] - 1)

    main = max(dark_sets, key=lambda s: (s.gain, len(s.frames) * s.exposure))
    info = SensorInfo(
        gain_high=0.0, gain_low=None, switch_gain=None,
        temperature=round(float(numpy.mean(main.temperatures)), 2), energy=DEFAULT_ENERGY, rate_low=1.0,
        pedestal=(0.0,) * 4, counts_per_electron=(0.0,) * 4, sky_noise=0.0, max_exposure=float(max_exposure),
        **camera,
    )
    sets = [_Set(s, info) for s in dark_sets]
    info.gain_scale = _measure_gain_scale(sets, next(s for s in sets if s.source is main), height, strip, full)
    info.gain_high = tenth_decibels(main.gain, info.gain_scale)
    if switch_gain is not None:
        info.switch_gain = tenth_decibels(switch_gain, info.gain_scale)
    high, low, lowest = _choose_sets(sets)
    fitted = high + low

    long_high = max(high, key=lambda s: s.exposure)
    if long_high.count < 5:
        raise ValueError('The long set at the highest gain needs at least five frames')
    short_high = min(high, key=lambda s: s.exposure)
    info.energy = round(_fit_energy(long_high, short_high, height, strip, full), 3)
    for s in sets:
        s.set_energy(info.energy)
    info.counts_per_electron = _measure_noise(fitted, long_high, info, height, strip, full)
    # the read noise of the darks and the shot noise of the sky
    info.sky_noise = round(float(numpy.sqrt(
        numpy.mean(long_high.read_variance) + max(0.0, sky_level) * numpy.mean(info.counts_per_electron))), 1)

    if low:
        info.gain_low = low[0].gain

    # First pass: averages, and how much weaker the dark rate is below the switch
    shape = (height, width)
    means = numpy.empty((len(fitted),) + shape, numpy.float32)
    errors = numpy.empty_like(means)
    is_full = numpy.zeros(shape, bool)
    for start, stop in _strips(height, strip):
        rows = numpy.s_[start:stop]
        for n, s in enumerate(fitted):
            data, raw = s.rows(start, stop)
            means[n][rows], errors[n][rows] = _average(s, data)
            is_full[rows] |= numpy.median(raw, axis=0) >= full

    x = [s.x for s in fitted]
    if low:
        info.rate_low = round(_rate_low(fitted, means, x, is_full, low), 4)
        x = [v * info.rate_low if s.low else v for s, v in zip(fitted, x)]

    # The camera subtracts its own idea of the dark signal, so the black level itself changes with exposure
    drift = (long_high.level - short_high.level) / (long_high.x - short_high.x)
    level = {False: short_high.level - drift * short_high.x}
    near = short_high
    if low:
        near = min(low, key=lambda s: s.exposure)
        level[True] = near.level - drift * near.x * info.rate_low
    # and the part that does not grow with gain comes from two gains on the same side
    growth = gain_factor(lowest.gain, near.gain)
    lowest_level = lowest.level - drift * lowest.x * info.rate_low
    info.pedestal = tuple(float(v) for v in (lowest_level - growth * level[near.low]) / (1.0 - growth))

    # The line itself, and what it misses
    rate, offsets = _line(fitted, means, [1.0 / e ** 2 for e in errors], x)
    dq = numpy.zeros(shape, numpy.uint16)
    deviation = numpy.zeros(shape, numpy.float32)
    pixels = []
    if len(fitted) > 1 + len(offsets):
        for n, s in enumerate(fitted):
            miss = numpy.abs(means[n] - offsets[s.low] - rate * x[n])
            relative = miss / errors[n]
            limit = SKY_LIMIT * info.sky_noise * numpy.sqrt(s.exposure / max_exposure) * gain_factor(s.gain, info.gain_high)
            bad = (miss > limit) & (relative > NOISE_LIMIT) & ~is_full
            dq[bad] |= DQ_MISSED
            pixels.append(_pixel_rows(bad, DQ_MISSED, s, means[n], means[n], info))
            deviation = numpy.maximum(deviation, relative)

    # Second pass: jumps, against the noise the line predicts.  Only the long set can show them: in a short exposure
    # the read noise of many pixels jumps too, and that does not grow with exposure.
    jumps = _Jumps(shape, info)
    for start, stop in _strips(height, strip):
        rows = numpy.s_[start:stop]
        data, _ = long_high.rows(start, stop)
        jumps.add(long_high, data, long_high.noise(rate[rows] * long_high.x), is_full[rows], rows)

    # Hot for the longest exposure at the highest gain
    longest = rate * max_exposure
    is_full |= longest + offsets[False] + per_site(level[False] + drift * max_exposure, shape) >= full
    dq[is_full] |= DQ_FULL
    dq[jumps.unstable] |= DQ_UNSTABLE
    dq[(longest > SKY_LIMIT * info.sky_noise) & ((dq & DQ_MASKED) == 0)] |= DQ_HOT

    reliability = numpy.where(jumps.unstable, jumps.reliability, 1.0).astype(numpy.float32)
    reliability[(dq & (DQ_MISSED | DQ_FULL)) != 0] = 0
    pixels.append(_pixel_rows(is_full, DQ_FULL, long_high, means[fitted.index(long_high)], means[fitted.index(long_high)], info))
    pixels.append(jumps.pixel_rows())

    return SensorProfile(
        info,
        offset_high=(offsets[False] + per_site(level[False], shape)).astype(numpy.float32),
        offset_low=(offsets[True] + per_site(level[True], shape)).astype(numpy.float32) if low else None,
        darkrate=(rate + per_site(drift, shape)).astype(numpy.float32),
        deviation=deviation.astype(numpy.float32),
        stability=jumps.stability,
        reliability=reliability,
        dq=dq,
        pixels=numpy.concatenate(pixels),
    )


def _rate_low(sets, means, x, is_full, low):
    """Median ratio of the dark rates on the two sides, over the hot pixels."""
    rates = {}
    for side in (False, True):
        members = [n for n, s in enumerate(sets) if s.low == side]
        a, b = max(members, key=lambda n: x[n]), min(members, key=lambda n: x[n])
        rates[side] = (means[a] - means[b]) / (x[a] - x[b])
        signal = means[a]
        hot = (signal > WARM_LIMIT * numpy.sqrt(numpy.mean(sets[a].read_variance))) & ~is_full
        rates[side] = (rates[side], hot)
    use = rates[False][1] & rates[True][1]
    if use.sum() < MIN_WARM_PIXELS:
        return 1.0
    return float(numpy.median(rates[True][0][use] / rates[False][0][use]))


def _pixel_rows(where, reason, s, low, high, info):
    y, x = numpy.nonzero(where)
    rows = numpy.zeros(len(y), PIXEL_DTYPE)
    rows['X'], rows['Y'], rows['REASON'] = x, y, reason
    rows['EXPOSURE'], rows['GAIN'] = s.exposure, s.source.gain
    rows['LOW'], rows['HIGH'] = low[where], high[where]
    rows['JUMP_PCT'] = 100.0 * (rows['HIGH'] - rows['LOW']) / numpy.maximum(numpy.abs(rows['LOW']), 1)
    sky = info.sky_noise * numpy.sqrt(s.exposure / info.max_exposure) * gain_factor(s.gain, info.gain_high)
    rows['SKY_RATIO'] = rows['HIGH'] / sky
    return rows


class _Jumps:
    """Pixels that move between levels, judged at the longest exposure the camera uses."""

    def __init__(self, shape, info):
        self.info = info
        self.unstable = numpy.zeros(shape, bool)
        self.reliability = numpy.ones(shape, numpy.float32)
        self.stability = numpy.zeros(shape, numpy.float32)
        self.found = []

    def add(self, s, data, noise, is_full, rows):
        # second lowest and second highest, so one particle hit cannot count as a jump
        ordered = numpy.partition(data, (1, s.count - 2), axis=0)
        low, high = ordered[1], ordered[-2]
        jump = high - low
        # a jump grows in proportion to exposure
        harmless = SKY_LIMIT * self.info.sky_noise * s.exposure / self.info.max_exposure
        limit = numpy.maximum(harmless, flicker_threshold(s.count) * noise)
        bad = (jump > limit) & ~is_full
        self.unstable[rows] = bad
        self.reliability[rows] = numpy.where(bad, limit / numpy.maximum(jump, 1), 1)
        found = _pixel_rows(bad, DQ_UNSTABLE, s, low, high, self.info)
        found['Y'] += rows.start
        self.found.append(found)

        # without the highest frame when it is a hit
        hit, highest = _hits(data, numpy.median(data, axis=0), noise)
        data = numpy.where(hit & (data == highest), numpy.nan, data)
        self.stability[rows] = numpy.nanvar(data, axis=0, ddof=1) / noise ** 2

    def pixel_rows(self):
        return numpy.concatenate(self.found)
