// VideoRTC from go2rtc v1.9.14. Keep the upstream modules unchanged.
import {VideoRTC} from './cameras/vendor/video-rtc.js';

const cameras = {
    bed: {name: 'Bed', stream: 'bed'},
    living: {name: 'Makeup', stream: 'cam161'},
    guess: {name: 'Guess', stream: 'cam163'},
};
const ids = Object.keys(cameras);
const lastFrames = new Map();
const statusURL = '/cameras/api/status';
const connectionGrace = 6000;
const retryInterval = 12000;
const clock = new Intl.DateTimeFormat('en-GB', {hour: '2-digit', minute: '2-digit', second: '2-digit'});
const date = new Intl.DateTimeFormat('sv-SE', {year: 'numeric', month: '2-digit', day: '2-digit'});

class CameraVideo extends VideoRTC {
    oninit() {
        super.oninit();
        this.video.controls = false;
        this.video.muted = true;
        this.video.setAttribute('aria-hidden', 'true');
    }

    disconnectedCallback() {
        clearTimeout(this.reconnectTID);
        this.reconnectTID = 0;
        this.ondisconnect();
    }
}
customElements.define('desk-camera-video', CameraVideo);

const zoomStep = 1.25;
const dragThreshold = 6;
const doubleTapDelay = 400;
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const distance = (a, b) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);

function touchCenter(touches) {
    const [first, second] = Array.from(touches);
    if (!second) return {clientX: first.clientX, clientY: first.clientY, spread: 0};
    return {
        clientX: (first.clientX + second.clientX) / 2,
        clientY: (first.clientY + second.clientY) / 2,
        spread: distance(first, second),
    };
}

class CameraZoom {
    constructor(picture, badge, target, open) {
        this.picture = picture;
        this.badge = badge;
        this.target = target;
        this.reset();
        this.reclamp = () => this.apply(this.scale);
        new ResizeObserver(this.reclamp).observe(picture);
        target.addEventListener('wheel', event => {
            const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? picture.clientHeight : 1;
            if (!this.video?.videoWidth || (this.scale === 1 && event.deltaY >= 0)) return;
            event.preventDefault();
            this.apply(this.scale * Math.exp(-event.deltaY * unit / 500), event);
        }, {passive: false});
        target.addEventListener('pointerdown', event => {
            if (event.pointerType === 'touch' || event.button !== 0) return;
            this.mouse = event;
            this.dragged = false;
        });
        target.addEventListener('pointermove', event => this.moveMouse(event));
        target.addEventListener('pointerup', event => {
            if (this.mouse?.pointerId !== event.pointerId) return;
            if (distance(this.mouse, event) >= dragThreshold) this.dragged = true;
            this.mouse = null;
        });
        target.addEventListener('pointercancel', event => {
            if (this.mouse?.pointerId === event.pointerId) this.mouse = null;
        });
        target.addEventListener('dblclick', event => {
            if (this.dragged) return;
            event.preventDefault();
            this.reset();
        });
        target.addEventListener('touchstart', event => this.startTouch(event), {passive: false});
        target.addEventListener('touchmove', event => this.moveTouch(event), {passive: false});
        target.addEventListener('touchend', event => this.endTouch(event), {passive: false});
        target.addEventListener('touchcancel', event => this.endTouch(event));
        if (open) target.addEventListener('click', event => {
            if (event.detail && this.dragged) return;
            if (!event.detail || this.scale === 1) {
                this.cancelOpen();
                open();
            } else if (this.openTimer) {
                this.reset();
            } else {
                // Give a second click or tap time to reset the tile before opening it.
                this.openTimer = setTimeout(() => {
                    this.openTimer = null;
                    open();
                }, doubleTapDelay);
            }
        });
    }

    cancelOpen() {
        clearTimeout(this.openTimer);
        this.openTimer = null;
    }

    reset() {
        this.cancelOpen();
        this.lastTap = this.mouse = this.touch = null;
        this.dragged = false;
        this.scale = 1;
        this.x = this.y = 0;
        this.render();
    }

    setVideo(video) {
        this.video?.removeEventListener('resize', this.reclamp);
        this.video = video;
        video?.addEventListener('resize', this.reclamp);
        this.render();
    }

