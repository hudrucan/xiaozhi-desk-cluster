// VideoRTC from go2rtc v1.9.14. Keep the upstream modules unchanged.
import {VideoRTC} from './cameras/vendor/video-rtc.js';

const cameras = {
    bed: {name: 'Bed', stream: 'bed'},
    living: {name: 'Living room', stream: 'cam161'},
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
        this.video.disablePictureInPicture = true;
        this.video.setAttribute('aria-hidden', 'true');
    }

    disconnectedCallback() {
        clearTimeout(this.reconnectTID);
        this.reconnectTID = 0;
        this.ondisconnect();
    }
}
customElements.define('desk-camera-video', CameraVideo);

class CameraFeed {
    constructor(element) {
        this.element = element;
        this.picture = element.querySelector('.cam-picture');
        this.message = element.querySelector('.cam-reconnect');
        this.label = this.message.querySelector('span');
        this.retry = this.message.querySelector('button');
        this.clock = element.querySelector('time');
        this.liveBadge = element.querySelector('.live');
        this.retry.addEventListener('click', () => this.start(this.id, this.quality, this.muted));
    }

    start(id, quality, muted = true, mseOnly = false) {
        this.stop();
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
        const frame = (_, metadata) => {
            if (this.player !== player) return;
            this.rememberFrame(metadata.mediaTime);
            this.frameCallback = video.requestVideoFrameCallback(frame);
        };
        if (video.requestVideoFrameCallback) this.frameCallback = video.requestVideoFrameCallback(frame);
        player.src = '/cameras/api/ws?src=' + cameras[id].stream + '_' + quality;
    }

    stop() {
        if (this.player) {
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
const tiles = Object.fromEntries(ids.map(id => [id, new CameraFeed(wall.querySelector(`[data-feed="${id}"]`))]));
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

let selected = 'bed';
let quality = 'hd';
let muted = true;
let section;
let status = {};
let statusRequest;

function selectView() {
    if (!location.hash) history.replaceState(null, '', '#live');
    section = location.hash === '#all' ? 'all' : 'live';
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
    live.stop();
    for (const tile of Object.values(tiles)) tile.stop();
    if (document.hidden) return;
    if (section === 'all') {
        for (const id of ids) tiles[id].start(id, quality);
    } else {
        live.start(selected, quality, muted);
    }
    update();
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
for (const button of wall.querySelectorAll('[data-open]')) button.addEventListener('click', () => {
    if (document.fullscreenElement === wall) void document.exitFullscreen().catch(() => {});
    selectCamera(button.dataset.open);
    location.hash = 'live';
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
