const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const template = fs.readFileSync(path.join(__dirname, '../../indi_allsky/flask/templates/darks.html'), 'utf8');

const CELSIUS = {scale: 1, zero: 0, name: '°C'};
const FAHRENHEIT = {scale: 1.8, zero: 32, name: '°F'};
const KELVIN = {scale: 1, zero: 273.15, name: 'K'};
const TEMPERATURE_FUNCTIONS = ['darkOptionalNumber', 'darkDegreesNumber', 'darkDegrees', 'darkSpanNumber', 'darkSpan',
    'darkSpanFromField', 'darkDegreesFromField', 'darkServerText'];

function load(context, names) {
    context.darkTemperatureUnit ??= CELSIUS;
    vm.createContext(context);
    for (const name of [...TEMPERATURE_FUNCTIONS, ...names]) {
        const source = template.match(new RegExp(`(?:async )?function ${name}\\([^]*?\\n\\}`));
        assert.ok(source, `Missing builder function ${name}`);
        vm.runInContext(source[0], context);
    }
    return context;
}

// A page with one capture group. Values are read and written by selector.
function page({groups, exposures, exposureMax = '15', capabilities = {}, bitmax = '0', binning = '1', unit = CELSIUS, fields = {}}) {
    const values = {
        '#dark-frame-count': '3', '#dark-exposure-delay': '0', '#dark-exposure-delay-mode': 'fixed',
        '#dark-exposure-max': exposureMax, '#dark-exposure-step': '5', '#dark-temperature-range': '5',
        '#dark-capture-mode': 'single', '#dark-temperature-delta': '5', '#dark-temperature-target': '',
        '#dark-strategy': 'custom', '.dark-group-gains': '100', '.dark-group-exposures': exposures,
        '.dark-group-binning': binning, '.dark-group-bitmax': bitmax, ...fields,
    };
    const output = {};
    function $(selector) {
        if (typeof selector === 'object') return selector;
        const field = {
            0: {checkValidity: () => true},
            val: () => values[selector],
            text: value => { output[selector] = value; return field; },
            find: $, is: () => true, data: () => 'one',
            each: callback => callback.call({find: $, data: () => 'one'}),
            prop: (name, value) => { output[`${selector}:${name}`] = value; return field; },
            toggleClass: () => field, addClass: () => field, removeClass: () => field,
        };
        return field;
    }
    const context = load({
        $, darkTemperatureUnit: unit, currentDarkPlan: {groups, analysis: {capabilities}},
        darkFormatDuration: String, darkFormatBytes: String,
        updateDarkPreparedPlanCustomizationNote() {}, updateDarkStartButton() {},
    }, ['parseDarkNumberList', 'parseDarkNumberListStrict', 'darkNumbersEqual',
        'darkExposureDelayValue', 'darkPlanValidationFailure', 'darkGroupDimensions', 'updateDarkPlanSummary']);
    context.updateDarkPlanValidation = () => true;
    return {context, output};
}

const group = {id: 'one', exposures: [15, 10, 5, 1], bit_depth: 16, planes: 1, width: 100, height: 100};

function failure(options) {
    const result = page({groups: [group], ...options}).context.darkPlanValidationFailure(undefined, true);
    return result === null ? null : result.message;
}

test('a maximum with decimals accepts the exposures rounded up from it', () => {
    const planned = {...group, exposures: [8, 5, 1]};
    assert.equal(failure({groups: [planned], exposures: '8, 5, 1', exposureMax: '7.5'}), null);
    assert.match(failure({groups: [planned], exposures: '9, 5', exposureMax: '7.5'}), /exceeds/);
    assert.match(failure({exposures: '5', exposureMax: '0.5'}), /at least 1 second/);
});

test('a planned camera SQM exposure may exceed the maximum', () => {
    const sqm = {...group, id: 'two', exposures: [45]};
    assert.equal(failure({groups: [group, sqm], exposures: '45'}), null);
    assert.match(failure({groups: [group, sqm], exposures: '46'}), /exceeds/);
});