    apply(scale, from, to = from) {
        if (!this.video?.videoWidth || !this.video.videoHeight) return;
        const rect = this.picture.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        scale = clamp(scale, 1, 4);
        const ratio = scale / this.scale;
        const centerX = rect.left + rect.width / 2;
        const centerY = rect.top + rect.height / 2;
        const fromX = (from?.clientX ?? centerX) - centerX;
        const fromY = (from?.clientY ?? centerY) - centerY;
        const toX = (to?.clientX ?? centerX) - centerX;
        const toY = (to?.clientY ?? centerY) - centerY;
        // Match object-fit: contain. Center a letterboxed axis until the picture fills it.
        const fit = Math.min(rect.width / this.video.videoWidth, rect.height / this.video.videoHeight);
        const maxX = Math.max(0, (this.video.videoWidth * fit * scale - rect.width) / 2);
        const maxY = Math.max(0, (this.video.videoHeight * fit * scale - rect.height) / 2);
        this.x = clamp(toX + (this.x - fromX) * ratio, -maxX, maxX);
        this.y = clamp(toY + (this.y - fromY) * ratio, -maxY, maxY);
        this.scale = scale;
        this.render();
    }

    render() {
        const zoomed = this.scale > 1;
        if (this.video) this.video.style.transform = zoomed ? `translate(${this.x}px, ${this.y}px) scale(${this.scale})` : '';
        this.target.classList.toggle('zoomed', zoomed);
        this.badge.hidden = !zoomed;
        this.badge.textContent = zoomed ? `${this.scale.toFixed(1)}×` : '';
    }

    moveMouse(event) {
        if (this.mouse?.pointerId !== event.pointerId) return;
        if (!event.buttons) {
            this.mouse = null;
            return;
        }
        if (!this.dragged) {
            if (distance(this.mouse, event) < dragThreshold) return;
            this.dragged = true;
            this.target.setPointerCapture(event.pointerId);
            this.cancelOpen();
        }
        if (this.scale > 1) this.apply(this.scale, this.mouse, event);
        this.mouse = event;
    }

    startTouch(event) {
        if (event.targetTouches.length === 1) this.dragged = false;
        if (!this.video?.videoWidth) return;
        if (event.targetTouches.length > 1) {
            this.dragged = true;
            this.lastTap = null;
            this.cancelOpen();
            // Claim a pinch even at 1×. Leave a single finger to native scrolling.
            event.preventDefault();
        }
        this.touch = touchCenter(event.targetTouches);
    }

    moveTouch(event) {
        if (!this.touch) return;
        const next = touchCenter(event.targetTouches);
        if (event.targetTouches.length > 1) {
            event.preventDefault();
            this.apply(this.scale * (this.touch.spread ? next.spread / this.touch.spread : 1), this.touch, next);
        } else {
            if (!this.dragged && distance(this.touch, next) < dragThreshold) return;
            this.dragged = true;
            this.lastTap = null;
            this.cancelOpen();
            if (this.scale > 1) {
                event.preventDefault();
                this.apply(this.scale, this.touch, next);
            }
        }
        this.touch = next;
    }

    endTouch(event) {
        if (!this.touch) return;
        if (event.targetTouches.length) {
            this.touch = touchCenter(event.targetTouches);
            return;
        }
        this.touch = null;
        if (event.type === 'touchcancel' || this.dragged || this.scale === 1) {
            this.lastTap = null;
            return;
        }
        const tap = event.changedTouches[0];
        if (this.lastTap && event.timeStamp - this.lastTap.time < doubleTapDelay && distance(tap, this.lastTap) < 24) {
            event.preventDefault();
            this.reset();
            this.dragged = true;
        } else {
            this.lastTap = {clientX: tap.clientX, clientY: tap.clientY, time: event.timeStamp};
        }
    }
}

class CameraFeed {
    constructor(element, open) {
        this.element = element;
        this.picture = element.querySelector('.cam-picture');
        this.zoom = new CameraZoom(this.picture, element.querySelector('.cam-zoom'),
            open ? element.querySelector('[data-open]') : this.picture, open);
        this.message = element.querySelector('.cam-reconnect');
        this.label = this.message.querySelector('span');
        this.retry = this.message.querySelector('button');
        this.clock = element.querySelector('time');
        this.liveBadge = element.querySelector('.live');
        this.retry.addEventListener('click', () => this.start(this.id, this.quality, this.muted));
    }

