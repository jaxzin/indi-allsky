"""Which darks a sensor profile needs, and the two things measured beforehand: the gain switch and the night sky.

Some sensors have a second amplifier that switches on at a certain gain.  Read noise falls sharply there, so a few very
short darks find it.
"""

import numpy


SHORT_EXPOSURE = 1.0
GAIN_STEP = 20              # 2 dB for a camera that counts in steps of 0.1 dB
GAIN_RATIO = 1.26           # 2 dB for a camera that counts gain as a ratio
WIDE_RANGE = 600            # a wider range than this in steps of 0.1 dB is not found on real cameras
SWITCH_DROP = 0.8           # noise relative to one step before
NOISE_CROP = 1024
DARK_SKY_PERCENTILE = 10
SEARCH_IMAGES = 40          # how many the search for the gain switch usually takes
IMAGE_OVERHEAD = 2.0        # seconds to read and store an image
FIT_SECONDS = 300.0         # on a small computer
PROFILE_TEMP_PREFIX = '.profile-'
NEAR_LONGEST = 0.5          # share of the longest exposure from which a night picture tells about it


def read_noise(first, second):
    """Noise of one frame from the difference of two, which removes everything that does not change."""
    height, width = first.shape
    top, left = max(0, (height - NOISE_CROP) // 2), max(0, (width - NOISE_CROP) // 2)
    crop = numpy.s_[top:top + NOISE_CROP, left:left + NOISE_CROP]
    difference = numpy.asarray(first[crop], numpy.float32) - numpy.asarray(second[crop], numpy.float32)
    difference -= difference.mean()
    for _ in range(3):
        # hot pixels and particle hits are far outside
        difference = difference[numpy.abs(difference) <= 4 * difference.std()]
        difference -= difference.mean()
    return float(difference.std() / numpy.sqrt(2))


def scan_gains(lowest, highest, snap=float):
    """Gains to look at first, about 2 dB apart whichever way the camera counts."""
    gains = [snap(lowest)]
    while gains[-1] < highest:
        steps = []
        if gains[-1] > 0:
            steps.append(gains[-1] * GAIN_RATIO)
        if gains[-1] <= 0 or highest - lowest <= WIDE_RANGE:
            steps.append(gains[-1] + GAIN_STEP)
        gain = snap(min(min(steps), highest))
        # a camera with coarse steps can snap back to where it was
        gains.append(gain if gain > gains[-1] else float(highest))
    return gains


def find_gain_switch(noise, lowest, highest, snap=float):
    """The gains just below and just above the switch, or None when noise never falls.  noise(gain) measures one gain."""
    below, noise_below = None, None
    for gain in scan_gains(lowest, highest, snap):
        measured = noise(gain)
        if below is not None and measured < SWITCH_DROP * noise_below:
            break
        below, noise_below = gain, measured
    else:
        return None

    above, noise_above = gain, measured
    while above - below > (1.0 if lowest <= 0 else 0.01 * above):
        middle = (below + above) / 2.0
        # such cameras cut off fractions, and the profile has to know the gain that was really used
        middle = snap(float(round(middle)) if lowest <= 0 else middle)
        if not below < middle < above:
            break
        measured = noise(middle)
        if measured < numpy.sqrt(noise_below * noise_above):
            above, noise_above = middle, measured
        else:
            below, noise_below = middle, measured
    return below, above


def capture_plan(lowest, highest, below_switch, shortest_exposure, longest_exposure):
    """The sets to take, as (exposure, gain, number of frames)."""
    if highest <= lowest:
        raise ValueError('The highest gain in use is the lowest the camera has, so there is nothing to measure gain with')

    short = max(SHORT_EXPOSURE, shortest_exposure)
    if longest_exposure < 5 * short:
        raise ValueError('The camera cannot expose long enough to measure its dark signal')

    # the long set comes first, while the sensor warms up: that shows how the dark signal follows temperature
    plan = [(min(30.0, longest_exposure), highest, 56), (short, highest, 10)]
    if below_switch is not None:
        plan += [(min(60.0, longest_exposure), below_switch, 3), (short, below_switch, 10)]
    if below_switch is None or lowest < below_switch:
        plan.append((short, lowest, 10))
    return plan


def capture_seconds(plan):
    """About how long the sets of a plan take."""
    return sum(count * (exposure + IMAGE_OVERHEAD) for exposure, _, count in plan)


def plan_before_search(lowest, highest, shortest_exposure, longest_exposure):
    """The most that can be needed while it is not known where the gain switch is, search included.

    Raises a ValueError for a camera or settings a profile cannot be measured with.
    """
    plan = capture_plan(lowest, highest, highest, shortest_exposure, longest_exposure)
    return [(max(SHORT_EXPOSURE, shortest_exposure), highest, SEARCH_IMAGES)] + plan


def dark_sky_level(pictures, highest, max_exposure, target_adu):
    """How bright a dark night sky is at the longest exposure and the highest gain, on a scale of 0 to 255.

    pictures holds (exposure, gain, adu) of recent night pictures.  Without any at the highest gain, the sky there would
    be at least as bright as the exposure control aims for.
    """
    levels = [
        adu * max_exposure / exposure
        for exposure, gain, adu in pictures
        if adu > 0 and gain >= 0.99 * highest and exposure >= NEAR_LONGEST * max_exposure
    ]
    if not levels:
        return float(target_adu)
    return float(min(255.0, numpy.percentile(levels, DARK_SKY_PERCENTILE)))