test('exposures need whole seconds unless the camera limit put one into the plan', () => {
    assert.match(failure({exposures: '0.5'}), /whole seconds/);
    const limited = {...group, exposures: [11.76, 10, 5, 1]};
    const capabilities = {exposure: {min: 0.001, max: 11.76}};
    assert.equal(failure({groups: [limited], exposures: '11.76, 10', exposureMax: '11.76', capabilities}), null);
    assert.match(failure({groups: [limited], exposures: '12', exposureMax: '11.76', capabilities}), /exceeds/);
});

test('the storage estimate follows the stored image, not the bad-pixel threshold', () => {
    const size = (changes, bitmax) => {
        const {context, output} = page({groups: [{...group, ...changes}], exposures: '5', bitmax});
        context.updateDarkPlanSummary();
        return Number(output['#dark-primary-storage']);
    };
    const mono = size({}, '0');
    assert.ok(mono >= 100 * 100 * 2);
    assert.equal(size({}, '8'), mono);
    assert.equal(size({planes: 3}, '0'), 3 * mono);
});

async function request(response) {
    const context = load({
        fetch: async () => ({ok: true, status: 200, redirected: false, ...response}), darkCsrfToken: 'token',
    }, ['darkJsonRequest']);
    return context.darkJsonRequest('/plan', {method: 'POST'});
}

const webPage = {json: async () => { throw new SyntaxError('not JSON'); }};

test('answers that are not data are reported instead of being used', async () => {
    assert.deepEqual(await request({json: async () => ({task_id: 1})}), {task_id: 1});
    await assert.rejects(request({ok: false, status: 409, json: async () => ({error: 'Too late.'})}), /Too late/);
    // The sign-in page after a redirect, and a page token that is no longer valid.
    await assert.rejects(request({...webPage, redirected: true}), /page has expired/);
    await assert.rejects(request({...webPage, ok: false, status: 400}), /page has expired/);
    await assert.rejects(request({...webPage, ok: false, status: 502}), /did not answer correctly \(502\)/);
});

function refreshing(options = {}) {
    let answer;
    const covered = {checked: true};
    const rendered = [];
    const state = {gains: '100'};
    const field = selector => ({
        val: () => '5',
        prop(name, value) { if (selector === '#dark-camera-covered') covered.checked = value; return this; },
        addClass() { return this; }, removeClass() { return this; },
    });
    const context = load({
        $: field, camera_id: 1, darkPlanUrl: '/plan', currentDarkPlan: options.current || {groups: [group]},
        darkPlanRefreshTimer: null, darkPlanRequestRevision: 0, clearTimeout() {},
        darkCaptureGroupsEdited: false, darkCaptureGroupBaseStrategy: 'complete', darkCaptureGroupBaseline: null,
        updateDarkPlanValidation: () => true, updateDarkStartButton() {}, showDarkActionError() {},
        setDarkPlanRefreshing() {}, updateDarkOptionGuidance() {}, darkExposureDelayValue: () => 0,
        darkOptionalNumber: () => null, readDarkCaptureGroupState: () => [{...state}],
        renderDarkPlan: (plan, preserved, unchanged) => rendered.push({plan, preserved, unchanged}),
        darkJsonRequest: () => new Promise(resolve => { answer = resolve; }),
    }, ['darkPlanGroupsUnchanged', 'refreshDarkPlan']);
    return {context, covered, rendered, state, answer: plan => answer(plan)};
}

test('edits made while the plan is refreshed are kept', async () => {
    const {context, rendered, state, answer} = refreshing();
    const refresh = context.refreshDarkPlan({preserve_group_edits: true});
    state.gains = '100, 200';
    context.darkCaptureGroupsEdited = true;
    answer({groups: [group]});
    await refresh;
    assert.equal(rendered.length, 1);
    assert.equal(rendered[0].preserved.groups[0].gains, '100, 200');
});

