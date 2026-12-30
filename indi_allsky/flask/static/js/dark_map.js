'use strict';

// Map of the dark library: exposure across, gain up, and a slider for the sensor temperature.

const DARK_MAP_GREY = 'rgb(189,185,185)';
// All temperatures are in °C, as they are stored. Only the texts use the unit from the configuration.
const DARK_MAP_UNITS = {
    c: {scale: 1, zero: 0, name: '\u00a0°C', mark: '°'},
    f: {scale: 1.8, zero: 32, name: '\u00a0°F', mark: '°'},
    k: {scale: 1, zero: 273.15, name: '\u00a0K', mark: ''},
};
const DARK_MAP_LABELS = 32;    // pixels beside the map
const DARK_MAP_BLUE = 'rgb(48,140,255)';
const DARK_MAP_FINE = {exposure: [2, 5, 10, 20, 30, 60, 120], gain: [0.5, 1, 2, 5, 10, 20, 50, 100, 200], cells: 31, pixels: 7};
const DARK_MAP_COARSE = {exposure: [5, 10, 15, 20, 30, 60, 120, 300, 600], gain: [1, 2, 5, 10, 25, 50, 100, 200, 500, 1000], cells: 21, pixels: 25};
const DARK_MAP_REAL_LIMIT = 1.0001;    // indi-allsky uses a real dark up to 1 °C away when synthetic darks are on

function darkMapAxis(first, top, steps, room) {
    const step = steps.find(value => Math.ceil(top / value - 1e-9) + 1 <= room) || top / Math.max(1, room - 1);
    const count = Math.max(0, Math.ceil(top / step - 1e-9));
    const axis = [first];
    for (let n = 1; n <= count; n++) {
        const value = Number((n * step).toFixed(3));
        if (value > first) axis.push(value);
    }
    return axis;
}

