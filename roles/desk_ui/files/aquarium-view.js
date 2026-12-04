/* Shared aquarium schedules with separate controls for HA and the cluster page. */
(() => {
'use strict';

const escape = value => String(value ?? '').replace(/[&<>"']/g, c => (
  {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]
));
const style = `
.aquarium{
  --aq-surface:var(--dc-surface,light-dark(#fffdf7,#1c170f));
  --aq-fill:var(--dc-hover,light-dark(#f2ebdd,#241e14));
  --aq-text:var(--dc-text,light-dark(#352a1b,#f3ead8));
  --aq-muted:var(--dc-muted,light-dark(#756754,#b9aa91));
  --aq-border:var(--dc-border,light-dark(#e0d5c3,#3d3221));
  --aq-green:var(--dc-green,light-dark(#267046,#82bf91));
  --aq-now:var(--dc-red,light-dark(#b53b31,#ed9282));
  box-sizing:border-box;container-type:inline-size;max-width:960px;margin:auto;
  background:var(--aq-surface);color:var(--aq-text);border:1px solid var(--aq-border);
  border-radius:16px;padding:clamp(12px,3vw,24px);font:14px/1.5 Inter,system-ui,sans-serif;
}
.aquarium[data-theme="light"]{color-scheme:light}
.aquarium[data-theme="dark"]{color-scheme:dark}
.aquarium *{box-sizing:border-box}
.aquarium h1,.aquarium h2,.aquarium h3,.aquarium p{margin:0}
.aquarium h1{font-size:22px;line-height:1.2}
.aquarium h2{font-size:14px}
.aquarium h3{font-size:13px}
.aquarium small,.aquarium .muted{color:var(--aq-muted);font-size:12px}
.aquarium .hero{
  display:grid;grid-template-columns:auto minmax(0,1fr) minmax(0,auto);align-items:center;
  gap:10px;margin:14px 0 18px;padding:10px;border-radius:12px;background:var(--aq-fill);
}
.aquarium .hero strong,.aquarium .hero small{display:block}
.aquarium .hero-next{text-align:right}
.aquarium .swatch{display:inline-block;border:1px solid var(--aq-border);border-radius:5px;vertical-align:middle}
.aquarium .hero .swatch{width:34px;height:34px;border-radius:8px}
.aquarium .detail-color{width:9px;height:9px;border-radius:50%;margin-right:6px}
.aquarium .timeline-heading{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.aquarium .clock,.aquarium .axis,.aquarium .hero{font-variant-numeric:tabular-nums}
.aquarium .clock{color:var(--aq-now);font-size:12px;font-weight:600;white-space:nowrap}
.aquarium .next-change{margin:2px 0 10px}
.aquarium .timeline{--label-width:clamp(92px,25%,148px);--lane-gap:8px}
.aquarium .lanes{position:relative;display:grid;gap:5px}
.aquarium .lane,.aquarium .axis-row{display:grid;grid-template-columns:var(--label-width) minmax(0,1fr);gap:var(--lane-gap)}
.aquarium .lane{align-items:center;min-height:26px}
.aquarium .lane-label{font-size:12px;line-height:1.2;overflow-wrap:anywhere}
.aquarium .lane-label small{display:table;margin-top:2px;font-size:11px}
.aquarium [data-state="On"]{color:var(--aq-green)}
.aquarium .track{
  --lane-color:var(--dc-gold,light-dark(#896019,#d5a85e));
  position:relative;height:22px;border-radius:5px;overflow:hidden;background:var(--aq-fill);
}
.aquarium .track[data-kind="aquarium_uv"]{--lane-color:light-dark(#6950c5,#9483f0)}
.aquarium .track[data-kind="biotope_leds"]{--lane-color:light-dark(#2f8f5b,#3fb37a)}
.aquarium .track[data-kind="dosing"]{--lane-color:light-dark(#2e72ce,#5b9bf5)}
.aquarium .track[data-kind="co2_reactor"]{--lane-color:var(--dc-faint,light-dark(#8b7d69,#8e8069))}
.aquarium .track:has(.empty){
  background:repeating-linear-gradient(135deg,var(--aq-fill) 0 6px,var(--aq-surface) 6px 12px);
}
.aquarium .band{
  position:absolute;bottom:0;height:100%;border-radius:3px;background:var(--lane-color);
  box-shadow:inset 0 0 0 1px rgb(0 0 0 / .14);
}
.aquarium .marker{width:3px;min-width:3px}
.aquarium .empty{display:block;padding:2px 6px;font-size:11px;color:var(--aq-muted)}
.aquarium .now-overlay{
  position:absolute;inset: -2px 0 -2px calc(var(--label-width) + var(--lane-gap));
  pointer-events:none;
}
.aquarium .now-line{position:absolute;top:0;bottom:0;width:2px;background:var(--aq-now);border-radius:1px}
.aquarium .axis{display:flex;justify-content:space-between;padding-top:4px;font-size:11px;color:var(--aq-muted)}
.aquarium .controls{
  display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));
  gap:4px 14px;margin-top:12px;
}
.aquarium .control{display:flex;align-items:center;justify-content:space-between;gap:8px;border-top:1px solid var(--aq-border)}
.aquarium .control small{display:block}
.aquarium button{
  min-height:44px;min-width:68px;padding:0 8px;border:1px solid var(--aq-border);border-radius:9px;
  background:var(--aq-surface);color:var(--aq-text);font:inherit;font-size:12px;cursor:pointer;
}
.aquarium button:hover:not(:disabled){background:var(--aq-fill)}
.aquarium button:disabled{cursor:default;opacity:.6}
.aquarium details{margin-top:8px;border-top:1px solid var(--aq-border)}
.aquarium summary{min-height:44px;padding:11px 0;cursor:pointer;color:var(--aq-text)}
.aquarium .schedule-details{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,245px),1fr));gap:12px}
.aquarium .schedule-details section{padding:12px;border:1px solid var(--aq-border);border-radius:9px;min-width:0}
.aquarium .schedule-details ul{list-style:none;margin:6px 0 0;padding:0;font-size:12px}
.aquarium .schedule-details li+li{border-top:1px solid var(--aq-border)}
.aquarium .schedule-details li{padding:3px 0}
.aquarium .schedule-details li:first-child{padding-top:0}
.aquarium .schedule-details li:last-child{padding-bottom:0}
.aquarium summary:focus-visible{outline:2px solid var(--dc-gold,var(--aq-text));outline-offset:2px}
@container (max-width:300px){
  .aquarium .hero{grid-template-columns:auto minmax(0,1fr)}
  .aquarium .hero-next{grid-column:2;text-align:left}
}
`;

const dayMinutes = 1440;
const vietnamOffset = 7 * 60;
const weekdays = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const dosingNames = new Map([
  ['channel_1', 'Macros'], ['channel_2', 'Water change'], ['channel_3', 'Micros'], ['channel_4', 'Fe'],
]);
const laneOrder = new Map([
  'bar_light', 'biotope_leds', 'aquarium_uv', 'dosing', 'co2_reactor', 'printer_3d',
].map((id, index) => [id, index]));

function minutes(value) {
  const match = /^(\d{2}):(\d{2})$/.exec(value);
  if (!match || Number(match[1]) >= 24 || Number(match[2]) >= 60) return null;
  return Number(match[1]) * 60 + Number(match[2]);
}

function points(timer) {
  if (timer.enabled !== true) return null;
  let at = timer.at;
  if (timer.repeat === 'cron') {
    const fields = typeof at === 'string' ? at.trim().split(/\s+/) : [];
    if (fields.length !== 5 || !/^\d{1,2}$/.test(fields[0]) || !/^\d{1,2}$/.test(fields[1])) return null;
    at = fields[1].padStart(2, '0') + ':' + fields[0].padStart(2, '0');
  }
  const minute = minutes(at);
  if (minute === null || ![undefined, 'Asia/Ho_Chi_Minh', 'UTC'].includes(timer.timezone)) return null;
  return timer.timezone === 'UTC' ? (minute + vietnamOffset) % dayMinutes : minute;
}

function scheduledDays(timer, at) {
  const shift = timer.timezone === 'UTC' && at < vietnamOffset ? 1 : 0;
  let selected = weekdays;
  switch (timer.repeat) {
    case undefined:
    case 'daily': break;
    case 'weekdays': selected = weekdays.slice(1, 6); break;
    case 'weekend': selected = ['Sun', 'Sat']; break;
    case 'cron': {
      const [, , day, month, expression] = timer.at.trim().split(/\s+/);
      if (day !== '*' || month !== '*') return [];
      if (expression === '*') break;
      if (!/^[0-7](?:-[0-7])?(?:,[0-7](?:-[0-7])?)*$/.test(expression)) return [];
      selected = [];
      for (const part of expression.split(',')) {
        const [first, last = first] = part.split('-').map(Number);
        if (last < first) return [];
        for (let index = first; index <= last; index++) selected.push(weekdays[index % 7]);
      }
      break;
    }
    default: selected = typeof timer.repeat === 'string' ? timer.repeat.split(',').map(day => day.trim()) : [];
  }
  return weekdays.map((_, index) => index).filter(index => selected.includes(weekdays[(index - shift + 7) % 7]));
}

function actionFor(timer) {
  return timer.action || ({on_default: 'on', on: 'on', off: 'off'})[timer.type];
}

function dosingLabel(timer) {
  return dosingNames.get(timer.channel) || 'Dosing';
}

function timerList(device) {
  return Array.isArray(device.timers) ? device.timers.filter(t => t && typeof t === 'object') : [];
}

function schedule(device, weekday) {
  const events = [];
  for (const timer of timerList(device)) {
    const at = points(timer);
    const action = actionFor(timer);
    if (at === null || !['on', 'off'].includes(action)) continue;
    const days = scheduledDays(timer, at);
    for (let offset = -7; offset <= 7; offset++) {
      if (days.includes((weekday + offset + 7) % 7)) {
        events.push({at: at + offset * dayMinutes, action, timer, device});
      }
    }
  }
  return events.sort((a, b) => a.at - b.at);
}

function timeLabel(at, weekday) {
  const day = Math.floor(at / dayMinutes);
  const minute = at - day * dayMinutes;
  const clock = String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0');
  if (day === 1) return 'Tomorrow ' + clock;
  if (day > 1) return weekdays[(weekday + day) % 7] + ' ' + clock;
  return clock;
}

function validColor(color) {
  return typeof color === 'string' && /^#[0-9a-f]{6}$/i.test(color);
}

function lightPreset(timer) {
  return validColor(timer.color) && Number.isInteger(timer.brightness) &&
    timer.brightness >= 0 && timer.brightness <= 100;
}

function changeLabel(event) {
  if (event.action === 'off') return 'Off';
  if (event.device.id === 'bar_light' && lightPreset(event.timer)) return event.timer.brightness + '%';
  return event.device.id === 'dosing' ? 'Start' : 'On';
}

function percent(minute) {
  return (minute / dayMinutes * 100).toFixed(4) + '%';
}

function band(start, end, event, preset = false) {
  const position = end === null ? '' : 'width:' + percent(end - start) + ';';
  const fill = preset ? `background:${event.timer.color};height:${Math.max(22, event.timer.brightness)}%;` : '';
  const name = event.device.id === 'dosing' && event.timer.channel ? 'Dosing · ' + dosingLabel(event.timer) : event.device.name;
  const title = `${name} · ${timeLabel(event.at)} · ${changeLabel(event)}`;
  return `<span class="band${end === null ? ' marker' : ''}" title="${escape(title)}" style="left:${percent(start)};${position}${fill}"></span>`;
}

function timelineSegments(device, events) {
  const today = events.filter(event => event.at >= 0 && event.at < dayMinutes);
  if (device.id === 'dosing') {
    return today.filter(event => event.action === 'on').map(event => ({start: event.at, end: null, event}));
  }
  const previous = events.findLast(event => event.at < 0);
  const visible = previous ? [previous, ...today] : today;
  const following = events.find(event => event.at >= dayMinutes);
  const hasOff = events.some(event => event.action === 'off');
  return visible.flatMap((event, index) => {
    if (event.action !== 'on') return [];
    const end = visible[index + 1]?.at ?? following?.at;
    const preset = device.id === 'bar_light' && lightPreset(event.timer);
    if (device.id === 'bar_light' && !preset) return [];
    if (end === undefined || (!preset && !hasOff)) {
      return event.at >= 0 ? [{start: event.at, end: null, event, preset}] : [];
    }
    const start = Math.max(0, event.at);
    const stop = Math.min(dayMinutes, end);
    return stop > start ? [{start, end: stop, event, preset}] : [];
  });
}

function timeline(device, events) {
  return timelineSegments(device, events).map(({start, end, event, preset}) => band(start, end, event, preset)).join('');
}

function hero(events, now, weekday) {
  const current = events.findLast(event => event.at <= now);
  const next = events.find(event => event.at > now);
  const preset = current?.action === 'on' && lightPreset(current.timer);
  return `<div class="hero">
    <span class="swatch" style="${preset ? 'background:' + current.timer.color : ''}" aria-hidden="true"></span>
    <div><strong>Bar light${current ? ' · ' + changeLabel(current) : ''}</strong>
      <small>${current ? timeLabel(current.at) + ' scheduled preset' : 'Preset unavailable'}</small></div>
    <div class="hero-next"><small>Next preset</small>
      <strong>${next ? timeLabel(next.at, weekday) + ' · ' + changeLabel(next) : 'Unavailable'}</strong></div>
  </div>`;
}

function dayLabel(days) {
  if (days.length === 7) return 'Daily';
  if (days.join() === '1,2,3,4,5') return 'Weekdays';
  if (days.join() === '0,6') return 'Weekends';
  return [1, 2, 3, 4, 5, 6, 0].filter(day => days.includes(day)).map(day => weekdays[day]).join(', ');
}

function switchDetails(device, describe) {
  const week = dayMinutes * 7;
  const events = schedule(device, 0);
  const times = new Map();
  const formsInterval = (on, off) => on?.action === 'on' && off?.action === 'off' &&
    off.at > on.at && off.at - on.at < dayMinutes;
  for (const [index, event] of events.entries()) {
    if (event.at < 0 || event.at >= week || formsInterval(events[index - 1], event)) continue;
    const end = events[index + 1];
    const at = event.at % dayMinutes;
    const time = timeLabel(at);
    const stop = formsInterval(event, end) ? timeLabel(end.at % dayMinutes) : null;
    const label = describe ? describe(time, stop, changeLabel(event)) : stop ? time + '–' + stop
      : time + ' · ' + changeLabel(event);
    if (!times.has(label)) times.set(label, {at, days: []});
    times.get(label).days.push(Math.floor(event.at / dayMinutes));
  }
  return [...times.entries()].sort((a, b) => a[1].at - b[1].at)
    .map(([label, {days}]) => {
      const recurrence = dayLabel([...new Set(days)]);
      return describe && recurrence === 'Daily' ? label : recurrence + ' · ' + label;
    });
}

function timerFallback(timer) {
  return {once: 'One-time timer', duration: 'Duration timer', countdown: 'Countdown timer'}[timer.type]
    || (timer.repeat === 'unsupported_calendar' ? 'Calendar-based timer' : 'Timer time unavailable');
}

function timerDetails(device, timer) {
  const at = points(timer);
  const days = at === null ? [] : scheduledDays(timer, at);
  const action = actionFor(timer);
  const channel = device.id === 'dosing' ? dosingLabel(timer) + ' · ' : '';
  if (!days.length || !['on', 'off'].includes(action)) {
    return channel + timerFallback(timer);
  }
  if (device.id === 'dosing') {
    return channel + dayLabel(days) + ' ' + timeLabel(at) + (action === 'off' ? ' · Off' : '');
  }
  const event = {device, timer, action};
  const preset = device.id === 'bar_light' && action === 'on' && lightPreset(timer);
  const color = preset ? `<span class="swatch detail-color" style="background:${timer.color}" aria-hidden="true"></span>` : '';
  // Colour-mode timers (HSV) drive RGB only, so white is 0, matching the HA table.
  const [r, g, b] = preset ? [1, 3, 5].map(i => parseInt(timer.color.slice(i, i + 2), 16)) : [];
  const code = preset ? ` <small class="muted">W 0 · R ${r} · G ${g} · B ${b}</small>` : '';
  return color + (days.length === 7 ? '' : dayLabel(days) + ' · ') + timeLabel(at) + ' · ' + changeLabel(event) + code;
}

function details(devices) {
  const device = devices[0];
  const individual = ['dosing', 'bar_light'].includes(device.id);
  const timers = devices.flatMap(timerList).filter(timer => timer.enabled === true);
  const listed = timers.filter(timer => {
    const at = points(timer);
    return individual || at === null || !scheduledDays(timer, at).length || !['on', 'off'].includes(actionFor(timer));
  }).sort((a, b) => (points(a) ?? dayMinutes) - (points(b) ?? dayMinutes));
  const lines = [...(individual ? [] : switchDetails(device)), ...listed.map(timer => timerDetails(device, timer))];
  return `<section><h3>${escape(device.id === 'dosing' ? 'Dosing' : device.name)}</h3>
    ${validColor(device.color) ? `<span class="swatch detail-color" style="background:${device.color}"></span><small>Observed color</small>` : ''}
    ${device.schedule_state ? `<div class="muted">${escape(device.schedule_state)}</div>` : ''}
    ${device.next && device.id !== 'dosing' ? `<div class="muted">Reported next · ${escape(device.next)}</div>` : ''}
    ${lines.length ? '<ul>' + [...new Set(lines)].map(line => `<li>${line}</li>`).join('') + '</ul>'
      : '<small>No enabled schedule reported</small>'}
  </section>`;
}

function render(devices, controls = false, now = new Date(), darkMode) {
  const local = new Date(now.getTime() + vietnamOffset * 60000);
  const minute = local.getUTCHours() * 60 + local.getUTCMinutes();
  const weekday = local.getUTCDay();
  const rows = devices.map(device => ({device, events: schedule(device, weekday)}))
    .sort((a, b) => (laneOrder.get(a.device.id) ?? laneOrder.size) - (laneOrder.get(b.device.id) ?? laneOrder.size));
  const next = rows.map(({events}) => events.find(event => event.at > minute))
    .filter(Boolean).sort((a, b) => a.at - b.at)[0];
  const light = rows.find(({device}) => device.id === 'bar_light');
  const lanes = new Map();
  for (const {device, events} of rows) {
    const lane = lanes.get(device.id);
    if (device.id === 'dosing' && lane) {
      lane.device = {id: 'dosing', name: 'Dosing'};
      lane.events.push(...events);
      lane.devices.push(device);
    } else {
      lanes.set(device.id, {device, devices: [device], events: events.slice()});
    }
  }
  const theme = typeof darkMode === 'boolean' ? ` data-theme="${darkMode ? 'dark' : 'light'}"` : '';
  if (!controls && !rows.length) return '';
  return `<style>${style}</style><section class="aquarium${controls ? '' : ' dc-surface'}"${theme}>
    ${controls ? '<h1>Aquarium</h1>' : ''}
    ${hero(light?.events ?? [], minute, weekday)}
    <div class="timeline-heading">
      <h2 class="dc-label">Today <small>· Vietnam time</small></h2>
      <span class="clock">Now ${timeLabel(minute)}</span>
    </div>
    <p class="muted next-change">Next change · ${next
      ? timeLabel(next.at, weekday) + ' · ' + escape(next.device.name) + ' · ' + changeLabel(next)
      : 'Unavailable'}</p>
    ${lanes.size ? `<div class="timeline">
      <div class="lanes">${[...lanes.values()].map(({device, events}) => `<div class="lane">
        <div class="lane-label">${escape(device.name)}${device.state ? `<small class="dc-role" data-state="${escape(device.state)}">${escape(device.state)}</small>` : ''}</div>
        <div class="track" data-kind="${escape(device.id)}">${events.length ? timeline(device, events) :
          `<span class="empty">${timerList(device).some(timer => timer.enabled === true) ? 'No recurring schedule' : 'No schedule reported'}</span>`}</div>
      </div>`).join('')}
        <div class="now-overlay" aria-hidden="true"><span class="now-line" style="left:${percent(minute)}"></span></div>
      </div>
      <div class="axis-row"><div></div><div class="axis"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div></div>
    </div>` : ''}
    ${controls ? `<div class="controls">${rows.map(({device}) => `<div class="control">
      <div><strong>${escape(device.name)}</strong><small data-state="${escape(device.state)}">${escape(device.state)}</small></div>
      <button data-id="${escape(device.entity)}" ${!['On', 'Off'].includes(device.state) ? 'disabled' : ''} aria-label="Toggle ${escape(device.name)}">${device.state === 'On' ? 'Turn off' : 'Turn on'}</button>
    </div>`).join('')}</div>` : ''}
    ${rows.length ? `<details><summary>Schedule details</summary><div class="schedule-details">${[...lanes.values()].map(lane => details(lane.devices)).join('')}</div></details>` : ''}
  </section>`;
}

const rendered = new WeakMap();
function mount(root, ...args) {
  const html = render(...args);
  if (rendered.get(root) === html) return;
  rendered.set(root, html);
  const wasOpen = root.querySelector('details')?.open;
  const active = root.activeElement || root.ownerDocument?.activeElement;
  const hasFocus = active && root.contains(active);
  const focusedButton = hasFocus && active.dataset?.id;
  const focusedSummary = hasFocus && active.tagName === 'SUMMARY';
  root.innerHTML = html;
  const disclosure = root.querySelector('details');
  if (wasOpen && disclosure) disclosure.open = true;
  if (focusedSummary) disclosure?.querySelector('summary')?.focus();
  else if (focusedButton) {
    [...root.querySelectorAll('button[data-id]')].find(button => button.dataset.id === focusedButton)?.focus();
  }
}

window.DeskAquarium = {
  render, mount, points, escape, dayMinutes, vietnamOffset, schedule, timeLabel, changeLabel,
  percent, timelineSegments, timerList, scheduledDays, dayLabel, switchDetails, actionFor,
  lightPreset, timerFallback, timerDetails, dosingNames, dosingLabel,
};
})();