test('an older answer does not overwrite input that waits for its own refresh', async () => {
    const {context, rendered, answer} = refreshing();
    const refresh = context.refreshDarkPlan({preserve_group_edits: true});
    context.darkPlanRefreshTimer = 7;
    answer({groups: [group]});
    await refresh;
    assert.equal(rendered.length, 0);
});

test('a new temperature reading keeps the rows and the cover confirmation of an equal plan', async () => {
    for (const [options, plan, kept] of [
        [{automatic: true}, {groups: [group]}, true],
        [{automatic: true}, {groups: [{...group, gains: [1]}]}, false],
        [{}, {groups: [group]}, false],
    ]) {
        const {context, covered, rendered, answer} = refreshing();
        const refresh = context.refreshDarkPlan({preserve_group_edits: true, ...options});
        answer(plan);
        await refresh;
        assert.equal(covered.checked, kept);
        assert.equal(rendered[0].unchanged, kept);
    }
});

test('an empty binning field is reported before the start', () => {
    assert.equal(failure({exposures: '5', binning: ''}), 'Every selected group needs valid binning.');
    assert.equal(failure({exposures: '5', binning: '2'}), null);
});

test('the storage estimate uses the image size planned by the server', () => {
    const estimate = binning => {
        const {context, output} = page({
            groups: [{...group, binning: 2, width: 200, height: 100}], exposures: '1', binning,
            capabilities: {frame: {width: 200, height: 100}},
        });
        context.updateDarkPlanSummary();
        return output['#dark-primary-storage'];
    };
    // libcamera keeps the full size of JPEG files at every binning.
    assert.equal(estimate('2'), '84000');
    assert.equal(estimate('4'), '5250');
});

test('a refused start scrolls to its message, a failed background refresh does not', () => {
    let scrolled = 0;
    const panel = {
        0: {scrollIntoView: () => { scrolled += 1; }},
        addClass: () => panel, removeClass: () => panel, empty: () => panel, text: () => panel,
    };
    const context = load({$: () => panel}, ['showDarkActionError']);
    context.showDarkActionError('');
    context.showDarkActionError('Too late.', false);
    assert.equal(scrolled, 0);
    context.showDarkActionError('Too late.');
    assert.equal(scrolled, 1);
});

test('the page stays on the result while it has warnings to show', () => {
    const timers = [];
    const context = load({
        darkReturnTimer: null, darkReturnSection: 'tab-darks', window: {setTimeout: callback => timers.push(callback)},
        $: () => ({text() {}}),
    }, ['scheduleDarkBuilderReturn']);
    const done = {capture_restored: true, status: 'success'};
    context.scheduleDarkBuilderReturn({...done, cleanup_warnings: ['A file could not be deleted.']});
    assert.equal(timers.length, 0);
    context.scheduleDarkBuilderReturn({...done, cleanup_warnings: []});
    assert.equal(timers.length, 1);
});

// Accepts every jQuery call and keeps the text written to each selector.
function recorder() {
    const output = {};
    const $ = selector => {
        const element = new Proxy({}, {
            get: (target, name) => {
                if (name !== 'text') return () => element;
                return value => { output[selector] = value; return element; };
            },
        });
        return element;
    };
    return {$, output};
}

test('several selected camera libraries are written correctly', () => {
    const {$, output} = recorder();
    const summary = kinds => {
        const boxes = kinds.map((kind, id) => ({kind, id}));
        const selection = {
            length: boxes.length,
            filter: () => selection,
            each: callback => boxes.forEach(box => callback.call(box)),
            map: callback => ({get: () => boxes.map(box => callback.call(box))}),
        };
        const context = load({
            $: target => {
                if (target === '.dark-library-selection-checkbox') return selection;
                if (typeof target === 'string') return $(target);
                return {
                    attr: name => (name === 'data-kind' ? target.kind : target.id),
                    is: () => true, prop() {}, closest: () => $('row'),
                };
            },
            activeDarkTaskId: null, darkSelectionConfirmationOpen: false,
            darkSelectionBatchesFromElements: () => [], darkSetButtonSelectionBatches() {},
            scheduleDarkSelectionBarLayout() {},
        }, ['updateDarkMarkedSelection']);
        context.updateDarkMarkedSelection();
        return output['#dark-library-selection-guidance'].split('.')[0];
    };
    assert.equal(summary(['camera library', 'camera library', 'master set']), '2 camera libraries, 1 master set');
    assert.equal(summary(['camera library', 'image profile', 'image profile']), '1 camera library, 2 image profiles');
});

