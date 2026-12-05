'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../files/cameras-view.js'), 'utf8')
    .replace(/^import .*;$/m, '');

function fixture(initialHash = '#live') {
    const active = new Set();
    let stopped = 0;
    let now = Date.now();
    const timers = [];
    const timeouts = new Map();
    let timeoutID = 0;
    const elements = new Map();
    const moves = [];

    class Element extends EventTarget {
        constructor(dataset = {}) {
            super();
            this.dataset = dataset;
            this.textContent = '';
            this.children = new Map();
            this.classes = new Set();
            this.attributes = new Map();
            this.style = {};
            this.rect = {left: 100, top: 50, width: 400, height: 200};
            this.classList = {
                toggle: (name, force) => force ? this.classes.add(name) : this.classes.delete(name),
            };
        }
        querySelector(selector) {
            if (!this.children.has(selector)) this.children.set(selector, new Element());
            return this.children.get(selector);
        }
        append(player) { player.oninit(); }
        setAttribute(name, value) { this.attributes.set(name, String(value)); }
        removeAttribute(name) { this.attributes.delete(name); }
        get clientHeight() { return this.rect.height; }
        getBoundingClientRect() { return this.rect; }
        setPointerCapture() {}
        click(detail = 0) { fire(this, 'click', {detail}); }
    }

    class VideoRTC {
        constructor() {
            this.pcConfig = {iceServers: []};
            this.video = new Element();
            this.video.videoWidth = 800;
            this.video.videoHeight = 400;
            this.video.requestVideoFrameCallback = callback => this.onFrame = callback;
            this.video.cancelVideoFrameCallback = () => this.onFrame = null;
        }
        oninit() {}
        remove() { this.disconnectedCallback(); }
        set src(value) { this.url = value; active.add(this); }
        ondisconnect() { active.delete(this); stopped++; }
    }

    const document = new Element();
    document.hidden = false;
    document.querySelector = selector => {
        if (!elements.has(selector)) elements.set(selector, new Element());
        return elements.get(selector);
    };
    document.querySelector('#online-count').parentElement = new Element();
    const tabs = ['bed', 'living', 'guess'].map(camera => new Element({camera}));
    const qualities = ['hd', 'sd'].map(quality => new Element({quality}));
    const nav = ['#live', '#all'].map(hash => Object.assign(new Element(), {hash}));
    const wall = document.querySelector('#wall');
    const tiles = ['bed', 'living', 'guess'].map(id => wall.querySelector(`[data-feed="${id}"]`));
    const open = tiles.map(tile => tile.querySelector('[data-open]'));
    const pad = document.querySelector('#stage').querySelector('.cam-ptz');
    const arrows = ['left', 'right', 'up', 'down'].map(ptz => new Element({ptz}));
    pad.querySelectorAll = () => arrows;
    pad.contains = element => arrows.includes(element);
    document.body = new Element();
    document.querySelectorAll = selector => ({
        '[data-camera]': tabs,
        '[data-quality]': qualities,
        '.navigation a[href^="#"]': nav,
        '[data-fullscreen]': [],
    }[selector]);

    const window = Object.assign(new EventTarget(), {MediaSource: class {}});
    let hash = initialHash;
    const location = {
        get hash() { return hash; },
        set hash(value) {
            const next = value.startsWith('#') ? value : '#' + value;
            if (hash === next) return;
            hash = next;
            window.dispatchEvent(new Event('hashchange'));
        },
    };
    const history = {replaceState: (_, __, value) => hash = value};
    let Player;
    const customElements = {define: (_, constructor) => Player = constructor};
    document.createElement = () => new Player();
    const context = {
        VideoRTC, document, window, location, history, customElements, AbortController, MediaStream: class {},
        ResizeObserver: class { observe() {} },
        Date: class extends Date { static now() { return now; } },
        setTimeout: (fn, delay) => {
            const id = ++timeoutID;
            timeouts.set(id, {fn, at: now + delay});
            return id;
        },
        clearTimeout: id => timeouts.delete(id),
        setInterval: fn => timers.push(fn),
        fetch: async (url, options) => {
            if (url === '/cameras/api/ptz') return new Promise(resolve => moves.push({options, resolve}));
            if (url !== '/cameras/api/status') return {ok: false};
            return {ok: true, json: async () => ({
                bed: {online: true, relay: 'deskb1x'}, living: {online: true, relay: 'deskb2x'}, guess: {online: false},
            })};
        },
    };
    vm.runInNewContext(source, context);
    return {
        active, tabs, qualities, nav, open, tiles, location, document, window, elements, pad, arrows, moves,
        feed: document.querySelector('#stage').querySelector('[data-feed]'),
        video: () => [...active][0].video,
        frame: () => { [...active][0].onFrame(0, {mediaTime: 1}); timers[0](); },
        streams: () => Array.from(active, player => new URL(player.url, 'http://test.invalid').searchParams.get('src')),
        stopped: () => stopped,
        elapsed: milliseconds => {
            now += milliseconds;
            for (const [id, {fn, at}] of timeouts) {
                if (at > now) continue;
                timeouts.delete(id);
                fn();
            }
            timers[0]();
        },
    };
}