/* Cluster Aquarium page. Home Assistant continues to use DeskAquarium.render/mount. */
(() => {
'use strict';

const aq = window.DeskAquarium;
const api = '/api/cluster/aquarium';
const tabs = {
  today: {title: 'Today', path: api + '?view=today', interval: 15000},
  devices: {title: 'Devices', path: api + '?view=devices', interval: 15000},
  feeding: {title: 'Feeding', path: api + '/feeder', interval: 0},
  water: {title: 'Water', path: api + '/water', interval: 0},
  schedules: {title: 'Schedules', path: api + '?view=schedules', interval: 60000},
};

function tabFor(hash) {
  const name = hash.slice(1);
  return Object.hasOwn(tabs, name) ? name : 'today';
}

function createPolling({read, render, fail, interval = name => tabs[name].interval,
  setTimer = setTimeout, clearTimer = clearTimeout}) {
  let tab = 'today';
  let visible = false;
  let timer;
  let controller;

  function stop() {
    clearTimer(timer);
    timer = undefined;
    controller?.abort();
    controller = undefined;
  }

  async function refresh() {
    stop();
    if (!visible) return;
    const name = tab;
    const active = new AbortController();
    controller = active;
    try {
      const data = await read(name, active.signal);
      if (!active.signal.aborted) render(name, data);
    } catch (error) {
      if (!active.signal.aborted) fail(name, error);
    } finally {
      if (!active.signal.aborted) {
        const delay = interval(name);
        if (delay) timer = setTimer(refresh, delay);
      }
    }
  }

  return {
    open(name, show) {
      tab = name;
      visible = show;
      return refresh();
    },
    refresh,
    stop,
  };
}

function parseFeedTime(value) {
  return typeof value === 'string' && value.length === 5 && /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(value)
    ? Number(value.slice(0, 2)) * 60 + Number(value.slice(3)) : null;
}

window.DeskAquariumPage = {tabFor, createPolling, parseFeedTime};
if (typeof document === 'undefined' || !document.getElementById('feed-form')) return;

const {escape, schedule, timeLabel, changeLabel, percent, timelineSegments, timerList, points,
  scheduledDays, dayLabel, switchDetails, actionFor, lightPreset, timerFallback, timerDetails, dosingNames,
  dosingLabel, vietnamOffset} = aq;
const byId = id => document.getElementById(id);
const equipment = new Map([
  ['bar_light', 'Bar light'], ['biotope_leds', 'Biotope LEDs'], ['aquarium_uv', 'Aquarium UV'],
]);
const devices = new Map([...equipment, ['dosing', 'Dosing']]);
const metrics = ['temp', 'ph', 'tds', 'gh', 'kh', 'nh3', 'no2', 'no3', 'po4'];
const limits = {nh3: 0, no2: 0, no3: 20, po4: 1};
const danger = (key, value) => value != null && value > limits[key];
const count = (number, label) => number + ' ' + label + (number === 1 ? '' : 's');
const activeFeeds = feeder => (feeder?.feeds || []).filter(feed => feed.enabled);
const localDate = () => new Date(Date.now() + vietnamOffset * 60000);
const localDay = () => localDate().toISOString().slice(0, 10);
const shortDate = new Intl.DateTimeFormat('en-GB', {day: '2-digit', month: 'short', timeZone: 'UTC'});
const feedForm = byId('feed-form');
const waterForm = byId('water-form');
const portal = byId('view');
const nav = [...document.querySelectorAll('.navigation a[href^="#"]')];
let tab;
let days = 90;
let feeder = null;
let tests = [];
let feedEdit = null;
let waterEdit = null;
let deviceSnapshot = null;
let controls = [];
let pendingPower = null;
const powerConfirmWindow = 8000;
let failedPower = null;
const writing = new Set();

function setMarkup(id, html) {
  const root = byId(id);
  if (root.rendered !== html) {
    root.rendered = html;
    root.innerHTML = html;
  }
}

function stampAge(date) {
  const difference = Math.round((Date.parse(localDay()) - Date.parse(date.slice(0, 10))) / 86400000);
  if (!difference) return 'Today';
  if (difference === 1) return 'Yesterday';
  return difference > 1 ? count(difference, 'day') + ' ago' : shortDate.format(new Date(date));
}

function deviceRows(snapshot) {
  const now = localDate();
  const minute = now.getUTCHours() * 60 + now.getUTCMinutes();
  const weekday = now.getUTCDay();
  const rows = new Map([...devices].map(([id, name]) => {
    const source = snapshot?.devices?.find(device => device.id === id);
    const row = {...source, id, name, state: source?.state || 'Unavailable'};
    return [id, {...row, events: schedule(row, weekday), timers: timerList(row).filter(timer => timer.enabled)}];
  }));
  const light = rows.get('bar_light');
  const preset = light.events.findLast(event => event.at <= minute);
  const brightness = light.state === 'On' && preset?.action === 'on' && lightPreset(preset.timer)
    ? changeLabel(preset) : '';
  return {rows, minute, weekday, brightness};
}

function summary(id, title, detail, warn = false) {
  byId(id + '-summary').textContent = title;
  const item = byId(id + '-detail');
  item.textContent = detail;
  item.classList.toggle('up', warn);
}

function waterSummary(recent) {
  const [latest, previous] = recent || [];
  if (!latest) return ['—', recent ? 'No test logged' : 'Log unavailable'];
  const warned = Object.keys(limits).filter(key => danger(key, latest[key]));
  const highlighted = warned[0] || (latest.no3 != null ? 'no3' : null);
  let detail = latest.note || 'Latest water test';
  if (highlighted) {
    detail = (highlighted === 'nh3' ? 'NH3' : highlighted.toUpperCase()) + ' ' + latest[highlighted];
    const prior = previous?.[highlighted];
    if (prior != null && prior !== latest[highlighted]) detail += prior < latest[highlighted] ? ' · rising' : ' · falling';
    if (warned.length > 1) detail += ' · ' + warned.slice(1).map(key => key.toUpperCase() + ' ' + latest[key]).join(' · ');
  }
  return [stampAge(latest.date), detail, warned.length > 0];
}

function paintToday(data) {
  const {rows, minute, weekday, brightness} = deviceRows(data);
  const light = rows.get('bar_light');
  const lights = [...equipment.keys()].map(id => rows.get(id));
  const on = lights.filter(row => row.state === 'On');
  const nextPreset = light.events.find(event => event.at > minute);
  const nextDose = rows.get('dosing').events.find(event => event.at > minute && event.action === 'on');
  const feeds = activeFeeds(data?.feeder);
  const nextFeed = feeds.find(feed => parseFeedTime(feed.time) > minute) || feeds[0];
  const feedTime = nextFeed && (parseFeedTime(nextFeed.time) <= minute ? 'Tomorrow ' : '') + nextFeed.time;
  summary('lights', lights.every(row => ['On', 'Off'].includes(row.state))
    ? on.length + ' of ' + lights.length + ' on' : 'State unavailable',
    on.map(row => row.name + (row === light && brightness ? ' ' + brightness +
      (nextPreset ? ' until ' + timeLabel(nextPreset.at, weekday) : '') : '')).join(' · '));
  summary('feeder', nextFeed ? 'Next ' + feedTime : '—', nextFeed
    ? count(nextFeed.portions, 'portion') + ' · ' + count(feeds.length, 'feed') + ' today'
    : data?.feeder ? 'No feeds scheduled' : 'Schedule unavailable');
  summary('water', ...waterSummary(data?.water));
  summary('dosing', nextDose ? 'Next ' + timeLabel(nextDose.at, weekday) : '—',
    nextDose ? dosingLabel(nextDose.timer) : 'No dose scheduled');

  const now = '<i class="now" aria-hidden="true" style="left:' + percent(minute) + '"></i>';
  const bands = [...rows.values()].map(row => {
    const color = row.id === 'biotope_leds' ? '#78b77f' : '#9b8cf0';
    const segments = timelineSegments(row, row.events).map(({start, end, event, preset}) => {
      const title = (row.id === 'dosing' ? dosingLabel(event.timer) : row.name) + ' · ' +
        timeLabel(start) + ' · ' + changeLabel(event);
      const level = preset ? ';top:auto;height:' + Math.max(22, event.timer.brightness) + '%' : '';
      const fill = end === null ? '' : 'width:' + percent(end - start) + ';background:' + (preset ? event.timer.color : color) + level;
      return '<i class="' + (end === null ? 'tick' : 'band') + '" title="' + escape(title) +
        '" style="left:' + percent(start) + ';' + fill + '"></i>';
    }).join('');
    const note = !segments && row.schedule_state ? '<em class="lane-note">' + escape(row.schedule_state) + '</em>' : '';
    return '<span>' + escape(row.name) + '</span><div class="lane">' + segments + note + now + '</div>';
  }).join('');
  const ticks = feeds.map(feed => '<i class="feed" title="' + escape(feed.time + ' · ' + count(feed.portions, 'portion')) +
    '" style="left:' + percent(parseFeedTime(feed.time)) + '"></i>').join('');
  setMarkup('timeline', bands + '<span>Feeder <span class="manual">· manual</span></span><div class="lane">' +
    ticks + now + '</div><div class="axis"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>');
}

function toggle(label, attr, on, disabled) {
  return '<label class="toggle"><input type="checkbox" role="switch" aria-label="' + escape(label) + '" ' + attr +
    (on ? ' checked' : '') + (disabled ? ' disabled' : '') + '><span class="toggle-track" aria-hidden="true"></span></label>';
}

function paintDevices() {
  const {rows, minute, weekday, brightness} = deviceRows(deviceSnapshot);
  const pump = rows.get('dosing');
  const channels = [...dosingNames];
  // Match the mock's Water change, Macros, Micros, Fe order.
  [channels[0], channels[1]] = [channels[1], channels[0]];
  controls = [
    ...[...equipment].map(([id, name]) => ({id, device: id, name, state: rows.get(id).state})),
    ...channels.map(([id, name]) => ({
      id, device: 'dosing', channel: id, name,
      state: ['Stale', 'Unavailable'].includes(pump.state) ? pump.state : pump.channels?.[id] || 'Unknown',
      next: pump.events.find(event => event.at > minute && event.action === 'on' && event.timer.channel === id),
    })),
  ];
  const focused = document.activeElement?.dataset?.power;
  const html = controls.map(control => {
    const pending = pendingPower?.id === control.id ? pendingPower : null;
    const known = control.state === 'On' || control.state === 'Off';
    // Only a confirmed POST may update the checkbox before GET catches up.
    const on = pending?.confirmed ? pending.on : control.state === 'On';
    control.disabled = !known || !deviceSnapshot?.write_enabled || pendingPower !== null;
    const failure = failedPower?.id === control.id ? failedPower : null;
    let status = control.state;
    if (on && control.id === 'bar_light' && brightness) status += ' · ' + brightness;
    if (control.channel && known) status += ' · ' + (control.next ? 'next ' + timeLabel(control.next.at, weekday) : 'no enabled schedule');
    if (pending) status = 'Waiting for confirmation…';
    else if (failure) status = failure.message;
    return '<div class="dev"><div>' + escape(control.name) + '<small' + (failure ? ' class="error" role="alert"' : '') +
      '>' + escape(status) + '</small></div>' +
      toggle(control.name, 'data-power="' + control.id + '"', on, control.disabled) + '</div>';
  });
  setMarkup('equipment-rows', html.slice(0, equipment.size).join(''));
  setMarkup('dosing-rows', html.slice(equipment.size).join(''));
  if (focused && document.activeElement === document.body) restorePowerFocus(focused);
}

function restorePowerFocus(id) {
  portal.querySelector('input[data-power="' + id + '"]:enabled')?.focus({preventScroll: true});
}

function paintSchedules(data) {
  const {rows} = deviceRows(data);
  const line = (name, value, html = false) => '<div class="sched"><span>' + escape(name) + '</span><span>' +
    (html ? value : escape(value)) + '</span></div>';
  const stale = row => row.schedule_status === 'cloud_stale'
    ? row.schedule_state || 'Schedule stale' : '';
  const timerText = (row, timer) => {
    const at = points(timer);
    const days = at === null ? [] : scheduledDays(timer, at);
    const action = actionFor(timer);
    if (!days.length || !['on', 'off'].includes(action)) return {at, recurrence: '', text: timerFallback(timer)};
    const label = changeLabel({device: row, timer, action}).toLowerCase();
    return {at, recurrence: dayLabel(days), text: timeLabel(at) + (row.id === 'dosing' && action === 'on' ? '' : ' ' + label)};
  };
  function timerGroup(row, timers) {
    const groups = new Map();
    for (const {recurrence, text} of timers.map(timer => timerText(row, timer))
      .sort((a, b) => (a.at ?? 1440) - (b.at ?? 1440))) {
      if (!groups.has(recurrence)) groups.set(recurrence, []);
      groups.get(recurrence).push(text);
    }
    return [...groups].map(([recurrence, entries]) =>
      (recurrence ? recurrence + ' · ' : '') + [...new Set(entries)].join(' · ')).join(' / ');
  }
  const light = rows.get('bar_light');
  const gear = [...equipment.keys()].slice(1).map(id => {
    const row = rows.get(id);
    const fallback = row.timers.filter(timer => !timerText(row, timer).recurrence).map(timerFallback);
    return line(row.name, [...new Set([stale(row), ...switchDetails(row), ...fallback].filter(Boolean))].join(' / ') ||
      row.schedule_state || 'No schedule reported');
  });
  const presets = light.timers.filter(timer => timer.enabled === true)
    .sort((a, b) => (points(a) ?? dayMinutes) - (points(b) ?? dayMinutes))
    .map(timer => '<div class="preset">' + timerDetails(light, timer) + '</div>');
  const pump = rows.get('dosing');
  const unscheduled = [];
  const dose = [...dosingNames, ['', 'Dosing']].map(([id, name]) => {
    const timers = pump.timers.filter(timer => (dosingNames.has(timer.channel) ? timer.channel : '') === id);
    if (timers.length) return line(name, [stale(pump), timerGroup(pump, timers)].filter(Boolean).join(' / '));
    if (id) unscheduled.push(name);
    return '';
  });
  setMarkup('schedule-rows', (presets.length ? line(light.name, presets.join(''), true)
    : line(light.name, light.schedule_state || 'No schedule reported')) +
    gear.join('') + dose.join('') +
    (unscheduled.length ? line(unscheduled.join(' · '), stale(pump) || 'No enabled schedule') : ''));
  const feeds = activeFeeds(data?.feeder);
  byId('schedule-feeds').textContent = feeds.length ? 'Daily · ' +
    feeds.map(feed => feed.time + ' ×' + feed.portions).join(' · ') : data?.feeder ? 'No enabled feeds' : 'Schedule unavailable';
}

function status(name, text, error = false) {
  const element = byId(name + '-status');
  element.textContent = text;
  element.classList.toggle('error', error);
}

function saved(replicas, date) {
  const relative = date && stampAge(date);
  return (replicas === 3 ? 'Saved to all 3 nodes' : replicas === 2 ? 'Saved to 2 of 3 nodes' : 'Saved') +
    (relative && relative !== 'Today' ? ' · ' + relative.toLowerCase() : '');
}

function paintFeeds() {
  const flows = feeder?.feeds || [];
  byId('feed-heading').textContent = count(activeFeeds(feeder).length, 'feed') + ' a day';
  const busy = writing.has('feeding') || !feeder;
  byId('feed-save').disabled = busy;
  byId('feed-delete').disabled = busy;
  setMarkup('feed-rows', flows.map(feed => '<div class="feed-item' + (feed.enabled ? '' : ' off') +
    '"><strong>' + escape(feed.time) + '</strong><span>' + count(feed.portions, 'portion') +
    (feed.note ? '<small>' + escape(feed.note) + '</small>' : '') + '</span>' +
    toggle('Feed at ' + feed.time, 'data-feed-toggle="' + escape(feed.id) + '"', feed.enabled, busy) +
    '<button class="icon-btn" aria-label="Edit feed at ' + escape(feed.time) + '" data-feed-edit="' + escape(feed.id) +
    '"' + (busy ? ' disabled' : '') + '>✎</button></div>').join(''));
}

function editFeed(feed) {
  feedEdit = feed?.id || null;
  feedForm.elements.time.value = feed?.time || '';
  feedForm.elements.portions.value = feed?.portions || 1;
  feedForm.elements.note.value = feed?.note || '';
  byId('feed-edit-actions').hidden = !feed;
  byId('feed-save').textContent = feed ? 'Save feed' : 'Add feed';
  if (feed) feedForm.elements.time.focus();
}

function editWater(test) {
  waterEdit = test?.id || null;
  waterForm.elements.date.value = test?.date || localDay();
  for (const key of [...metrics, 'note']) waterForm.elements[key].value = test?.[key] ?? '';
  byId('test-mode').textContent = test ? 'Edit test' : 'New test';
  byId('test-heading').textContent = test ? 'Edit a water test' : 'Log a water test';
  byId('water-delete').hidden = !test;
  byId('water-cancel').hidden = !test;
  if (test) waterForm.elements.date.focus();
}

function trend(fields, label, unit) {
  const series = fields.map(key => tests.filter(test => test[key] != null).map(test => ({date: test.date, value: test[key]})).reverse());
  const all = series.flat();
  const values = all.map(point => point.value);
  const latest = series.map(points => points.at(-1)?.value);
  const hazard = fields.some((key, i) => danger(key, latest[i]));
  const high = Math.max(...values);
  const low = Math.min(...values);
  const start = Date.parse(localDay()) - (days - 1) * 86400000;
  const range = (days - 1) * 86400000;
  const charts = series.map((points, i) => {
    if (!points.length) return '';
    const color = hazard ? '#e17b6d' : fields.length === 2 ? ['#81c995', '#7da7e8'][i] : '#d5a85e';
    const plot = points.map(point => {
      const x = range ? (Date.parse(point.date) - start) / range * 100 : 50;
      const y = high === low ? 15 : 26 - (point.value - low) / (high - low) * 24;
      return [x, y];
    });
    if (plot.every(([x, y]) => x === plot[0][0] && y === plot[0][1])) {
      return '<circle cx="' + plot[0][0] + '" cy="' + plot[0][1] + '" r="2" fill="' + color + '"/>';
    }
    return '<polyline fill="none" stroke="' + color + '" stroke-width="1.5" points="' +
      plot.map(point => point.join(',')).join(' ') + '"/>';
  }).join('');
  let detail = 'No measurements';
  let tone = hazard ? 'up' : '';
  if (all.length && fields.length === 2) {
    const measured = tests.filter(test => fields.some(key => test[key] != null)).length;
    detail = (low === 0 && high === 0 ? 'Clear · ' : 'Recorded in ') + count(measured, 'test');
    if (!high) tone = 'ok';
  } else if (all.length > 1) {
    const first = values[0];
    const last = latest[0];
    if (fields[0] === 'temp') {
      detail = (high - low <= 2 ? 'Stable · ' : '') + low + '–' + high;
      if (high - low <= 2) tone = 'ok';
    } else if (fields[0] === 'no3') {
      detail = (last > first ? 'Rising' : last < first ? 'Falling' : 'Steady') + ' · ' + count(all.length, 'test');
    } else {
      const delta = Number((last - first).toPrecision(6));
      detail = (delta > 0 ? '+' : '') + delta + ' across ' + count(all.length, 'test');
    }
  } else if (all.length) {
    detail = '1 test';
  }
  return '<article class="panel"><span>' + label + '</span><strong' + (hazard ? ' class="hi"' : '') + '>' +
    latest.map(value => value ?? '—').join(' · ') + '<small>' + unit +
    '</small></strong><svg viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true">' + charts +
    '</svg><em class="' + tone + '">' + detail + '</em></article>';
}

function paintWater() {
  byId('history-heading').textContent = count(tests.length, 'test') + ' in ' + count(days, 'day');
  setMarkup('water-trends', trend(['temp'], 'Temperature', '°C') + trend(['tds'], 'TDS', 'ppm') +
    trend(['no3'], 'NO3', 'mg/L') + trend(['nh3', 'no2'], 'NH3 · NO2', 'mg/L'));
  setMarkup('water-rows', tests.map(test => '<tr><td><time datetime="' + escape(test.date) + '" title="' +
    escape(test.date) + '">' + shortDate.format(new Date(test.date)) + '</time></td>' +
    metrics.map(key => '<td' + (danger(key, test[key]) ? ' class="hi"' : '') + '>' + (test[key] ?? '—') + '</td>').join('') +
    '<td class="n">' + escape(test.note || '—') + '</td><td><button class="icon-btn" aria-label="Edit test from ' +
    escape(test.date) + '" data-test-edit="' + escape(test.id) + '">✎</button></td></tr>').join(''));
}

function connection(state) {
  byId('connection').dataset.state = state;
  byId('connection-state').textContent = state;
}

function endpoint(name) {
  return tabs[name].path + (name === 'water' ? '?days=' + days : '');
}

async function jsonRequest(path, options) {
  const response = await fetch(path, {cache: 'no-store', ...options});
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result?.error || 'Aquarium is unavailable.');
    error.state = result?.state;
    throw error;
  }
  return result;
}

