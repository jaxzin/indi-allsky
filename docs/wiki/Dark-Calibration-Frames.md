# Dark calibration frames

**On this page:** [General information](#general-information) · [Web interface](#using-the-web-interface) · [Command line](#using-darkspy) · [Sensor profile](#synthetic-darks-from-a-sensor-profile)

<a id="general"></a>

## General information

Dark frames record the sensor's noise with all light blocked. indi-allsky automates their capture and processing, combining several source images into a **master dark** and a **bad pixel map** to help correct noise and hot pixels. Together, these form a **master set**.

You can build a library through the web interface or use the original `darks.py` command-line tool. Both support average stacking and sigma clipping, which removes outliers before averaging.

> **Before capturing darks:** Cover the lens with something thick enough to block **all light**. Uncover the camera when the run ends.

### RAW mode

Use RAW, unprocessed camera output whenever possible. JPEG, PNG and other RGB sources are less suitable for dark calibration, but **both tools support them**, including cameras such as IP webcams that cannot provide RAW data.

| Source | Stacking method |
| --- | --- |
| RAW | Sigma clipping or average |
| JPEG, PNG or other RGB data | Average only |

#### Altair & Touptek

These drivers start color cameras in INDI_RGB mode by default. Change the camera configuration to INDI_RAW mode.

[Configure Altair & Touptek RAW mode](https://github.com/aaronwmorris/indi-allsky/wiki/INDI-custom-config#touptek--altair-raw-mode)

#### Canon DSLR

Canon cameras normally start in JPEG mode. Set them to RAW mode for dark calibration.

[Configure Canon resolution and RAW mode](https://github.com/aaronwmorris/indi-allsky/wiki/INDI-custom-config#canon-resolution-and-raw-mode)

### Temperature and cooling

For controlled cooling, a 3–6 foot USB cable lets you place the camera in a refrigerator or freezer while keeping the computer at room temperature. If the camera cools too quickly, wrap it in a single layer of plastic freezer bag to slow the cooling.

### Use the library during normal capture

Under **Config → Image**, **Apply Dark Calibration Frames** enables dark subtraction. **Apply Bad Pixel Map Frames** is optional for pulsing pixels. Image processing selects compatible active masters with the nearest available temperature.

**Synthetic Darks from Sensor Profile** makes a synthetic dark for the exact gain, exposure and temperature of each picture instead. It needs one short capture run; see [Synthetic darks from a sensor profile](#synthetic-darks-from-a-sensor-profile).

### Importing existing dark frames & bad pixel maps

You can import master darks and bad pixel maps created externally or restored from a backup using [indi-allsky-ctl](indi-allsky-ctl):

```bash
sudo indi-allsky-ctl import-darks
```

From a git checkout:

```bash
source virtualenv/indi-allsky/bin/activate && ./misc/import_darks_frames.py
```

---

## Using the web interface

Open **Info → Dark Library → Library Builder** with your local camera selected. Capture and library changes require the same permissions as saving configuration.

> **Keep indi-allsky running.** The builder pauses normal capture for you.

### Build your first library

#### 1. Temperature

Choose the allowed difference for matching existing masters. The temperature comes from the camera sensor. If a temperature script is set in the configuration, its value is used instead, for images as well as for darks.

- Readings update after camera exposures.
- Cooler targets come from **Config → Camera**.
- Cameras without a temperature sensor can still build a library using the existing no-sensor matching.

#### 2. Recommendation

Review the suggested plan and existing coverage. The builder uses your configured capture modes, gains, exposures, binning and image depth. It handles fixed gain, automatic gain, cameras with specific gain choices, and cameras without gain control.

**For a first run, keep the recommendation.**

#### 3. Capture

Review the estimated time and storage. Fully cover the camera, tick **The camera is fully covered**, and select **Start dark capture**.

### During capture

The current normal exposure finishes before dark capture begins. Progress shows capture, cooldown waits and processing.

**Cancel capture** keeps completed master sets and discards the current partial set. Cancellation may wait for a camera operation to finish. Camera settings are restored afterward and normal capture resumes.

### Optional adjustments

Open **Step 3 → Advanced options** to change the plan.

| Setting | What it does |
| --- | --- |
| **Library update** | Add missing sets, replace recommended sets, build or rebuild profiles, or edit the plan manually. |
| **Images per master set** | Default: 10. More source images take longer but reduce noise in the result. |
| **Combine source images** | Use **Average after removing outliers** for RAW, or **Average all images** for RGB data. A simple average is also available for RAW. |
| **Auto-gain spacing** | Finer spacing covers more gain levels, using more time and storage. Applies to continuous auto-gain. |
| **Longest exposure / Exposure interval / Exposure order** | Control the generated exposure list and which end is captured first. The interval is the step between exposure lengths. |

Configured libcamera/MQTT RGB profiles select **Average all images** automatically. For other RGB camera interfaces, select it manually.

#### Custom plans

Choose **Edit the plan manually** and adjust the capture rows.

- Gain and exposure fields each need at least one comma-separated value; for example, exposures `10, 5, 1`.
- Every gain/exposure combination is captured. Keep binning consistent with normal capture.
- **Restore recommended groups** discards manual row edits.

#### Sensor cooldown

Under **Delay between source images**, choose:

| Mode | Cooldown |
| --- | --- |
| **Fixed seconds** | The number of seconds you enter. Default: **0**, meaning no added wait. |
| **Match exposure time** | Waits 10 seconds after a 10-second exposure, for example. |

Cooldown applies after every source image, including the last in each master set. **The final cooldown overlaps creation of the dark and map**; the next set starts when both are finished. The estimated duration includes cooldown.

#### Several temperatures

Set **Run pattern → Repeat as temperature falls** to repeat the night plan after each chosen temperature drop.

- This needs a working temperature sensor and controlled cooling.
- Set **Stop at sensor temperature** to finish after a set at or below that reading, or leave it blank and cancel manually.
- The temperature-drop setting does not control cooling.

### See what the library covers

The map on the **Dark Library** tab shows the darks of the selected camera for its night binning: exposure across, gain up, and a slider for the sensor temperature.

The page opens on the cell that the camera uses now. Select **More details** to see it in the whole map.

- **Color:** green cells have a dark at the selected temperature. Amber is 5 °C away, and red is 15 °C or more. Grey cells have no dark. The number is the difference from the selected temperature. The map and the lists of the library use **Temperature Display** from Config → Camera.
- **Show finer grid** splits the map into smaller cells without numbers. Your browser remembers this choice.
- **Filter by frequency** makes a cell or a temperature more solid the more often pictures of the last 30 days used it.
- **Show synthetic darks** marks with a blue bar where a [synthetic dark](#synthetic-darks-from-a-sensor-profile) is used, because no real dark is within 1 °C. When the setting is off, the switch is called **Preview synthetic darks**. It changes only the map, and needs a measured sensor.
- **Select a cell** to see its darks, or how its synthetic dark is made.

The map ends at the highest exposure and gain in your configuration, or further if you have darks or pictures beyond them.

### Browse and maintain the library

Use **Dark Library** and **Bad Pixel Maps** to inspect stored files. In **Library Maintenance**, browse:

**Camera → Image profile → Temperature → Master sets**

Tick individual sets or combine selections from any level.

| Action | Effect |
| --- | --- |
| **Activate** | Makes selected sets available to image processing. |
| **Deactivate** | Stops their use but keeps the files; you can activate them again. |
| **Delete** | Permanently removes the selected files. Review the preview before confirming. |

Darks and their maps change together. Whole-library controls can activate all inactive sets, deactivate all active sets, or delete all inactive files across cameras.

---

## Using darks.py

The original `darks.py` command-line tool remains available alongside the web builder.

### Acquire dark frames

#### Option A: Debian Package Installations (`indi-allsky-ctl` — Recommended)

On systems installed via the `.deb` package / APT repository, use [`indi-allsky-ctl`](indi-allsky-ctl) to capture dark calibration frames directly without activating virtual environments:

1. Cover your camera lens with an opaque lens cap or cover thick enough to block **all** light.
2. Stop the `indi-allsky` service:
    ```bash
    sudo systemctl stop indi-allsky
    ```
3. Run `indi-allsky-ctl darks` with your chosen algorithm:
    ```bash
    # Use "sigmaclip" if your camera returns 16-bit RAW data (Recommended for RAW cameras)
    sudo indi-allsky-ctl darks sigmaclip

    # Use "average" if your camera returns RGB/JPEG data
    sudo indi-allsky-ctl darks average
    ```
    *(Direct CLI alternative: `/var/lib/indi-allsky/venv/bin/python /usr/share/indi-allsky/darks.py sigmaclip`)*

4. Restart the `indi-allsky` service once dark frame generation completes:
    ```bash
    sudo systemctl start indi-allsky
    ```

---

#### Option B: Git / Source Installations

1. Fully cover the camera lens to block all light.
2. Stop the indi-allsky service:

    ```bash
    systemctl --user stop indi-allsky
    ```

3. Enter the indi-allsky git checkout:

    ```bash
    cd indi-allsky
    ```

4. Activate the Python virtual environment:

    ```bash
    source virtualenv/indi-allsky/bin/activate
    ```

5. Capture and stack the dark frames:

    ```bash
    # Use "sigmaclip" if your camera returns 16-bit RAW data
    ./darks.py sigmaclip

    # Use "average" if your camera returns RGB data
    ./darks.py average
    ```
1. Restart the capture service:
    ```
    systemctl --user start indi-allsky
    ```

---

The tool generates darks in 5-second increments at the configured gains for night, moonmode and day. It uses 10 source images for each master; change this with `--Count`.

| Maximum exposure | Approximate time to generate master darks |
| --- | --- |
| 15s | 20 minutes |
| 30s | 45 minutes |
| 45s | 1.5 hours |
| 60s | 2.5 hours |

### Options

| Command | What it does |
| --- | --- |
| `sigmaclip` | Capture and stack darks using sigma clipping |
| `average` | Capture and stack darks using average values |
| `tempaverage` | Capture a set at each 5°C temperature drop, using average stacking |
| `tempsigmaclip` | Capture a set at each 5°C temperature drop, using sigma clipping |
| `profile` | Capture a [sensor profile](#synthetic-darks-from-a-sensor-profile), from which synthetic darks for all settings are made |
| `flush` | Delete the dark frames, bad pixel maps and sensor profiles of one camera (see `--flush_id`) |

### Overrides

| Option | What it changes | Default |
| --- | --- | --- |
| `--Count` | Number of source images to stack for each exposure length | 10 |
| `--Time_delta` | Step between exposure lengths | 5 seconds |
| `--temp_delta` | Temperature drop between sets | 5°C |
| `--no-daytime` | Disable daytime dark capture | — |
| `--no-reverse` | Start with the shortest exposure instead of the longest | — |
| `--bitmax` | Bits the camera really delivers, if fewer than the image file uses (for example 12-bit data in a 16-bit file). Used to find bad pixels. | 0 (use the image depth) |
| `--gains` | Use a list of gains instead of those in the configuration | — |
| `--flush_id` | ID of the camera whose files `flush` deletes | 1 |

### Temperature calibrated darks

**Debian Package Installations:**
```bash
sudo indi-allsky-ctl darks tempsigmaclip
```

**Git / Source Installations:**
```bash
./darks.py tempsigmaclip
```

Use `tempaverage` or `tempsigmaclip` to capture a full set at each 5°C decrease, with exposure lengths in 5-second increments. Daytime dark capture is automatically disabled in these modes.

1. As soon as you place the covered camera in the freezer, run the command above for your installation (or use `tempaverage` instead of `tempsigmaclip`).
2. The tool captures the first set at the initial temperature.
3. It waits for a 5°C drop, then captures another set. This repeats until the camera reaches equilibrium with the freezer.
4. At the minimum temperature, stop the program manually with **Ctrl+C**.

If cooling was too fast, use the [cooling guidance](#temperature-and-cooling) above. Flush the darks and let the camera return to room temperature before restarting.

### Removing dark frames

The `flush` command deletes all dark frames, bad pixel maps and sensor profiles of one camera. It uses camera ID 1 unless you add `--flush_id`. To remove files of several cameras, use **Library Maintenance** in the web interface.

**Debian Package Installations:**
```bash
sudo indi-allsky-ctl darks flush
# Or alias:
sudo indi-allsky-ctl flush-darks
```

**Git / Source Installations:**
```bash
# navigate to indi-allsky git checkout folder
cd indi-allsky
source virtualenv/indi-allsky/bin/activate
./darks.py flush
```

---

## Synthetic darks from a sensor profile

A dark library needs a set of darks for every gain, exposure and temperature. A **sensor profile** needs one capture run: about 36 minutes of exposures, and then the calculation. indi-allsky then calculates a matching **synthetic dark** for each picture, whatever its gain, exposure and temperature.

The profile stores how each pixel starts (its offset) and how fast its dark signal grows. It also lists the pixels that cannot be corrected reliably.

### Before you start

| You need | Why |
| --- | --- |
| Raw 16-bit images from a camera with adjustable gain | RGB, JPEG and 8-bit images cannot be used. |
| A sensor temperature | Dark signal grows quickly with temperature. A [temperature script](#1-temperature) also works. |
| Your normal camera settings | Set offset, white balance, binning and the highest gains **first**. A profile only fits pictures taken with the same offset, white balance and binning. |
| About 2.5 GB of free space for a 12-megapixel camera | The source images are kept in the darks folder during the run and deleted at the end. The finished profile is about 70 MB. |

### Capture what the profile needs

1. **Cover the camera so that no light reaches it.** Use an opaque cap, and add foil or a thick dark cloth around a dome. A light leak becomes part of every synthetic dark. A run at night is safest.
2. **Let the camera get warm.** Run it at the temperature of your warmest nights or a little above, and do not cool it. Hot pixels stand out more in a warm sensor, and synthetic darks are most accurate near the temperature of the run.
3. **Capture the profile.** On the web page, open **Info → Dark Library → Library Builder**, go to **Synthetic Darks**, confirm that the camera is covered, and select **Measure the sensor**. Normal capture pauses and starts again by itself. You can follow the progress there, and cancel. Nothing is saved if you cancel.

    You can also use the command line. Leave the camera alone until the command ends.

    **Debian Package Installations:**
    ```bash
    sudo systemctl stop indi-allsky
    sudo indi-allsky-ctl darks profile
    sudo systemctl start indi-allsky
    ```

    **Git / Source Installations:**
    ```bash
    systemctl --user stop indi-allsky
    cd indi-allsky
    source virtualenv/indi-allsky/bin/activate
    ./darks.py profile
    systemctl --user start indi-allsky
    ```

4. **Uncover the camera.**
5. Under **Config → Image**, enable **Apply Dark Calibration Frames** and **Synthetic Darks from Sensor Profile**, then save.

The log then shows `Synthetic dark` for each picture. If it shows `Cannot make a synthetic dark`, the rest of the line gives the reason.

### What the command captures

You do not choose gains or exposures. The command first looks for a **gain switch**: many sensors change to a quieter circuit above a certain gain, and their darks change with it. This takes about 40 images of 1 second. It then captures these sets:

| Gain | Exposure | Images | What it measures |
| --- | --- | --- | --- |
| Highest gain in your configuration | 30 s | 56 | Dark signal of each pixel, its change with temperature, and pixels that flicker |
| Highest gain in your configuration | 1 s | 10 | Offset of each pixel |
| Just below the gain switch | 60 s | 3 | Dark signal below the switch |
| Just below the gain switch | 1 s | 10 | Offset below the switch |
| Lowest gain of the camera | 1 s | 10 | The part of the offset that does not change with gain |

A camera without a gain switch skips the two sets below the switch. Exposures are shorter if the camera cannot expose that long.

The web page uses the binning of your night images and the full bit depth of the image files. Use the command line if your camera needs another binning or `--bitmax`.

`--Binning` and `--bitmax` work as for the other commands. The options that plan a dark library, such as `--Count`, `--Time_delta` and `--gains`, have no effect.

### Which dark a picture gets

With **Synthetic Darks from Sensor Profile** enabled, indi-allsky uses the first of these that fits:

1. A real master dark with the same gain and exposure, within 1°C.
2. A synthetic dark, calculated from the newest sensor profile.
3. The nearest master dark, as without this setting.

A picture with a synthetic dark does not use a bad pixel map. **Fix Calibration Pin Holes** still works.

### Hot pixels under a bright sky

Hot pixels add less signal when the sky around them is bright. A synthetic dark then takes away too much and leaves small dark specks. A profile can hold two optional values that correct this:

| Value in the profile's FITS header | Meaning |
| --- | --- |
| `LIGHTAMT` | How much hot pixels weaken under light |
| `LIGHTPOW` | How fast that loss grows with the light |

The hot part of the dark is multiplied by `exp(-LIGHTAMT × light^LIGHTPOW)`. `light` is the brightness around the pixel above the black level, as a share of the full range at gain 0.

No command sets these values yet. `darks.py profile` cannot measure them, because the camera is covered. It leaves them out, or keeps the ones in the previous profile of the same camera. Without them, the synthetic dark has no such correction.

The values have been measured on one camera only. Whether they fit another camera is not known.

### When to capture again

Capture a new profile after you change the camera, offset, white balance, binning or temperature script, or raise the highest gain. The newest profile is used. Repeating the run also finds more flickering pixels: the new profile keeps the unreliable pixels that earlier profiles of the same camera found.

### The mask of unreliable pixels

Each run also writes `profilemask_….fit` beside the profile in the `darks` folder. Pixels with a value other than 0 flicker, fill up or do not follow the calculation. Hot pixels that can be corrected are not in it. indi-allsky only creates this mask. It does not repair or hide those pixels.

### Limits

- The correction for a bright sky was measured on one camera, a ZWO ASI676MC. It leaves fewer dark specks, but more hot pixels stay slightly bright.
- The method was tested on real images of a ZWO ASI676MC, whose gain is in steps of 0.1 dB. The command measures the gain unit and also supports cameras with linear gain, but that has only been tested with simulated images.
- Accuracy drops as the sensor gets further from the temperature of the run. If you need the best result at one setting, add a real master dark for it.