function fire(target, type, properties = {}) {
    const event = Object.assign(new Event(type, {cancelable: true}), properties);
    target.dispatchEvent(event);
    return event.defaultPrevented;
}

const point = (clientX, clientY) => ({clientX, clientY});
const wheel = (target, factor, clientX = 300, clientY = 150) =>
    fire(target, 'wheel', {deltaMode: 0, deltaY: -500 * Math.log(factor), clientX, clientY});

function drag(target, from, to) {
    const pointer = {pointerType: 'mouse', pointerId: 1, button: 0};
    fire(target, 'pointerdown', {...pointer, ...from, buttons: 1});
    fire(target, 'pointermove', {...pointer, ...to, buttons: 1});
    fire(target, 'pointerup', {...pointer, ...to, buttons: 0});
}

test('Wheel zoom keeps the cursor point fixed and clamps zoom and both pan axes', () => {
    const f = fixture();
    const picture = f.feed.querySelector('.cam-picture');
    const badge = f.feed.querySelector('.cam-zoom');
    assert.equal(wheel(picture, 2, 380, 120), true);
    assert.equal(f.video().style.transform, 'translate(-80px, 30px) scale(2)');
    assert.equal(badge.textContent, '2.0×');
    assert.equal(badge.hidden, false);
    drag(picture, point(200, 100), point(1200, -900));
    assert.equal(f.video().style.transform, 'translate(200px, -100px) scale(2)');
    wheel(picture, 8);
    assert.equal(badge.textContent, '4.0×');
    wheel(picture, 1 / 8);
    assert.equal(f.video().style.transform, '');
    assert.equal(badge.hidden, true);
});

test('Zoom centers a letterboxed axis until it fills the stage, then clamps to the video edges', () => {
    const f = fixture();
    const picture = f.feed.querySelector('.cam-picture');
    f.video().videoHeight = 200;
    wheel(picture, 1.5, 300, 110);
    assert.equal(f.video().style.transform, 'translate(0px, 0px) scale(1.5)');
    wheel(picture, 2);
    drag(picture, point(200, 100), point(1000, 1000));
    assert.equal(f.video().style.transform, 'translate(400px, 50px) scale(3)');
    picture.rect.height = 300;
    fire(f.video(), 'resize');
    assert.equal(f.video().style.transform, 'translate(400px, 0px) scale(3)');
});

test('Camera, quality and tab changes reset Live and tile zoom', () => {
    const f = fixture();
    const picture = f.feed.querySelector('.cam-picture');
    const liveBadge = f.feed.querySelector('.cam-zoom');
    const tileBadge = f.tiles[0].querySelector('.cam-zoom');
    wheel(picture, 2);
    f.tabs[1].click();
    assert.equal(liveBadge.hidden, true);
    assert.equal(f.video().style.transform, '');
    wheel(picture, 2);
    f.qualities[1].click();
    assert.equal(liveBadge.hidden, true);
    wheel(picture, 2);
    f.location.hash = '#all';
    assert.equal(liveBadge.hidden, true);
    wheel(f.open[0], 2);
    assert.equal(tileBadge.hidden, false);
    assert.equal(f.tiles[1].querySelector('.cam-zoom').hidden, true);
    f.location.hash = '#live';
    assert.equal(tileBadge.hidden, true);
    assert.equal(f.video().style.transform, '');
});