function finishPowerConfirmation(data) {
  if (!pendingPower?.until) return;
  const {id, device, channel, on, until} = pendingPower;
  const target = data?.devices?.find(row => row.id === device);
  const state = channel ? target?.channels?.[channel] : target?.state;
  const fresh = target && !['Stale', 'Unavailable', 'Unknown'].includes(target.state);
  if (fresh && state === (on ? 'On' : 'Off')) {
    pendingPower = null;
  } else if (Date.now() >= until) {
    failedPower = {id, message: pendingPower.confirmed ? 'Status refresh timed out' : 'State not confirmed'};
    pendingPower = null;
  }
}

const polling = createPolling({
  read(name, signal) {
    if (name === 'devices' && pendingPower?.until) {
      const remaining = Math.max(1, pendingPower.until - Date.now());
      signal = AbortSignal.any([signal, AbortSignal.timeout(Math.min(1500, remaining))]);
    }
    return jsonRequest(endpoint(name), {signal});
  },
  interval: name => name === 'devices' && pendingPower?.until
    ? Math.max(1, Math.min(1000, pendingPower.until - Date.now())) : tabs[name].interval,
  render(name, data) {
    const local = localDate();
    byId('clock').textContent = 'Now ' + timeLabel(local.getUTCHours() * 60 + local.getUTCMinutes());
    connection('Ready');
    if (name === 'today') paintToday(data);
    if (name === 'devices') {
      deviceSnapshot = data;
      finishPowerConfirmation(data);
      paintDevices();
    }
    if (name === 'feeding') {
      feeder = data;
      paintFeeds();
      if (!byId('feed-status').textContent && feeder.updated_at) status('feed', saved(null, feeder.updated_at));
    }
    if (name === 'water') {
      tests = data;
      paintWater();
    }
    if (name === 'schedules') paintSchedules(data);
  },
  fail(name, error) {
    connection('Unavailable');
    if (name === 'today') paintToday(null);
    if (name === 'schedules') paintSchedules(null);
    if (name === 'devices') {
      deviceSnapshot = null;
      finishPowerConfirmation(null);
      paintDevices();
    }
    if (name === 'feeding') {
      feeder = null;
      paintFeeds();
      status('feed', error.message, true);
    }
    if (name === 'water') status('water', error.message, true);
  },
});

