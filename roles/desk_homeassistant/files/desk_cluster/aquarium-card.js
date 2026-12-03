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
const dosingEntities = ['dosing_macros', 'dosing_water_change', 'dosing_micros', 'dosing_fe'];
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
  lightPreset, timerFallback, dosingNames, dosingLabel,
};
const ids=['switch.aquarium_uv','switch.biotope_leds','switch.co2_reactor','light.bar_light','switch.dosing_macros','switch.dosing_water_change','switch.dosing_micros','switch.dosing_fe'];
class AquariumCard extends HTMLElement{
 constructor(){super();this.attachShadow({mode:'open'});this.pending=new Map();this.uncertain=new Map();this.shadowRoot.addEventListener('click',e=>{const id=e.target.dataset.id;if(id)this.toggle(id);});}
 setConfig(config){this.config=config;}
 set hass(hass){this._hass=hass;this.paint();}
 getCardSize(){return 12;}
 connectedCallback(){this.clock=setInterval(()=>this.paint(),15000);}
 disconnectedCallback(){clearInterval(this.clock);for(const p of this.pending.values())clearTimeout(p.timer);this.pending.clear();}
 paint(){if(!this._hass)return;const states=this._hass.states;const devices=ids.map(id=>{const e=states[id];const device=id.split('.')[1];const schedule=states['sensor.'+(device.startsWith('dosing_')?'dosing':device)+'_next_schedule'];let state=!e||e.state==='unavailable'?'Unavailable':e.state==='unknown'?'Unknown':['on','off'].includes(e.state)?(e.state==='on'?'On':'Off'):'Unknown';const metadata=schedule?.attributes||{};const status=metadata.schedule_status;if(status==='cloud_auth_expired')state='Cloud auth expired';if(status==='cloud_stale')state='Stale';if(this._hass.connection?.connected===false)state='Stale';if(this.uncertain.has(id)){if(e?.last_updated!==this.uncertain.get(id))this.uncertain.delete(id);else state='Unknown';}if(e?.attributes?.owner_conflict===true)state='Owner conflict';const pending=this.pending.get(id);if(pending){if(e?.state!==pending.before&&['on','off'].includes(e?.state)){clearTimeout(pending.timer);this.pending.delete(id);}else state='Sending';}const color=states['sensor.bar_light_color']?.state;return {color:device==='bar_light'&&/^#[0-9a-f]{6}$/i.test(color)?color:null,id:device.startsWith('dosing_')?'dosing':device,entity:id,name:e?.attributes?.friendly_name||device.replaceAll('_',' '),state,timers:(Array.isArray(e?.attributes?.timers)?e.attributes.timers:Array.isArray(metadata.timers)?metadata.timers:[]).filter(t=>!device.startsWith('dosing_')||!t.channel||t.channel==='channel_'+(dosingEntities.indexOf(device)+1)).map(t=>device.startsWith('dosing_')&&!t.channel?{...t,channel:'channel_'+(dosingEntities.indexOf(device)+1)}:t),next:schedule?.state==='unknown'?null:schedule?.state,schedule_state:status==='cloud_auth_expired'?'Cloud auth expired':device.startsWith('dosing_')&&Number.isFinite(Number(states['sensor.dosing_pulse']?.state))?'Pulse · '+states['sensor.dosing_pulse'].state+' s':''};});this.devices=devices;mount(this.shadowRoot,devices,true,new Date(),this._hass.themes?.darkMode);}
 async toggle(id){const d=this.devices?.find(d=>d.entity===id);if(!d||!['On','Off'].includes(d.state)||this.pending.has(id))return;const before=this._hass.states[id].state;const timer=setTimeout(()=>{this.pending.delete(id);this.uncertain.set(id,this._hass.states[id]?.last_updated);this.paint();},3000);this.pending.set(id,{before,timer});this.paint();try{await this._hass.callService(id.split('.')[0],before==='on'?'turn_off':'turn_on',{entity_id:id});}catch{clearTimeout(timer);this.pending.delete(id);this.uncertain.set(id,this._hass.states[id]?.last_updated);this.paint();}}
}
function register(){if(!customElements.get('desk-aquarium-card'))customElements.define('desk-aquarium-card',AquariumCard);}
if(customElements.get('home-assistant'))register();else customElements.whenDefined('home-assistant').then(register);
})();