test('Dragging a tile leaves it open in the wall, a single click opens Live and a double click resets', () => {
    const f = fixture();
    f.location.hash = '#all';
    const tile = f.open[0];
    const badge = f.tiles[0].querySelector('.cam-zoom');
    drag(tile, point(200, 100), point(240, 130));
    tile.click(1);
    assert.equal(f.location.hash, '#all');
    wheel(tile, 2);
    drag(tile, point(200, 100), point(240, 130));
    tile.click(1);
    f.elapsed(401);
    assert.equal(f.location.hash, '#all');
    fire(tile, 'pointerdown', {pointerType: 'mouse', pointerId: 1, button: 0});
    tile.click(1);
    tile.click(2);
    assert.equal(badge.hidden, true);
    f.elapsed(401);
    assert.equal(f.location.hash, '#all');
    wheel(tile, 2);
    tile.click(1);
    f.elapsed(401);
    assert.equal(f.location.hash, '#live');
    assert.equal(f.video().style.transform, '');
});

test('Live touch can scroll at 1×, pinch around the midpoint, drag and double-tap to reset', () => {
    const f = fixture();
    const picture = f.feed.querySelector('.cam-picture');
    const touch = (type, targetTouches, changedTouches = []) =>
        fire(picture, type, {targetTouches, changedTouches});
    assert.equal(touch('touchstart', [point(370, 120)]), false);
    assert.equal(touch('touchmove', [point(370, 170)]), false);
    touch('touchend', [], [point(370, 170)]);
    touch('touchstart', [point(300, 150)]);
    assert.equal(touch('touchstart', [point(300, 150), point(380, 150)]), true);
    assert.equal(touch('touchmove', [point(270, 150), point(430, 150)]), true);
    assert.equal(f.video().style.transform, 'translate(-30px, 0px) scale(2)');
    touch('touchend', [point(270, 150)], [point(430, 150)]);
    assert.equal(touch('touchmove', [point(290, 160)]), true);
    assert.equal(f.video().style.transform, 'translate(-10px, 10px) scale(2)');
    touch('touchend', [], [point(290, 160)]);
    touch('touchstart', [point(290, 160)]);
    assert.equal(touch('touchend', [], [point(290, 160)]), false);
    touch('touchstart', [point(290, 160)]);
    assert.equal(touch('touchend', [], [point(290, 160)]), true);
    assert.equal(f.video().style.transform, '');
});

test('Double-tapping a zoomed tile cancels its pending single-tap navigation', () => {
    const f = fixture();
    f.location.hash = '#all';
    const tile = f.open[0];
    const tap = point(290, 160);
    const touch = () => {
        fire(tile, 'touchstart', {targetTouches: [tap]});
        return fire(tile, 'touchend', {targetTouches: [], changedTouches: [tap]});
    };
    wheel(tile, 2);
    assert.equal(touch(), false);
    tile.click(1);
    assert.equal(touch(), true);
    tile.click(2);
    f.elapsed(401);
    assert.equal(f.location.hash, '#all');
    assert.equal(f.tiles[0].querySelector('.cam-zoom').hidden, true);
    assert.equal(touch(), false);
    tile.click(1);
    assert.equal(f.location.hash, '#live');
});