// Round numbers to label, with no more of them than there is room for.
function darkMapLabelStep(axis, room) {
    const top = axis[axis.length - 1];
    const step = axis.length > 2 ? axis[2] - axis[1] : top;
    return [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find(value =>
        value >= step && Math.abs(value / step - Math.round(value / step)) < 1e-6 && top / value <= room) || step;
}

// All cells get the same size, in whole pixels of the screen. Fractions would blur some of them and shift them
// against each other, their bars and the outlines.
function darkMapCellSize(size, count, ratio) {
    const pixel = Number.isInteger(ratio) ? 1 : 1 / ratio;
    return Math.max(1, Math.floor(size / count / pixel + 1e-6)) * pixel;
}

// The gap between cells and the thinner line below a blue bar, both in whole pixels of the screen.
function darkMapGaps(fine, ratio) {
    return {gap: Math.round((fine ? 2 : 3) * ratio) / ratio, line: Math.max(1, Math.floor(ratio)) / ratio};
}

// Values between two steps belong to the next step up.
function darkMapIndex(axis, value) {
    const index = axis.findIndex(edge => value <= edge + 1e-6);
    return index < 0 ? axis.length - 1 : index;
}

// Green at the same temperature, amber 5 °C away, red from 15 °C away.
function darkMapColor(difference) {
    const hues = [[31, 184, 84], [251, 179, 21], [240, 68, 74]];
    const position = difference <= 5 ? difference / 5 : 1 + Math.min(1, (difference - 5) / 10);
    const start = position < 1 ? 0 : 1;
    return 'rgb(' + hues[start].map((from, channel) =>
        Math.round(from + (hues[start + 1][channel] - from) * (position - start))).join(',') + ')';
}

// The factors of SensorProfile.dark() in sensor_profile.py, or null where it cannot make a dark.
function darkMapRecipe(profile, exposure, gain, temperature) {
    if (profile.gain_scale === 'linear' && gain <= 0) return null;
    const level = profile.gain_scale === 'linear' ? 200 * Math.log10(gain) : gain;
    const low = profile.switch_gain !== null && level < profile.switch_gain;
    const gainFactor = Math.pow(10, (level - profile.gain_high) / 200) * (low ? profile.rate_low : 1);
    const heat = Math.exp(-profile.energy / 8.617333e-5 * (1 / (temperature + 273.15) - 1 / (profile.temperature + 273.15)));
    return {gain: gainFactor, heat: heat, total: exposure * gainFactor * heat};
}

function darkMapSetting(profile, level) {
    return Number((profile.gain_scale === 'linear' ? Math.pow(10, level / 200) : level).toFixed(1));
}

function darkMapSigned(value) {
    const rounded = Math.round(value);
    return rounded > 0 ? '+' + rounded : rounded < 0 ? '\u2212' + -rounded : '0';
}

function darkMapDegrees(value, unit) {
    return (value * unit.scale + unit.zero).toFixed(1).replace('-', '\u2212') + unit.name;
}

// A difference between two temperatures, without its sign.
function darkMapSpan(value, unit) {
    return Number((Math.abs(value) * unit.scale).toFixed(1)) + unit.name;
}

function darkMapFactor(value) {
    return '\u00d7\u00a0' + (value < 0.1 ? value.toPrecision(2) : value < 10 ? value.toFixed(2) : value.toFixed(1));
}

function darkMapCount(count, noun) {
    return count.toLocaleString() + ' ' + noun + (count === 1 ? '' : 's');
}

// Sort the darks and pictures into cells. The size of the map decides how fine the steps can be.
function darkMapGrid(data, fine, width, height) {
    const style = fine ? DARK_MAP_FINE : DARK_MAP_COARSE;
    const room = size => Math.max(2, Math.min(style.cells, Math.floor(size / style.pixels)));
    const top = index => Math.max(
        data.limits[index], ...data.darks.map(dark => dark[index]), ...data.pictures.map(picture => picture[index]));
    const exposures = darkMapAxis(1, top(0), style.exposure, room(width));
    const gains = darkMapAxis(0, Math.max(0, top(1)), style.gain, room(height));
    const rows = gains.map(gain => exposures.map(exposure => ({exposure, gain, darks: [], pictures: 0})));
    data.darks.forEach(dark => rows[darkMapIndex(gains, dark[1])][darkMapIndex(exposures, dark[0])].darks.push(dark));
    data.pictures.forEach(([exposure, gain, count]) => {
        rows[darkMapIndex(gains, gain)][darkMapIndex(exposures, exposure)].pictures += count;
    });
    return {exposures, gains, rows, most: Math.max(1, ...rows.flat().map(cell => cell.pictures))};
}

// The dark closest to the temperature, and whether indi-allsky would make a synthetic one instead.
function darkMapChoice(cell, temperature, profile) {
    const darks = cell.darks.slice().sort((a, b) => Math.abs(a[2] - temperature) - Math.abs(b[2] - temperature));
    const closest = darks[0] || null;
    const difference = closest ? closest[2] - temperature : null;
    const real = closest !== null && Math.abs(difference) <= DARK_MAP_REAL_LIMIT;
    const exposure = closest ? closest[0] : cell.exposure;
    const gain = closest ? closest[1] : cell.gain;
    const recipe = profile && !real ? darkMapRecipe(profile, exposure, gain, temperature) : null;
    return {darks, closest, difference, real, exposure, gain, recipe};
}

class DarkMap {
    constructor(root, data) {
        this.root = root;
        this.data = data;
        this.profile = data.synthetic.profile;
        this.unit = DARK_MAP_UNITS[data.unit] || DARK_MAP_UNITS.c;
        this.settings = this.remembered();
        this.fine = this.settings.finer_grid === true;
        this.synthetic = Boolean(this.profile && data.synthetic.enabled);
        this.filter = true;
        this.selected = null;
        this.open = false;
        const temperatures = data.darks.map(dark => dark[2]).concat(data.temperatures.map(entry => entry[0]));
        if (data.latest) temperatures.push(data.latest.temperature);
        this.low = Math.floor(Math.min(...temperatures) - 1);
        this.high = Math.ceil(Math.max(...temperatures) + 1);
        this.temperature = data.latest ? data.latest.temperature : temperatures[0];
        this.expanded = !data.latest;    // without a picture there is nothing to preview
        this.part('more').hidden = this.expanded;
        this.connect();
        this.part('content').hidden = false;
        this.layout();
        this.settle();
    }

    remembered() {
        try {
            return JSON.parse(localStorage.getItem('dark_map_settings')) || {};
        } catch (error) {
            return {};
        }
    }

    remember() {
        this.settings.finer_grid = this.fine;
        try {
            localStorage.setItem('dark_map_settings', JSON.stringify(this.settings));
        } catch (error) {
            console.warn('The browser does not store the settings of the dark map', error);
        }
    }

    part(name) {
        return this.root.querySelector('[data-map="' + name + '"]');
    }

    make(parent, tag, className, text) {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (text !== undefined) element.textContent = text;
        parent.appendChild(element);
        return element;
    }

    connect() {
        const slider = this.part('temperature');
        slider.min = this.low;
        slider.max = this.high;
        slider.value = this.temperature;
        slider.addEventListener('input', () => {
            this.temperature = Number(slider.value);
            this.draw();
        });
        for (const name of ['fine', 'synthetic', 'filter']) {
            const toggle = this.part(name);
            toggle.checked = this[name];
            toggle.disabled = name === 'synthetic' && !this.profile;
            toggle.addEventListener('change', () => {
                this[name] = toggle.checked;
                if (name === 'fine') {
                    this.remember();
                    this.selected = null;
                    this.open = false;
                    this.layout();
                } else {
                    this.draw();
                }
            });
        }
        this.part('more').addEventListener('click', () => this.toggle());
        this.part('close').addEventListener('click', () => {
            this.open = false;
            this.draw();
            this.part('grid').focus();
        });

        const grid = this.part('grid');
        const pick = event => {
            const box = grid.getBoundingClientRect();
            this.select(
                this.grid.gains.length - 1 - Math.floor((event.clientY - box.top) / this.tall),
                Math.floor((event.clientX - box.left) / this.wide));
        };
        grid.addEventListener('pointerdown', event => {
            grid.setPointerCapture(event.pointerId);
            pick(event);
        });
        grid.addEventListener('pointermove', event => {
            if (event.buttons) pick(event);
        });
        grid.addEventListener('pointerup', () => this.showDetails());
        grid.addEventListener('keydown', event => {
            const move = {ArrowUp: [1, 0], ArrowDown: [-1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1]}[event.key];
            if (move) {
                const from = this.selected || this.current || [0, 0];
                this.select(from[0] + move[0], from[1] + move[1]);
            } else if (event.key === 'Enter' && this.selected) {
                this.showDetails();
            } else {
                return;
            }
            event.preventDefault();
        });
        this.root.addEventListener('keydown', event => {
            if (event.key !== 'Escape' || !this.open) return;
            this.open = false;
            this.draw();
            grid.focus();
        });
        const area = this.part('area');
        new ResizeObserver(() => {
            // Hidden while another section of the page is shown.
            if (!this.moves && area.clientWidth && (area.clientWidth - DARK_MAP_LABELS !== this.width || area.clientHeight !== this.height
                || window.devicePixelRatio !== this.ratio)) this.layout();
        }).observe(area);
    }

    // The closed view shows the cell of the latest picture. It looks like its cell in the map.
    drawPreview() {
        const latest = this.data.latest;
        if (!latest || !this.current) return;
        const cell = this.grid.rows[this.current[0]][this.current[1]];
        const profile = this.data.synthetic.enabled ? this.profile : null;
        const choice = darkMapChoice(cell, latest.temperature, profile);
        const tile = this.part('tile');
        tile.classList.toggle('dark-map-face--bar', Boolean(choice.recipe));
        tile.children[1].style.backgroundColor = choice.closest ? darkMapColor(Math.abs(choice.difference)) : DARK_MAP_GREY;
        tile.children[2].textContent = choice.closest ? this.signed(choice.difference) : '';
        const text = this.part('preview-text');
        text.replaceChildren();
        const heading = this.make(text, 'strong');
        this.make(heading, 'span', 'dark-map-short', latest.recent ? 'In use now: ' : 'Last used: ');
        this.make(heading, 'span', '', this.setting(latest.exposure, latest.gain));
        const closest = choice.closest && 'Closest real dark: ' + this.apart(choice.difference);
        const lines = choice.recipe ? ['Synthetic dark', closest || 'No real dark here']
            : choice.closest ? [profile ? 'Real dark' : 'Dark in the library', this.apart(choice.difference)] : ['No dark in the library'];
        lines[0] += ' at ' + darkMapDegrees(latest.temperature, this.unit);
        if (!choice.closest && !choice.recipe) lines[0] = 'No dark in the library';
        lines.forEach(line => this.make(text, 'p', '', line[0].toUpperCase() + line.slice(1)));
    }

    // Show one of the two views, without movement.
    settle() {
        for (const move of this.moves || []) move.cancel();
        this.moves = null;
        if (this.flyer) this.flyer.remove();
        this.flyer = null;
        for (const face of (this.cells || []).flat()) face.classList.toggle('dark-map-target', false);
        this.part('view').classList.toggle('dark-map--moving', false);
        this.part('preview').hidden = this.expanded;
        this.part('content').hidden = !this.expanded;
        this.label();
        this.draw();
    }

    // Between the views, the cell in use moves to its place while the map around it shrinks to its size.
    toggle() {
        this.expanded = !this.expanded;
        if (this.moves) {
            for (const move of this.moves) move.reverse();
            this.label();
            return;
        }
        const view = this.part('view');
        const preview = this.part('preview');
        const content = this.part('content');
        if (!this.expanded) {
            // The closed view is about now, so the map goes back there first.
            this.temperature = Number(this.part('temperature').value = this.data.latest.temperature);
            this.selected = null;
            this.open = false;
        }
        const card = this.root.getBoundingClientRect();
        preview.hidden = false;
        content.hidden = true;
        const small = view.offsetHeight;
        const from = this.part('tile').getBoundingClientRect();
        const start = view.getBoundingClientRect();
        content.hidden = false;
        preview.hidden = true;
        this.label();
        this.layout();
        const large = view.offsetHeight;
        const face = this.cells[this.current[0]][this.current[1]];
        const to = face.getBoundingClientRect();
        const top = view.getBoundingClientRect();
        const grid = this.part('grid');
        const place = grid.getBoundingClientRect();
        if (this.expanded) this.reveal(card, large - small);
        if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
            this.settle();
            return;
        }

        preview.hidden = false;
        preview.style.top = (from.top - start.top - (preview.offsetHeight - from.height) / 2) + 'px';
        view.classList.toggle('dark-map--moving', true);
        face.classList.toggle('dark-map-target', true);
        const flyer = this.flyer = this.part('tile').cloneNode(true);
        flyer.removeAttribute('data-map');
        flyer.classList.toggle('dark-map-flyer', true);
        view.appendChild(flyer);
        const timing = {duration: 450, easing: 'cubic-bezier(0.4, 0, 0.2, 1)', fill: 'both'};
        const at = (box, base, opacity) => ({
            left: (box.left - base.left) + 'px', top: (box.top - base.top) + 'px',
            width: box.width + 'px', height: box.height + 'px', opacity,
        });
        const [wide, tall] = [from.width / to.width, from.height / to.height];
        const x = from.left - start.left - (place.left - top.left) - (to.left - place.left) * wide;
        const y = from.top - start.top - (place.top - top.top) - (to.top - place.top) * tall;
        const appear = [{opacity: 0}, {opacity: 0, offset: 0.4}, {opacity: 1}];
        this.moves = [
            view.animate([{height: small + 'px'}, {height: large + 'px'}], timing),
            flyer.animate([at(from, start, 1), at(to, top, Number(face.style.opacity))], timing),
            flyer.children[2].animate([{fontSize: '26px', opacity: 1}, {fontSize: '12px', opacity: this.fine ? 0 : 1}], timing),
            grid.animate([
                {transform: `translate(${x}px, ${y}px) scale(${wide}, ${tall})`, opacity: 0},
                {transform: 'none', opacity: 1},
            ], timing),
            this.part('preview-text').animate([{opacity: 1}, {opacity: 0, offset: 0.4}, {opacity: 0}], timing),
            ...['side', 'gains', 'labels', 'line-row', 'notes'].map(name => this.part(name).animate(appear, timing)),
        ];
        if (!this.expanded) for (const move of this.moves) move.reverse();
        Promise.all(this.moves.map(move => move.finished)).then(() => this.settle(), () => {});
    }

    // When the open map does not fit below its place on the page, bring its top to the top of the page.
    reveal(card, growth) {
        let scroller = this.root.parentElement;
        while (scroller && !(/auto|scroll/.test(getComputedStyle(scroller).overflowY))) scroller = scroller.parentElement;
        const box = scroller && scroller !== document.body && scroller !== document.documentElement
            ? scroller.getBoundingClientRect() : {top: 0, bottom: window.innerHeight};
        const below = card.bottom + growth + 8 - Math.min(box.bottom, window.innerHeight);
        const above = card.top - box.top - 8;
        const smooth = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
        if (below > 0 && above > 0) (scroller || window).scrollBy({top: above, behavior: smooth});
    }

    label() {
        this.part('more').setAttribute('aria-expanded', String(this.expanded));
        this.part('more-text').textContent = this.expanded ? 'Less details' : 'More details';
        this.drawSlider();
    }

    select(row, column) {
        const limit = (value, count) => Math.max(0, Math.min(count - 1, value));
        this.selected = [limit(row, this.grid.gains.length), limit(column, this.grid.exposures.length)];
        this.open = false;
        this.draw();
    }

    showDetails() {
        const cell = this.selected && this.grid.rows[this.selected[0]][this.selected[1]];
        this.open = Boolean(cell && (this.synthetic || cell.darks.length));
        this.draw();
    }

    // Where a temperature is on the slider. The middle of the handle does not reach the ends.
    position(temperature) {
        const share = (temperature - this.low) / (this.high - this.low);
        return 'calc(' + (share * 100).toFixed(2) + '% + ' + (14 - share * 28).toFixed(1) + 'px)';
    }

    // The place of one cell. The outlines use it too, without the gap after the cell, so that they always fit.
    box(row, column, gap = 0) {
        return {
            left: column * this.wide + 'px',
            top: (this.grid.gains.length - 1 - row) * this.tall + 'px',
            width: this.wide - gap + 'px',
            height: this.tall - gap + 'px',
        };
    }

    // Everything that depends on the size of the map or of its cells.
    layout() {
        const area = this.part('area');
        this.width = area.clientWidth - DARK_MAP_LABELS;
        this.height = area.clientHeight;
        this.ratio = window.devicePixelRatio || 1;
        if (this.width <= 0) return;
        const grid = this.grid = darkMapGrid(this.data, this.fine, this.width, this.height);
        if (this.selected && !(grid.rows[this.selected[0]] || [])[this.selected[1]]) {
            this.selected = null;
            this.open = false;
        }
        const pixel = Number.isInteger(this.ratio) ? 1 : 1 / this.ratio;
        // The line below a bar is thinner than the gap between cells, so that the bar belongs to its own cell.
        const {gap, line} = darkMapGaps(this.fine, this.ratio);
        this.gap = gap;
        this.wide = darkMapCellSize(this.width, grid.exposures.length, this.ratio);
        this.tall = darkMapCellSize(this.height, grid.gains.length, this.ratio);
        const map = this.part('grid');
        Object.assign(map.style, {
            width: this.wide * grid.exposures.length + 'px', height: this.tall * grid.gains.length + 'px',
        });
        // The labels take what is left over, so that the map ends at the right edge.
        this.root.style.setProperty('--dark-map-left', (area.clientWidth - this.wide * grid.exposures.length) + 'px');
        this.root.style.setProperty('--dark-map-gap', gap + 'px');
        this.root.style.setProperty('--dark-map-line', line + 'px');
        this.root.style.setProperty(
            '--dark-map-bar', Math.max(2 * pixel, Math.round((this.tall - gap) * 0.2 / pixel) * pixel) + 'px');
        this.root.classList.toggle('dark-map--fine', this.fine);

        const cells = this.part('cells');
        cells.replaceChildren();
        this.cells = grid.rows.map((row, y) => row.map((cell, x) => {
            const element = this.make(cells, 'span', 'dark-map-cell');
            Object.assign(element.style, this.box(y, x));
            const face = this.make(element, 'span', 'dark-map-face');
            this.make(face, 'span', 'dark-map-bar');
            this.make(face, 'span', 'dark-map-body');
            this.make(face, 'span', 'dark-map-number');
            return face;
        }));

        const latest = this.data.latest;
        this.current = latest ? [darkMapIndex(grid.gains, latest.gain), darkMapIndex(grid.exposures, latest.exposure)] : null;
        this.part('row').hidden = this.part('column').hidden = !latest;
        if (latest) {
            const {left, width, top, height} = this.box(...this.current, this.gap);
            Object.assign(this.part('row').style, {top, height});
            Object.assign(this.part('column').style, {left, width});
        }

        const labels = (name, axis, room, place) => {
            const holder = this.part(name);
            holder.replaceChildren();
            const every = darkMapLabelStep(axis, room);
            axis.forEach((value, index) => {
                const steps = value / every;
                if (index && Math.abs(steps - Math.round(steps)) > 1e-6) return;
                place(this.make(holder, 'span', '', String(value)).style, (index + 0.5) * 100 / axis.length);
            });
        };
        labels('gains', grid.gains, this.height / 18, (style, share) => { style.top = (100 - share) / 100 * this.tall * grid.gains.length + 'px'; });
        labels('exposures', grid.exposures, this.width / 34, (style, share) => { style.left = share + '%'; });
        this.drawPreview();
        this.draw();
    }

    // Everything that depends on the temperature, the switches and the selected cell.
    draw() {
        if (!this.grid) return;
        const temperature = this.temperature;
        const profile = this.synthetic ? this.profile : null;
        const solid = (count, most) => this.filter ? Math.sqrt(count / most).toFixed(3) : '1';
        this.grid.rows.forEach((row, y) => row.forEach((cell, x) => {
            const face = this.cells[y][x];
            const choice = darkMapChoice(cell, temperature, profile);
            const opacity = solid(cell.pictures, this.grid.most);
            const color = choice.closest ? darkMapColor(Math.abs(choice.difference)) : DARK_MAP_GREY;
            const text = this.fine || !choice.closest ? '' : this.signed(choice.difference, this.wide - this.gap);
            // Most cells look the same after a step of the slider. Leaving them alone keeps it smooth.
            const look = [opacity, color, text, Boolean(choice.recipe)].join();
            if (face.look === look) return;
            face.look = look;
            face.style.opacity = opacity;
            // The bar is drawn over the cell. The number keeps its place.
            face.classList.toggle('dark-map-face--bar', Boolean(choice.recipe));
            face.children[1].style.backgroundColor = color;
            face.children[2].textContent = text;
        }));
        this.drawSlider();
        this.drawDetails();
    }

    drawSlider() {
        const temperature = this.temperature;
        const near = this.data.darks.filter(dark => Math.abs(dark[2] - temperature) <= 5).length;
        const latest = this.data.latest;
        this.part('title').textContent = !this.expanded ? (latest.recent ? 'In use now' : 'Last used') : near + ' of ' + darkMapCount(this.data.darks.length, 'dark')
            + ' within ' + 5 * this.unit.scale + (this.unit.mark || this.unit.name) + ' of ' + darkMapDegrees(temperature, this.unit);
        this.part('temperature').setAttribute('aria-valuetext', darkMapDegrees(temperature, this.unit));

        const reach = this.synthetic ? 1 : 5;
        const outside = this.synthetic ? DARK_MAP_BLUE : 'transparent';
        const [start, middle, end] = [-reach, 0, reach].map(offset => this.position(temperature + offset));
        const edge = darkMapColor(reach);
        this.part('range').style.background = 'linear-gradient(90deg, ' + [
            outside + ' ' + start, edge + ' ' + start, darkMapColor(0) + ' ' + middle, edge + ' ' + end, outside + ' ' + end,
        ].join(', ') + ')';
        [['start', -reach], ['end', reach]].forEach(([name, offset]) => {
            const mark = this.part('range-' + name);
            mark.style.left = this.position(temperature + offset);
            mark.hidden = temperature + offset < this.low || temperature + offset > this.high;
        });

        const counts = new Map(this.data.temperatures);
        const most = Math.max(1, ...counts.values());
        const stops = [];
        for (let degree = this.low; degree <= this.high; degree++) {
            stops.push('rgba(0,0,0,' + Math.sqrt((counts.get(degree) || 0) / most).toFixed(2) + ') ' + this.position(degree));
        }
        const mask = 'linear-gradient(90deg, ' + stops.join(', ') + ')';
        this.part('track').style.maskImage = this.part('track').style.webkitMaskImage = mask;
        this.part('track-full').style.opacity = this.filter ? '0' : '1';

        this.part('ghost').hidden = this.part('now').hidden = !latest;
        if (latest) {
            this.part('ghost').style.left = this.part('now').style.left = this.position(latest.temperature);
            this.part('now').textContent = (latest.recent ? 'Now ' : 'Last ') + darkMapDegrees(latest.temperature, this.unit);
        }
        this.part('synthetic-note').hidden = !this.synthetic;
    }

    drawDetails() {
        const marker = this.part('selected');
        const details = this.part('details');
        const latest = this.data.latest;
        const cell = this.selected && this.grid.rows[this.selected[0]][this.selected[1]];
        marker.hidden = !cell;
        details.hidden = !cell || !this.open;
        if (!cell) {
            this.part('line').textContent = latest
                ? (latest.recent ? 'In use now: ' : 'Last used: ') + this.setting(latest.exposure, latest.gain) : '';
            return;
        }
        const [row, column] = this.selected;
        Object.assign(marker.style, this.box(row, column, this.gap));

        const profile = this.synthetic ? this.profile : null;
        const choice = darkMapChoice(cell, this.temperature, profile);
        const kind = choice.recipe ? 'synthetic dark' : !choice.closest ? 'no dark' : profile ? 'real dark'
            : 'dark ' + this.apart(choice.difference);
        this.part('line').textContent = this.setting(cell.exposure, cell.gain) + ': '
            + kind + ', ' + darkMapCount(cell.pictures, 'picture');
        if (details.hidden) return;

        details.classList.toggle('dark-map-details--low', row >= this.grid.gains.length / 2);
        this.part('details-title').textContent = this.setting(choice.exposure, choice.gain);
        const text = this.part('details-text');
        text.replaceChildren();
        if (profile) this.explain(text, choice, profile);
        if (choice.darks.length > (profile ? 1 : 0)) {
            this.make(text, 'p', 'dark-map-strong', darkMapCount(choice.darks.length, 'real dark') + ' in this cell');
            choice.darks.forEach(dark => {
                const entry = this.make(text, 'div', 'dark-map-dark');
                const badge = this.make(entry, 'span', '', this.signed(dark[2] - this.temperature));
                badge.style.backgroundColor = darkMapColor(Math.abs(dark[2] - this.temperature));
                this.make(entry, 'span', '', this.setting(dark[0], dark[1]) + ', ' + darkMapDegrees(dark[2], this.unit));
            });
        }
    }

    // A degree sign follows if it fits: the signs need 12 pixels and each digit less than 8.
    signed(difference, room = Infinity) {
        const number = darkMapSigned(difference * this.unit.scale);
        return number + (room >= 12 + 8 * number.replace(/\D/g, '').length ? this.unit.mark : '');
    }

    setting(exposure, gain) {
        const seconds = exposure < 1 ? '1 s or less' : Number(exposure.toFixed(1)) + ' s';
        return seconds + (gain < 0 ? '' : ', gain ' + Number(gain.toFixed(1)));
    }

    apart(difference) {
        return Math.abs(difference) < 0.05 ? 'at the same temperature'
            : darkMapSpan(difference, this.unit) + ' ' + (difference > 0 ? 'warmer' : 'colder');
    }

    explain(text, choice, profile) {
        if (choice.real) {
            this.make(text, 'p', '', 'Pictures with exactly these settings use the real dark taken at '
                + darkMapDegrees(choice.closest[2], this.unit) + '. No synthetic dark is needed.');
            return;
        }
        if (!choice.recipe) {
            this.make(text, 'p', '', 'No synthetic dark can be made for this gain.');
            return;
        }
        this.make(text, 'p', '', (this.data.synthetic.enabled ? 'Uses' : 'Would use') + ' a synthetic dark for '
            + darkMapDegrees(this.temperature, this.unit) + '. ' + (choice.closest
            ? 'The real dark is ' + this.apart(choice.difference) + ', and the limit is ' + darkMapSpan(1, this.unit) + '.' : 'There is no real dark here.'));
        const cautions = [];
        if (Math.abs(this.temperature - profile.temperature) > 3) {
            cautions.push('The sensor was measured at ' + darkMapDegrees(profile.temperature, this.unit)
                + '. Synthetic darks are less exact further from that temperature.');
        }
        if (choice.exposure > profile.max_exposure) {
            cautions.push('The sensor was only measured up to ' + profile.max_exposure + ' s.');
        }
        cautions.forEach(caution => this.make(text, 'p', 'tw:text-warning', caution));
        [
            ['Measured per second (gain ' + darkMapSetting(profile, profile.gain_high) + ', '
                + darkMapDegrees(profile.temperature, this.unit) + ')', '1'],
            ['Exposure ' + Number(choice.exposure.toFixed(1)) + ' s', darkMapFactor(choice.exposure)],
            ['Gain ' + Number(choice.gain.toFixed(1)), darkMapFactor(choice.recipe.gain)],
            ['Temperature ' + darkMapDegrees(this.temperature, this.unit), darkMapFactor(choice.recipe.heat)],
            ['Dark signal in this synthetic dark', '=\u00a0' + darkMapFactor(choice.recipe.total).slice(2)],
        ].forEach(([label, value]) => {
            const step = this.make(text, 'div', 'dark-map-step');
            this.make(step, 'span', '', label);
            this.make(step, 'strong', '', value);
        });
        this.make(text, 'p', '', 'The black level for this gain is then added.');
    }
}

async function loadDarkMap(root, url) {
    const status = root.querySelector('[data-map="status"]');
    try {
        const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', headers: {Accept: 'application/json'}});
        if (!response.ok) throw new Error(String(response.status));
        const data = await response.json();
        if (!data.darks.length && !data.temperatures.length) {
            status.textContent = 'The map needs darks or pictures with a sensor temperature. There are none yet.';
            return null;
        }
        status.hidden = true;
        root.querySelector('[data-map="view"]').hidden = false;
        return new DarkMap(root, data);
    } catch (error) {
        console.error('Unable to show the dark map', error);
        status.textContent = 'The map could not be loaded. Reload the page to try again.';
        return null;
    }
}