    start(id, quality, muted = true, mseOnly = false) {
        // A reconnect, camera or quality change must not close an open Picture-in-Picture window:
        // keep the old video playing there until the new one has a frame, then hand the window over.
        if (this.inPip()) {
            this.held?.remove();
            this.held = this.player;
            this.held.style.display = 'none';
            this.zoom.setVideo(null);
            this.held.video.cancelVideoFrameCallback?.(this.frameCallback);
            this.player = null;
        }
        this.stop(Boolean(this.held));
        this.id = id;
        this.quality = quality;
        this.muted = muted;
        this.started = Date.now();
        this.frameAt = 0;
        this.mediaTime = -1;
        const player = document.createElement('desk-camera-video');
        this.player = player;
        player.mode = mseOnly ? 'mse' : 'webrtc,mse';
        player.media = this.liveBadge ? 'video,audio' : 'video';
        player.pcConfig.iceServers = [];
        player.visibilityCheck = false;
        this.picture.append(player);
        const video = player.video;
        video.muted = muted;
        this.zoom.setVideo(video);
        const frame = (_, metadata) => {
            if (this.player !== player) return;
            this.rememberFrame(metadata.mediaTime);
            this.frameCallback = video.requestVideoFrameCallback(frame);
        };
        if (video.requestVideoFrameCallback) this.frameCallback = video.requestVideoFrameCallback(frame);
        // Installed Chrome apps enter Picture-in-Picture automatically when the user switches away.
        if (this.liveBadge) video.autoPictureInPicture = true;
        else video.disablePictureInPicture = true;
        video.addEventListener?.('enterpictureinpicture', showPip);
        video.addEventListener?.('leavepictureinpicture', () => leftPip(this, player));
        const held = this.held;
        if (held) video.addEventListener?.('loadeddata', () => {
            if (this.held !== held || this.player !== player) return;
            const release = () => {
                if (this.held === held) this.held = null;
                held.remove();
            };
            if (document.pictureInPictureElement === held.video) {
                video.requestPictureInPicture().catch(() => {}).finally(release);
            } else release();
        }, {once: true});
        player.src = '/cameras/api/ws?src=' + cameras[id].stream + '_' + quality;
    }

    inPip() {
        const pip = document.pictureInPictureElement;
        return Boolean(pip) && (pip === this.player?.video || pip === this.held?.video);
    }

    stop(keepPip = false) {
        if (!keepPip && this.held) {
            this.held.remove();
            this.held = null;
        }
        if (this.player) {
            this.zoom.setVideo(null);
            this.player.video.cancelVideoFrameCallback?.(this.frameCallback);
            this.player.remove();
            this.player = null;
        }
        this.snapshot?.abort();
        this.snapshot = null;
        if (this.still) {
            URL.revokeObjectURL(this.still.src);
            this.still.remove();
            this.still = null;
        }
    }

    rememberFrame(mediaTime) {
        if (mediaTime === this.mediaTime) return;
        this.mediaTime = mediaTime;
        this.frameAt = Date.now();
        lastFrames.set(this.id, this.frameAt);
    }

    async loadSnapshot() {
        const abort = new AbortController();
        this.snapshot = abort;
        try {
            const response = await fetch('/cameras/api/frame.jpeg?src=' + cameras[this.id].stream + '_' + this.quality, {
                cache: 'no-store',
                signal: abort.signal,
            });
            if (!response.ok) return;
            const frame = await response.blob();
            if (abort.signal.aborted || this.playing) return;
            const still = document.createElement('img');
            still.alt = '';
            still.className = 'cam-snapshot';
            still.src = URL.createObjectURL(frame);
            this.still = still;
            lastFrames.set(this.id, Date.now());
            this.picture.append(still);
        } catch {
            // A relay that cannot serve video may also have no snapshot.
        }
    }