test('Live keyboard zoom accepts shifted + and ignores typing and the All tab', () => {
    const f = fixture();
    const badge = f.feed.querySelector('.cam-zoom');
    f.document.closest = () => f.document;
    assert.equal(fire(f.document, 'keydown', {key: '+', shiftKey: true}), false);
    f.document.closest = () => null;
    assert.equal(fire(f.document, 'keydown', {key: '+', shiftKey: true}), true);
    assert.equal(badge.textContent, '1.3×');
    assert.equal(fire(f.document, 'keydown', {key: '-'}), true);
    assert.equal(badge.hidden, true);
    wheel(f.feed.querySelector('.cam-picture'), 2);
    assert.equal(fire(f.document, 'keydown', {key: '0'}), true);
    assert.equal(badge.hidden, true);
    f.location.hash = '#all';
    assert.equal(fire(f.document, 'keydown', {key: '+'}), false);
});

test('Live defaults to muted HD and closes the old stream when selecting a camera or quality', () => {
    const f = fixture();
    assert.equal(f.location.hash, '#live');
    assert.deepEqual(f.streams(), ['bed_hd']);
    assert.equal([...f.active][0].mode, 'webrtc,mse');
    assert.equal([...f.active][0].video.muted, true);
    f.tabs[1].click();
    assert.deepEqual(f.streams(), ['cam161_hd']);
    assert.equal(f.tabs[1].attributes.get('aria-pressed'), 'true');
    f.qualities[1].click();
    assert.deepEqual(f.streams(), ['cam161_sd']);
    assert.equal(f.stopped(), 2);
});

test('All opens three streams in the shared quality and a tile opens that camera alone', () => {
    const f = fixture();
    f.location.hash = '#all';
    assert.deepEqual(f.streams(), ['bed_hd', 'cam161_hd', 'cam163_hd']);
    assert.equal(f.nav[1].attributes.get('aria-current'), 'page');
    assert.equal(f.stopped(), 1);
    f.qualities[1].click();
    assert.deepEqual(f.streams(), ['bed_sd', 'cam161_sd', 'cam163_sd']);
    assert.equal(f.stopped(), 4);
    f.qualities[0].click();
    assert.equal(f.stopped(), 7);
    f.open[2].click();
    assert.deepEqual(f.streams(), ['cam163_hd']);
    assert.equal(f.stopped(), 10);
    assert.equal(f.elements.get('#live-name').textContent, 'Guess');
});

test('Hiding the document and navigating away close every active stream', () => {
    const f = fixture();
    f.location.hash = '#all';
    f.document.hidden = true;
    f.document.dispatchEvent(new Event('visibilitychange'));
    assert.deepEqual(f.streams(), []);
    f.location.hash = '#live';
    assert.deepEqual(f.streams(), []);
    f.document.hidden = false;
    f.document.dispatchEvent(new Event('visibilitychange'));
    assert.deepEqual(f.streams(), ['bed_hd']);
    f.window.dispatchEvent(new Event('pagehide'));
    assert.deepEqual(f.streams(), []);
});

test('A stalled stream shows its last frame age and retries with MSE', () => {
    const f = fixture();
    [...f.active][0].onFrame(0, {mediaTime: 1});
    f.elapsed(7000);
    const stage = f.elements.get('#stage').querySelector('[data-feed]');
    assert.equal(stage.querySelector('.cam-reconnect').querySelector('span').textContent, 'Reconnecting… last frame 7 s ago');
    assert.equal(stage.classes.has('offline'), true);
    f.elapsed(5001);
    assert.equal([...f.active][0].mode, 'mse');
    assert.equal(f.stopped(), 1);
    stage.querySelector('.cam-reconnect').querySelector('button').click();
    assert.equal([...f.active][0].mode, 'webrtc,mse');
    assert.equal(f.stopped(), 2);
});

const settle = () => new Promise(resolve => setImmediate(resolve));