function updatePollNote() {
  const details = byId('connection-details');
  const path = document.createElement('b');
  path.textContent = endpoint(tab);
  const cadence = tabs[tab].interval ? (tabs[tab].interval / 1000) + ' s' : 'once on open';
  details.replaceChildren('Polling ', path, ' · ' + cadence, document.createElement('br'), 'Paused when the tab is hidden');
}

function showTab() {
  const name = tabFor(location.hash);
  if (name !== tab) {
    tab = name;
    for (const section of portal.querySelectorAll('.tab')) section.classList.toggle('active', section.id === tab);
    for (const link of nav) {
      const selected = link.hash === '#' + tab;
      link.classList.toggle('active', selected);
      if (selected) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
    byId('title').textContent = tabs[tab].title;
    window.scrollTo({top: 0, behavior: 'instant'});
    updatePollNote();
    connection('Loading');
  }
  polling.open(tab, !document.hidden);
}

function request(method, body) {
  return {method, headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(7000)};
}

async function mutate(name, path, method, body, onSaved) {
  if (writing.has(name)) return;
  const label = name === 'feeding' ? 'feed' : 'water';
  writing.add(name);
  polling.stop();
  status(label, 'Saving…');
  byId(label + '-save').disabled = byId(label + '-delete').disabled = true;
  if (name === 'feeding') paintFeeds();
  try {
    const result = await jsonRequest(path, request(method, body));
    onSaved(result.data);
    status(label, saved(result.replicas));
  } catch (error) {
    status(label, error.message, true);
  } finally {
    writing.delete(name);
    byId(label + '-save').disabled = byId(label + '-delete').disabled = false;
    if (name === 'feeding') paintFeeds();
    if (tab === name) await polling.refresh();
  }
}

function saveFeeds(feeds, reset = false) {
  return mutate('feeding', api + '/feeder', 'PUT', {feeds}, data => {
    feeder = data;
    if (reset) editFeed(null);
  });
}

feedForm.addEventListener('submit', event => {
  event.preventDefault();
  if (!feeder || writing.has('feeding')) return;
  const {time, portions, note} = feedForm.elements;
  if (parseFeedTime(time.value) === null) return status('feed', 'Use 24-hour HH:MM.', true);
  const other = feeder.feeds.filter(feed => feed.id !== feedEdit);
  if (other.some(feed => feed.time === time.value)) return status('feed', 'Feed times must be unique.', true);
  if (other.length >= 12) return status('feed', 'Enter at most 12 feeds.', true);
  const previous = feeder.feeds.find(feed => feed.id === feedEdit);
  const feed = {...previous, time: time.value, portions: Number(portions.value), note: note.value, enabled: previous?.enabled ?? true};
  saveFeeds([...other, feed], true);
});
byId('feed-cancel').addEventListener('click', () => editFeed(null));
byId('feed-delete').addEventListener('click', () => {
  if (feeder && feedEdit && window.confirm('Delete this feed?')) saveFeeds(feeder.feeds.filter(feed => feed.id !== feedEdit), true);
});

waterForm.addEventListener('submit', event => {
  event.preventDefault();
  const fields = waterForm.elements;
  const test = {date: fields.date.value, note: fields.note.value};
  for (const key of metrics) test[key] = fields[key].value === '' ? null : fields[key].valueAsNumber;
  mutate('water', api + '/water' + (waterEdit ? '/' + waterEdit : ''), waterEdit ? 'PUT' : 'POST', test, () => editWater(null));
});
byId('water-cancel').addEventListener('click', () => editWater(null));
byId('water-delete').addEventListener('click', () => {
  if (waterEdit && window.confirm('Delete this water test?')) {
    mutate('water', api + '/water/' + waterEdit, 'DELETE', undefined, () => editWater(null));
  }
});

portal.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  const {days: range, feedEdit: feedId, testEdit: testId} = button.dataset;
  if (range && Number(range) !== days) {
    days = Number(range);
    for (const entry of portal.querySelectorAll('[data-days]')) {
      entry.classList.toggle('on', entry === button);
      entry.setAttribute('aria-pressed', String(entry === button));
    }
    updatePollNote();
    polling.refresh();
  }
  if (feedId && feeder) editFeed(feeder.feeds.find(feed => feed.id === feedId));
  if (testId && !writing.has('water')) editWater(tests.find(test => test.id === testId));
});