    update(now, status) {
        if (!this.player) return;
        const video = this.player.video;
        if (!video.requestVideoFrameCallback && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && !video.paused) {
            this.rememberFrame(video.currentTime);
        }
        const stalledFor = now - (this.frameAt || this.started);
        this.playing = Boolean(this.frameAt && stalledFor < connectionGrace);
        const delayed = !this.playing && stalledFor >= connectionGrace;
        const reconnecting = !this.playing && (delayed || status?.online === false);
        this.element.classList.toggle('has-video', this.playing);
        this.element.classList.toggle('offline', reconnecting);
        this.message.hidden = this.playing;
        this.retry.hidden = !reconnecting;
        this.clock.hidden = reconnecting && !this.liveBadge;
        if (this.liveBadge) this.liveBadge.hidden = !this.playing;

        const timestamp = new Date(now);
        this.clock.dateTime = timestamp.toISOString();
        const time = clock.format(timestamp);
        this.clock.textContent = this.liveBadge ? `${date.format(timestamp)} ${time}` : time;
        const last = lastFrames.get(this.id);
        const age = last ? `last frame ${Math.max(0, Math.floor((now - last) / 1000))} s ago` : 'Waiting for a frame';
        this.label.textContent = reconnecting ? `Reconnecting… ${age}` : 'Connecting…';
        if (this.still) this.still.hidden = !reconnecting;

        if (delayed && !this.snapshot && status?.online) void this.loadSnapshot();
        if (stalledFor >= retryInterval) {
            const canUseMSE = 'MediaSource' in window || 'ManagedMediaSource' in window;
            this.start(this.id, this.quality, this.muted, canUseMSE && this.player.mode !== 'mse');
        }
    }

    info() {
        if (!this.player || !this.playing) return [];
        const {video} = this.player;
        return [video.srcObject instanceof MediaStream ? 'WebRTC' : 'MSE',
            video.videoWidth && `${video.videoWidth}×${video.videoHeight}`].filter(Boolean);
    }

    setMuted(muted) {
        this.muted = muted;
        if (!this.player) return;
        const video = this.player.video;
        video.muted = muted;
        if (!muted) void this.player.play();
    }
}

const stage = document.querySelector('#stage');
const wall = document.querySelector('#wall');
const live = new CameraFeed(stage.querySelector('[data-feed]'));
const tiles = Object.fromEntries(ids.map(id => [id, new CameraFeed(wall.querySelector(`[data-feed="${id}"]`), () => openCamera(id))]));
const tabs = [...document.querySelectorAll('[data-camera]')];
const qualities = [...document.querySelectorAll('[data-quality]')];
const nav = [...document.querySelectorAll('.navigation a[href^="#"]')];
const sound = document.querySelector('#sound');
const sections = {live: document.querySelector('#live'), all: document.querySelector('#all')};
const onlineCount = document.querySelector('#online-count');
const relayState = document.querySelector('#relay-state');
const relaySummary = document.querySelector('#relay-summary');
const wallSummary = document.querySelector('#wall-summary');
const wallQuality = document.querySelector('#wall-quality');
const liveMeta = document.querySelector('#live-meta');
const ptzPad = stage.querySelector('.cam-ptz');
const ptzButtons = ptzPad.querySelectorAll('[data-ptz]');
const ptzStatus = document.querySelector('#ptz-status');
const ptzByCamera = new Map();
const ptzKeys = new Map([
    ['ArrowLeft', 'left'], ['ArrowRight', 'right'], ['ArrowUp', 'up'], ['ArrowDown', 'down'],
]);

let selected = 'bed';
let quality = 'hd';
let muted = true;
let section;
let status = {};
let statusRequest;

function selectView() {
    if (!location.hash) history.replaceState(null, '', '#all');
    section = location.hash === '#live' ? 'live' : 'all';
    for (const [id, node] of Object.entries(sections)) node.classList.toggle('active', section === id);
    for (const link of nav) {
        const active = link.hash === '#' + section;
        link.classList.toggle('active', active);
        if (active) link.setAttribute('aria-current', 'page');
        else link.removeAttribute('aria-current');
    }
    // Views are tabs, not anchors: the browser's jump to #all lands the grid under the sticky mobile header.
    if (typeof window.scrollTo === 'function') window.scrollTo(0, 0);
    startVisible();
}

function startVisible() {
    // A camera in Picture-in-Picture keeps streaming while the page is hidden or shows the grid.
    const pip = live.inPip();
    if (!pip) {
        live.zoom.reset();
        live.stop();
    }
    for (const tile of Object.values(tiles)) {
        tile.zoom.reset();
        tile.stop();
    }
    if (document.hidden) {
        showPTZ();
        return;
    }
    if (section === 'all') {
        for (const id of ids) tiles[id].start(id, quality);
    } else if (!pip || !live.player || live.id !== selected || live.quality !== quality) {
        live.start(selected, quality, muted);
    }
    update();
}

function showPip() {
    pipButton.setAttribute('aria-pressed', live.inPip());
}