test('Live arrows send the selected camera and stay disabled until the move settles', async () => {
    const f = fixture();
    await settle();
    assert.equal(f.pad.hidden, true);
    f.tabs[1].click();
    f.frame();
    assert.equal(f.pad.hidden, false);
    const status = f.elements.get('#ptz-status');
    for (const arrow of f.arrows) {
        arrow.click();
        const move = f.moves.at(-1);
        assert.equal(move.options.method, 'POST');
        assert.equal(move.options.headers['Content-Type'], 'application/json');
        assert.deepEqual(JSON.parse(move.options.body), {camera: 'living', direction: arrow.dataset.ptz});
        assert.equal(status.textContent, 'Moving…');
        assert.ok(f.arrows.every(button => button.disabled));
        const sent = f.moves.length;
        f.arrows[0].click();
        assert.equal(f.moves.length, sent);
        move.resolve({ok: true, json: async () => ({state: 'acknowledged', reason: 'accepted'})});
        await settle();
        assert.equal(status.textContent, '');
        assert.ok(f.arrows.every(button => !button.disabled));
    }
    assert.equal(f.moves.length, 4);
});

test('Arrow keys respect typing, visibility and camera status', async () => {
    const f = fixture();
    await settle();
    f.frame();
    const live = f.elements.get('#live');
    function key(typing, repeat = false) {
        const event = Object.assign(new Event('keydown', {cancelable: true}), {key: 'ArrowDown', repeat});
        live.closest = () => typing ? live : null;
        live.dispatchEvent(event);
        return event.defaultPrevented;
    }
    assert.equal(key(true), false);
    assert.equal(key(false, true), true);
    assert.equal(f.moves.length, 0);
    assert.equal(key(false), true);
    assert.deepEqual(JSON.parse(f.moves[0].options.body), {camera: 'bed', direction: 'down'});
    f.moves[0].resolve({ok: true, json: async () => ({state: 'unknown', reason: 'outcome_unknown'})});
    await settle();
    assert.equal(f.elements.get('#ptz-status').textContent, 'Unconfirmed · check view');
    f.location.hash = '#all';
    assert.equal(f.pad.hidden, true);
    f.arrows[0].click();
    assert.equal(key(false), false);
    f.open[2].click();
    f.frame();
    assert.equal(f.pad.hidden, true);
    assert.equal(key(false), false);
    assert.equal(f.moves.length, 1);
});

test('Opening /cameras without a hash shows all cameras', () => {
    const f = fixture('');
    assert.equal(f.location.hash, '#all');
    assert.equal(f.elements.get('#all').classes.has('active'), true);
    assert.equal(f.elements.get('#live').classes.has('active'), false);
    assert.deepEqual(f.streams().sort(), ['bed_hd', 'cam161_hd', 'cam163_hd']);
});

test('The All grid has separate wide, ordinary and fullscreen layout rules', () => {
    const template = fs.readFileSync(path.join(__dirname, '../templates/cameras.html.j2'), 'utf8');
    const wide = template.match(/@media \(orientation: landscape\) and \(min-width: 1600px\) \{[\s\S]*?\n\}/)?.[0];
    assert.ok(wide);
    assert.match(wide, /> \.content \{\s*container: camera-content \/ inline-size/);
    const layout = wide.split('@container camera-content (min-width: 1600px) {')[1];
    assert.ok(layout);
    assert.match(layout, /#all\.active \{[^}]*padding-bottom: 32px;/);
    assert.match(layout, /\.wall-space \{\s*flex: 1;\s*container-type: size/);
    const grid = layout.match(/\.cam-wall:not\(:fullscreen\) \{([^}]+)\}/)?.[1];
    assert.match(grid, /width: min\(100%, calc\(max\(0px, 100cqh - var\(--wall-gap\)\) \* 16 \/ 9 \+ var\(--wall-gap\)\)\)/);
    assert.match(grid, /grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/);
    assert.match(layout, /\.cam-wall:not\(:fullscreen\) \.wall-info \{\s*display: flex;\s*aspect-ratio: 16 \/ 9/);
    assert.match(template, /\.cam-wall\{display:grid;grid-template-columns:minmax\(0,1fr\)/);
    assert.match(template, /\.cam-wall:not\(:fullscreen\) \.wall-info\{display:none\}/);
    assert.match(template, /@media\(orientation:portrait\)\{\.cam-wall:fullscreen\{grid-template-columns:1fr/);
});