test('a plan row that is not ticked is not called selected', () => {
    const state = ticked => {
        const {context, output} = page({groups: [group], exposures: '1'});
        Object.assign(context, {
            $: selector => {
                const field = selector === '.dark-plan-row'
                    ? {each: callback => callback.call('row')}
                    : {find: name => context.$(name), is: () => ticked, val: () => 'single'};
                field.text = value => { output[selector] = value; return field; };
                return field;
            },
            darkCaptureGroupBaseline: null, darkCaptureGroupBaseStrategy: 'complete',
            darkCapturePlanInputBaseline: '', darkStrategySelectionExplicit: false,
        });
        for (const name of ['readDarkCaptureGroupState', 'darkCaptureGroupSignature', 'readDarkCapturePlanInputState',
            'darkCapturePlanInputSignature', 'resolveDarkCapturePlanStrategy', 'updateDarkUpdateChoiceHighlight',
            'updateDarkOptionGuidance']) context[name] = () => '';
        load(context, ['syncDarkCaptureGroupStrategy']);
        context.updateDarkPlanSummary = () => {};
        context.syncDarkCaptureGroupStrategy();
        return output['.dark-group-state'];
    };
    assert.equal(state(true), 'selected');
    assert.equal(state(false), 'not selected');
});

test('a deletion that ended without deleting is no longer pending', () => {
    const result = status => {
        const {$, output} = recorder();
        load({
            $, darkPollTimer: null, darkFormatBytes: String, showDarkProgressPage() {},
            renderDarkCompletedMasterSets() {}, scheduleDarkBuilderReturn() {},
        }, ['renderDarkProgress']).renderDarkProgress({operation: 'flush', ...status});
        return output['#dark-progress-removal-result'];
    };
    assert.equal(result({status: 'running'}), 'Pending');
    assert.equal(result({status: 'cancelled'}), '—');
    assert.equal(result({status: 'failed', deleted_dark_frames: 1}), '1 dark + 0 maps');
    assert.equal(result({status: 'success', deleted_dark_frames: 2, deleted_bad_pixel_maps: 2}), '2 darks + 2 maps');
});

test('a late close event keeps the confirmation that has opened since', () => {
    const modal = {open: true};
    const context = load({
        $: recorder().$, darkLibraryConfirmationTrigger: null, pendingDarkEligibility: null, pendingDarkRemoval: 'next',
        document: {getElementById: () => modal}, setDarkSelectionConfirmationOpen() {}, updateDarkRemovalConfirmation() {},
    }, ['resetDarkLibraryConfirmation']);
    context.resetDarkLibraryConfirmation();
    assert.equal(context.pendingDarkRemoval, 'next');
    modal.open = false;
    context.resetDarkLibraryConfirmation();
    assert.equal(context.pendingDarkRemoval, null);
});

test('exported table cells contain no line breaks or runs of spaces', () => {
    const source = template.match(/const darkTableExportOptions = (\{[^]*?\n\});/);
    const data = {body: [['17', '\n  Map #17\n      active ']]};
    vm.runInNewContext(`(${source[1]})`).customizeData(data);
    assert.equal(data.body[0].join('|'), '17|Map #17 active');
});