function leftPip(feed, player) {
    showPip();
    // Closing the window from another app or the grid stops the stream it was keeping alive.
    if (feed === live && feed.player === player && (document.hidden || section === 'all')) startVisible();
}

function selectCamera(id) {
    selected = id;
    document.querySelector('#live-name').textContent = cameras[id].name;
    for (const tab of tabs) {
        const active = tab.dataset.camera === id;
        tab.classList.toggle('active', active);
        tab.setAttribute('aria-pressed', active);
    }
}

function openCamera(id) {
    if (document.fullscreenElement === wall) void document.exitFullscreen().catch(() => {});
    selectCamera(id);
    location.hash = 'live';
}

function selectQuality(value) {
    quality = value;
    document.querySelector('#osd-quality').textContent = value.toUpperCase();
    for (const button of qualities) {
        const active = button.dataset.quality === value;
        button.classList.toggle('on', active);
        button.setAttribute('aria-pressed', active);
    }
}

function showSound() {
    sound.setAttribute('aria-pressed', !muted);
    sound.textContent = muted ? '🔇 Sound' : '🔊 Sound';
}

function showPTZ() {
    ptzPad.hidden = section !== 'live' || document.hidden || !live.playing || status[selected]?.online === false;
    const move = ptzByCamera.get(selected);
    for (const button of ptzButtons) button.disabled = Boolean(move?.pending);
    const message = move?.pending ? 'Moving…' : move?.message || '';
    if (ptzStatus.textContent !== message) ptzStatus.textContent = message;
}

async function moveCamera(direction) {
    const camera = selected;
    if (ptzPad.hidden || ptzByCamera.get(camera)?.pending) return;
    if (ptzPad.contains(document.activeElement)) stage.focus({preventScroll: true});
    const move = {pending: true, message: ''};
    ptzByCamera.set(camera, move);
    showPTZ();
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), 25000);
    try {
        const response = await fetch('/cameras/api/ptz', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({camera, direction}),
            signal: request.signal,
        });
        const result = await response.json();
        if (response.status === 503) move.message = 'No owner · retry';
        else if (result.reason === 'busy') move.message = 'Busy · retry';
        else if (result.state === 'rejected') move.message = 'Not sent · retry';
        else if (!response.ok || !['acknowledged', 'reconciled'].includes(result.state)) {
            move.message = 'Unconfirmed · check view';
        }
    } catch {
        move.message = 'Unconfirmed · check view';
    } finally {
        clearTimeout(timeout);
        move.pending = false;
        showPTZ();
    }
}

function update() {
    if (document.hidden) return;
    const now = Date.now();
    if (section === 'all') {
        for (const id of ids) tiles[id].update(now, status[id]);
        const playing = Object.values(tiles).filter(tile => tile.playing);
        const resolutions = [...new Set(playing.map(tile => tile.info()[1]).filter(Boolean))];
        wallQuality.textContent = [quality.toUpperCase() + ' streams', ...resolutions].join(' · ');
        const relays = [...new Set(ids.map(id => status[id]?.relay).filter(Boolean))];
        wallSummary.textContent = [relays.length && `Relay ${relays.join(', ')}`,
            `${playing.length} live`, `${ids.length - playing.length} reconnecting`].filter(Boolean).join(' · ');
    } else {
        live.update(now, status[selected]);
        const relay = status[selected]?.relay;
        const info = live.info();
        if (!info.length) info.push(live.label.textContent.startsWith('Reconnecting') ? 'Reconnecting…' : 'Connecting…');
        if (relay) info.push('relay ' + relay);
        liveMeta.textContent = info.join(' · ');
        if (live.player && live.player.video.muted !== muted) {
            muted = live.player.video.muted;
            showSound();
        }
    }
    showPTZ();
}

