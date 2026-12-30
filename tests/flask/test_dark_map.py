"""The script behind the map of the dark library."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy
import pytest

from indi_allsky.sensor_profile import SensorInfo, SensorProfile


SCRIPT = Path(__file__).parents[2].joinpath('indi_allsky/flask/static/js/dark_map.js')


def run(expression, page='', **values):
    node = shutil.which('node')
    assert node is not None, 'Node.js is required to run the dark map tests'
    names = ', '.join(values)
    source = f'{SCRIPT.read_text(encoding="utf-8")}\n{page}\nconst {{{names}}} = {json.dumps(values)};\n' \
        f'console.log(JSON.stringify({expression}));'
    result = subprocess.run([node, '-'], input=source, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize('scale, switch, settings', (
    ('decibel', 180.0, [(60, 150, 30.1), (60, 300, 24.5), (1, 0, 10), (15, 180, 40)]),
    ('decibel', None, [(60, 150, 30.1)]),
    ('linear', None, [(60, 4, 30.1), (5, 1, 12.0)]),
))
def test_explained_factors_are_those_of_the_synthetic_dark(scale, switch, settings):
    info = SensorInfo(
        camera='x', bitdepth=16, binning=1, offset=10, white_balance=(0, 0), gain_high=300.0,
        gain_low=175.0 if switch else None, switch_gain=switch, temperature=29.22, energy=0.841, rate_low=0.9746,
        pedestal=(0, 0, 0, 0), counts_per_electron=(1, 1, 1, 1), sky_noise=1, max_exposure=60.0, gain_scale=scale,
    )
    zeros = numpy.zeros((2, 2), numpy.float32)
    profile = SensorProfile(info, offset_high=zeros, offset_low=zeros, darkrate=zeros + 1)
    totals = run('settings.map(s => darkMapRecipe(profile, ...s).total)', settings=settings, profile={
        name: getattr(info, name) for name in ('gain_scale', 'gain_high', 'switch_gain', 'rate_low', 'temperature', 'energy')
    })
    assert totals == pytest.approx([float(profile.dark(*setting)[0, 0]) for setting in settings], rel=1e-4)


def test_grid_ends_at_the_limits_or_at_darks_beyond_them():
    data = {'limits': [60, 300], 'darks': [[60, 300, 20]], 'pictures': [[1, 0, 4], [59, 291, 2]]}
    grid = run('darkMapGrid(data, true, 340, 420)', data=data)
    assert (grid['exposures'][:3], grid['exposures'][-1], grid['gains'][-1]) == ([1, 2, 4], 60, 300)
    assert (grid['rows'][0][0]['pictures'], grid['rows'][-1][-1]['pictures'], grid['most']) == (4, 2, 4)
    assert grid['rows'][-1][-1]['darks'] == data['darks']

    data['darks'].append([120, 600, 20])
    grid = run('darkMapGrid(data, false, 340, 420)', data=data)
    assert (grid['exposures'][-1], grid['gains'][-1]) == (120, 600)

    # a camera that gives gain as a ratio, and one without gain
    small = run('darkMapGrid(data, true, 340, 420).gains', data={**data, 'limits': [60, 16], 'darks': [], 'pictures': []})
    assert (small[0], small[-1], len(small) > 10) == (0, 16, True)
    none = run('darkMapGrid(data, true, 340, 420)', data={'limits': [60, 0], 'darks': [], 'pictures': [[5, -1, 3]]})
    assert none['gains'] == [0] and sum(cell['pictures'] for cell in none['rows'][0]) == 3


def test_real_dark_is_used_up_to_one_degree_away():
    profile = {
        'gain_scale': 'decibel', 'gain_high': 300, 'switch_gain': None, 'rate_low': 1, 'temperature': 20, 'energy': 0.8,
    }
    cell = {'exposure': 16, 'gain': 100, 'pictures': 0, 'darks': [[15, 100, 26.0], [15, 100, 21.0]]}
    choose = 'temperatures.map(t => darkMapChoice(cell, t, profile)).map(c => [c.closest[2], c.real, Boolean(c.recipe), c.exposure])'
    assert run(choose, cell=cell, temperatures=[20.0, 19.9, 24.0], profile=profile) == [
        [21.0, True, False, 15], [21.0, False, True, 15], [26.0, False, True, 15],
    ]
    assert run(choose, cell=cell, temperatures=[19.9], profile=None) == [[21.0, False, False, 15]]
    assert run('darkMapRecipe(profile, 1, 0, 20)', profile={**profile, 'gain_scale': 'linear'}) is None


@pytest.mark.parametrize('ratio', (1, 2, 3, 1.25, 2.625))
@pytest.mark.parametrize('size, count', ((252, 31), (343.33, 31), (726, 13), (180, 7)))
def test_all_cells_have_the_same_size_in_whole_screen_pixels(size, count, ratio):
    cell = run('darkMapCellSize(size, count, ratio)', size=size, count=count, ratio=ratio)
    assert cell * ratio == pytest.approx(round(cell * ratio))
    assert cell * count <= size + 1e-6 and size - cell * count < count * max(1, 1 / ratio)


@pytest.mark.parametrize('fine', (False, True))
@pytest.mark.parametrize('ratio', (1, 1.25, 1.5, 2, 2.625, 3))
def test_line_below_a_bar_is_thinner_than_the_gap_between_cells(fine, ratio):
    pixels = {name: size * ratio for name, size in run('darkMapGaps(fine, ratio)', fine=fine, ratio=ratio).items()}
    assert pixels == pytest.approx({name: round(size) for name, size in pixels.items()})
    assert pixels['gap'] >= 2 * pixels['line'] >= 2


# As much of a page as the map needs. Style and text are kept, nothing is laid out.
PAGE = """
class Element {
    constructor() {
        this.children = []; this.classes = new Set(); this.attributes = {}; this.parts = {}; this.listeners = {};
        this.style = {setProperty(name, value) { this[name] = value; }};
        this.clientWidth = 358; this.clientHeight = 344;
        this.classList = {toggle: (name, on) => { on ? this.classes.add(name) : this.classes.delete(name); }};
    }
    appendChild(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
    setAttribute(name, value) { this.attributes[name] = value; }
    addEventListener(name, listener) { this.listeners[name] = listener; }
    querySelector(selector) { return this.parts[selector] ||= new Element(); }
    focus() {}
}
globalThis.window = {devicePixelRatio: 3};
globalThis.document = {createElement: () => new Element()};
globalThis.ResizeObserver = class { observe() {} };
const stored = {};
globalThis.localStorage = {getItem: key => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; }};
const root = new Element();
const part = name => root.querySelector('[data-map="' + name + '"]');
part('tile').children = [new Element(), new Element(), new Element()];
const change = (name, checked) => { part(name).checked = checked; part(name).listeners.change(); };
const places = map => map.cells.flat().map((face, index) => [
    part('cells').children[index].style, face.children[2].style, face.children[2].textContent,
]);
"""
DATA = {
    'limits': [60, 300], 'darks': [[60, 300, 20], [15, 100, 26]], 'pictures': [[1, 0, 4], [60, 300, 2]],
    'temperatures': [[20, 6]], 'latest': {'exposure': 60, 'gain': 300, 'temperature': 20, 'recent': True},
    'synthetic': {'enabled': True, 'profile': {
        'gain_scale': 'decibel', 'gain_high': 300, 'switch_gain': None, 'rate_low': 1, 'temperature': 20,
        'energy': 0.8, 'max_exposure': 60,
    }},
}


@pytest.mark.parametrize('fine', (False, True))
def test_selection_and_bar_do_not_move_a_cell_or_its_number(fine):
    before, bars, selected, after, fewer, marker, cell = run("""(() => {
        const map = new DarkMap(root, data);
        change('fine', fine);
        const count = () => map.cells.flat().filter(face => face.classes.has('dark-map-face--bar')).length;
        const result = [JSON.stringify(places(map)), count()];
        map.select(2, 3);
        map.showDetails();
        result.push(JSON.stringify(places(map)));
        change('synthetic', false);
        return result.concat(JSON.stringify(places(map)), count(), part('selected').style, map.box(2, 3, map.gap));
    })()""", PAGE, data=DATA, fine=fine)
    assert before == selected == after
    assert bars > 0 and fewer == 0
    assert marker.items() >= cell.items()

    # these are drawn over the cells
    template = SCRIPT.parents[2].joinpath('templates/darks.html').read_text(encoding='utf-8')
    for name in ('number', 'bar', 'selected', 'use'):
        rule = re.search(r'\n\.dark-map-%s \{([^}]*)\}' % name, template).group(1)
        assert 'position: absolute' in rule, name


def test_grey_and_colored_cells_share_one_grid_without_the_filter():
    cells, rows, columns, wide, tall = run("""(() => {
        const map = new DarkMap(root, data);
        change('fine', true); change('synthetic', false); change('filter', false);
        return [map.cells.map((row, y) => row.map((face, x) => [
            part('cells').children[y * row.length + x].style, face.style.opacity, face.children[1].style.backgroundColor,
        ])), map.grid.gains.length, map.grid.exposures.length, map.wide, map.tall];
    })()""", PAGE, data=DATA)
    assert len(cells) == rows and {len(row) for row in cells} == {columns}
    assert len({color for row in cells for _, _, color in row}) > 1    # both kinds are there
    for y, row in enumerate(cells):
        for x, (style, opacity, color) in enumerate(row):
            assert float(opacity) == 1 and color
            assert [float(style[name][:-2]) for name in ('left', 'top', 'width', 'height')] == pytest.approx(
                [x * wide, (rows - 1 - y) * tall, wide, tall])

    # no cells in a repeated background, which a browser may round to other sizes
    template = SCRIPT.parents[2].joinpath('templates/darks.html').read_text(encoding='utf-8')
    rules = re.findall(r'\n\.dark-map-(?:grid|cells)[^{]*\{([^}]*)\}', template)
    assert rules and not [rule for rule in rules if 'gradient' in rule or 'url(' in rule or 'background-size' in rule]


def test_page_opens_on_the_cell_in_use_which_looks_like_its_cell_in_the_map():
    show = """(() => {
        const map = new DarkMap(root, data);
        const look = face => [face.classes.has('dark-map-face--bar'), face.children[1].style.backgroundColor,
            face.children[2].textContent];
        const views = [part('preview').hidden, part('content').hidden, part('more').hidden];
        return [views, map.current && [look(part('tile')), look(map.cells[map.current[0]][map.current[1]])]];
    })()"""
    views, (tile, cell) = run(show, PAGE, data=DATA)
    assert views == [False, True, False]
    assert tile == cell
    # without a picture there is nothing to preview
    views, looks = run(show, PAGE, data={**DATA, 'latest': None})
    assert views == [True, False, True] and looks is None


@pytest.mark.parametrize('unit, title, now, number, limit', (
    ('c', 'within 5° of 23.0\u00a0°C', 'Now 23.0\u00a0°C', '\u22123°', '3\u00a0°C colder, and the limit is 1\u00a0°C.'),
    ('f', 'within 9° of 73.4\u00a0°F', 'Now 73.4\u00a0°F', '\u22125°', '5.4\u00a0°F colder, and the limit is 1.8\u00a0°F.'),
    ('k', 'within 5\u00a0K of 296.1\u00a0K', 'Now 296.1\u00a0K', '\u22123', '3\u00a0K colder, and the limit is 1\u00a0K.'),
))
def test_temperatures_use_the_configured_unit(unit, title, now, number, limit):
    data = {**DATA, 'unit': unit, 'latest': {**DATA['latest'], 'temperature': 23}}
    texts = run("""(() => {
        const map = new DarkMap(root, data);
        map.expanded = true;
        map.draw();
        const [row, column] = map.current;
        const number = map.cells[row][column].children[2].textContent;
        map.select(row, column);
        map.showDetails();
        return [part('title').textContent, part('now').textContent, number,
            part('details-text').children.map(child => child.textContent || '').join(' ')];
    })()""", PAGE, data=data)
    assert texts[0].endswith(title)
    assert texts[1:3] == [now, number]
    assert limit in texts[3]


def test_switches_start_as_expected_and_the_grid_choice_is_remembered():
    state = """(() => {
        const read = () => ['fine', 'synthetic', 'filter'].map(name => part(name).checked);
        new DarkMap(root, data);
        const first = read();
        change('fine', true); change('synthetic', !first[1]); change('filter', false);
        new DarkMap(root, data);
        return [first, read()];
    })()"""
    assert run(state, PAGE, data=DATA) == [[False, True, True], [True, True, True]]
    off = {**DATA, 'synthetic': {**DATA['synthetic'], 'enabled': False}}
    assert run(state, PAGE, data=off) == [[False, False, True], [True, False, True]]


def test_colors():
    assert run('[0, 5, 15, 40].map(darkMapColor)') == [
        'rgb(31,184,84)', 'rgb(251,179,21)', 'rgb(240,68,74)', 'rgb(240,68,74)',
    ]