test('measuring the sensor hides what only a dark library has', () => {
    const texts = {};
    const hidden = {};
    const $ = selector => {
        const element = new Proxy({}, {
            get: (target, name) => (...args) => {
                if (name === 'text') texts[selector] = args[0];
                if (name === 'toggleClass' && args[0] === 'tw:hidden') hidden[selector] = args[1];
                return element;
            },
        });
        return element;
    };
    const context = load({
        $, darkPollTimer: null, darkFormatBytes: String, showDarkProgressPage() {},
        renderDarkCompletedMasterSets() {}, scheduleDarkBuilderReturn() {},
    }, ['renderDarkProgress']);

    context.renderDarkProgress({operation: 'profile', status: 'running'});
    assert.equal(texts['#dark-progress-title'], 'Measuring the sensor');
    assert.equal(texts['#dark-cancel'], 'Cancel measurement');
    assert.equal(hidden['.dark-progress-library-fact'], true);
    assert.equal(hidden['#dark-progress-completed-section'], true);
    assert.equal(hidden['#dark-progress-capture-details'], false);

    context.renderDarkProgress({operation: 'profile', status: 'success', capture_restored: true});
    assert.equal(context.darkReturnSection, 'tab-tool');
    context.renderDarkProgress({operation: 'capture', status: 'success', capture_restored: true});
    assert.equal(context.darkReturnSection, 'tab-darks');
    assert.equal(hidden['.dark-progress-library-fact'], false);
});

function units(unit, fields = {}) {
    return load({$: selector => ({val: () => fields[selector]}), darkTemperatureUnit: unit}, []);
}

test('temperatures and differences use the configured unit', () => {
    assert.deepEqual([units(CELSIUS).darkDegrees(25), units(CELSIUS).darkSpan(5)], ['25.0°C', '5°C']);
    assert.deepEqual([units(FAHRENHEIT).darkDegrees(25), units(FAHRENHEIT).darkSpan(5)], ['77.0°F', '9°F']);
    assert.deepEqual([units(KELVIN).darkDegrees(25.05), units(KELVIN).darkSpan(5)], ['298.2K', '5K']);
});

test('a value shown in a field goes back to the server unchanged', () => {
    for (const unit of [CELSIUS, FAHRENHEIT, KELVIN]) {
        const fields = {};
        const page = units(unit, fields);
        for (let tenth = -1000; tenth <= 1000; tenth++) {
            const celsius = tenth / 10;
            fields.target = String(Number(page.darkDegreesNumber(celsius).toFixed(2)));
            fields.range = String(page.darkSpanNumber(celsius));
            assert.equal(page.darkDegreesFromField('target') + 0, celsius);
            assert.equal(page.darkSpanFromField('range') + 0, celsius);
        }
    }
    assert.equal(units(FAHRENHEIT, {target: ''}).darkDegreesFromField('target'), null);
});

test('the limits of the temperature fields follow the unit', () => {
    const range = value => failure({exposures: '15, 10, 5, 1', unit: FAHRENHEIT, fields: {'#dark-temperature-range': value}});
    assert.equal(range('90'), null);
    assert.equal(range('91'), 'Choose an allowed difference from 0.18 to 90°F.');
    assert.equal(range('0.1'), 'Choose an allowed difference from 0.18 to 90°F.');
});

test('messages from the capture service are converted', () => {
    const text = units(FAHRENHEIT).darkServerText;
    assert.equal(text('Waiting for 20.0°C; camera is 25.0°C.'), 'Waiting for 68.0°F; camera is 77.0°F.');
    assert.equal(text('Target sensor temperature must be between -100 and 100°C.'),
        'Target sensor temperature must be between -148.0 and 212.0°F.');
    assert.equal(text('Choose a temperature step between 0.1 and 50°C.'),
        'Choose a temperature step between 0.18 and 90°F.');
    assert.equal(text('Set 3 complete.'), 'Set 3 complete.');
    assert.equal(units(CELSIUS).darkServerText('Cooling to 0°C.'), 'Cooling to 0°C.');
});