async function changePower(input, control) {
  input.checked = control.state === 'On';
  if (control.disabled || pendingPower) return;
  const on = control.state === 'Off';
  const body = {device: control.device, on};
  if (control.channel) body.channel = control.channel;
  const focused = document.activeElement === input;
  const pending = {id: control.id, ...body, confirmed: false};
  pendingPower = pending;
  failedPower = null;
  polling.stop();
  paintDevices();
  try {
    const result = await jsonRequest(api + '/toggle', request('POST', body));
    pending.confirmed = result.state === 'confirmed' && result.on === on;
  } catch (error) {
    // A lost response or an unknown receipt can follow an applied command.
    if (error.state && error.state !== 'unknown') {
      failedPower = {id: control.id, message: 'Not confirmed · try again'};
      pendingPower = null;
    }
  } finally {
    if (pendingPower === pending) pending.until = Date.now() + powerConfirmWindow;
    if (tab === 'devices') {
      paintDevices();
      if (focused && document.activeElement === document.body) restorePowerFocus(control.id);
      await polling.refresh();
    }
  }
}

portal.addEventListener('change', event => {
  const input = event.target;
  const {feedToggle, power} = input.dataset;
  if (feedToggle && feeder) {
    const feed = feeder.feeds.find(entry => entry.id === feedToggle);
    if (!feed) return;
    input.checked = feed.enabled;
    saveFeeds(feeder.feeds.map(entry => entry === feed ? {...entry, enabled: !entry.enabled} : entry));
  }
  if (power) {
    const control = controls.find(entry => entry.id === power);
    if (control) changePower(input, control);
  }
});

editWater(null);
paintToday(null);
paintDevices();
paintWater();
paintSchedules(null);
paintFeeds();
window.addEventListener('hashchange', showTab);
document.addEventListener('visibilitychange', showTab);
showTab();
})();
