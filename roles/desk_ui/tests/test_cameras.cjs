'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../files/cameras-view.js'), 'utf8')
    .replace(/^import .*;$/m, '');

function fixture() {
    const active = new Set();
    let stopped = 0;
    let now = Date.now();
    const timers = [];
    const elements = new Map();

    class Element extends EventTarget {
        constructor(dataset = {}) {
            super();
            this.dataset = dataset;
            this.textContent = '';
            this.children = new Map();
            this.classes = new Set();
            this.attributes = new Map();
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
        click() { this.dispatchEvent(new Event('click')); }
    }

    class VideoRTC {
        constructor() {
            this.pcConfig = {iceServers: []};
            this.video = new Element();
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
    const open = ['bed', 'living', 'guess'].map(id => new Element({open: id}));
    document.querySelector('#wall').querySelectorAll = () => open;
    document.body = new Element();
    document.querySelectorAll = selector => ({
        '[data-camera]': tabs,
        '[data-quality]': qualities,
        '.navigation a[href^="#"]': nav,
        '[data-fullscreen]': [],
    }[selector]);

    const window = Object.assign(new EventTarget(), {MediaSource: class {}});
    let hash = '';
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
        VideoRTC, document, window, location, history, customElements, AbortController,
        Date: class extends Date { static now() { return now; } },
        setTimeout: () => 1, clearTimeout: () => {},
        setInterval: fn => timers.push(fn),
        fetch: async () => ({ok: true, json: async () => ({
            bed: {online: true, relay: 'deskb1x'}, living: {online: true, relay: 'deskb2x'}, guess: {online: false},
        })}),
    };
    vm.runInNewContext(source, context);
    return {
        active, tabs, qualities, nav, open, location, document, window, elements,
        streams: () => Array.from(active, player => new URL(player.url, 'http://test.invalid').searchParams.get('src')),
        stopped: () => stopped,
        elapsed: milliseconds => { now += milliseconds; timers[0](); },
    };
}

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