async function pollStatus() {
    if (document.hidden || statusRequest) return;
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), 4000);
    statusRequest = request;
    try {
        const response = await fetch(statusURL, {cache: 'no-store', signal: request.signal});
        if (!response.ok) throw new Error('Status unavailable');
        status = await response.json();
    } catch {
        status = {};
    } finally {
        clearTimeout(timeout);
        statusRequest = null;
    }
    const online = ids.filter(id => status[id]?.online);
    const known = ids.some(id => status[id]);
    onlineCount.textContent = `${known ? online.length : '—'} online`;
    onlineCount.parentElement.classList.toggle('online', online.length > 0);
    relayState.textContent = online.length ? 'Ready' : known ? 'Offline' : 'Unavailable';
    relayState.classList.toggle('warn', !online.length);
    document.querySelector('.status-dot').classList.toggle('warn', !online.length);
    const owner = status[selected]?.relay || status[online[0]]?.relay;
    relaySummary.textContent = ['3 cameras', 'WebRTC / MSE', owner && 'relay ' + owner].filter(Boolean).join(' · ');
    for (const tab of tabs) tab.querySelector('i').classList.toggle('warn', !status[tab.dataset.camera]?.online);
    for (const id of ids) tiles[id].element.querySelector('.wall-name i').classList.toggle('warn', !status[id]?.online);
    update();
}

for (const tab of tabs) tab.addEventListener('click', () => {
    if (selected === tab.dataset.camera) return;
    selectCamera(tab.dataset.camera);
    startVisible();
});
for (const button of qualities) button.addEventListener('click', () => {
    if (quality === button.dataset.quality) return;
    selectQuality(button.dataset.quality);
    try { localStorage.setItem('cameras.quality', quality); } catch {}
    startVisible();
});
for (const button of ptzButtons) button.addEventListener('click', () => void moveCamera(button.dataset.ptz));
document.addEventListener('keydown', event => {
    if (section !== 'live' || document.hidden || !['+', '-', '0'].includes(event.key) ||
        event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey ||
        event.target.isContentEditable || event.target.closest?.('input, textarea, select, [role="textbox"]')) return;
    event.preventDefault();
    if (event.key === '0') live.zoom.reset();
    else live.zoom.apply(live.zoom.scale * (event.key === '+' ? zoomStep : 1 / zoomStep));
});
sections.live.addEventListener('keydown', event => {
    const direction = ptzKeys.get(event.key);
    if (!direction || ptzPad.hidden || event.defaultPrevented || event.isComposing ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target.isContentEditable || event.target.closest('input, textarea, select, [role="textbox"]')) return;
    event.preventDefault();
    if (!event.repeat) void moveCamera(direction);
});
const sidebarToggle = document.querySelector('#sidebar-toggle');
function showSidebar(hidden) {
    document.body.classList.toggle('sidebar-hidden', hidden);
    sidebarToggle.setAttribute('aria-pressed', hidden);
    sidebarToggle.setAttribute('aria-label', hidden ? 'Show sidebar' : 'Hide sidebar');
}
try { showSidebar(localStorage.getItem('cameras.sidebar') === 'hidden'); } catch { showSidebar(false); }
sidebarToggle.addEventListener('click', () => {
    const hidden = !document.body.classList.contains('sidebar-hidden');
    showSidebar(hidden);
    try { localStorage.setItem('cameras.sidebar', hidden ? 'hidden' : 'shown'); } catch {}
});
try { const saved = localStorage.getItem('cameras.quality'); if (saved === 'hd' || saved === 'sd') selectQuality(saved); } catch {}
for (const button of document.querySelectorAll('[data-fullscreen]')) button.addEventListener('click', async () => {
    const target = document.getElementById(button.dataset.fullscreen);
    try {
        if (document.fullscreenElement === target) {
            await document.exitFullscreen();
        } else {
            await target.requestFullscreen();
            if (target === stage) await screen.orientation?.lock?.('landscape');
        }
    } catch {
        // Orientation lock and fullscreen depend on device support.
    }
});
const pipButton = document.querySelector('#pip');
pipButton.hidden = !document.pictureInPictureEnabled;
pipButton.addEventListener('click', async () => {
    try {
        if (document.pictureInPictureElement) await document.exitPictureInPicture();
        else await live.player?.video.requestPictureInPicture();
    } catch {
        // The browser may refuse before the stream has a frame.
    }
    showPip();
});
sound.addEventListener('click', () => {
    muted = !muted;
    live.setMuted(muted);
    showSound();
});
window.addEventListener('hashchange', selectView);
document.addEventListener('visibilitychange', () => {
    startVisible();
    if (document.hidden) statusRequest?.abort();
    else void pollStatus();
});
window.addEventListener('pagehide', () => {
    live.stop();
    for (const tile of Object.values(tiles)) tile.stop();
});
window.addEventListener('pageshow', event => {
    if (event.persisted) selectView();
});
selectView();
void pollStatus();
setInterval(update, 1000);
setInterval(pollStatus, 5000);
