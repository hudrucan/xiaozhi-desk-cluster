/* Aquarium UI: HA entities only for commands; cluster page is read-only. */
(() => {
'use strict';

const escape = value => String(value ?? '').replace(/[&<>"']/g, c => (
  {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]
));
const style = `
.aquarium-page{background:var(--dc-bg,light-dark(#f9f6ef,#100d08))}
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
.aquarium .detail-color{width:14px;height:14px;margin-right:5px}
.aquarium .timeline-heading{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.aquarium .clock,.aquarium .axis,.aquarium .hero{font-variant-numeric:tabular-nums}
.aquarium .clock{color:var(--aq-now);font-size:12px;font-weight:600;white-space:nowrap}
.aquarium .next-change{margin:2px 0 10px}
.aquarium .timeline{--label-width:clamp(92px,25%,148px);--lane-gap:8px}
.aquarium .lanes{position:relative;display:grid;gap:5px}
.aquarium .lane,.aquarium .axis-row{display:grid;grid-template-columns:var(--label-width) minmax(0,1fr);gap:var(--lane-gap)}
.aquarium .lane{align-items:center;min-height:26px}
.aquarium .lane-label{font-size:12px;line-height:1.2;overflow-wrap:anywhere}
.aquarium .lane-label small{display:block;font-size:11px}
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
.aquarium .schedule-details ul{margin:3px 0 0;padding-left:17px}
.aquarium .schedule-details li{margin:3px 0}
@container (max-width:300px){
  .aquarium .hero{grid-template-columns:auto minmax(0,1fr)}
  .aquarium .hero-next{grid-column:2;text-align:left}
}
`;

const dayMinutes = 1440;
const vietnamOffset = 7 * 60;
const weekdays = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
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

function runsOn(timer, weekday) {
  switch (timer.repeat) {
    case undefined:
    case 'daily': return true;
    case 'weekdays': return weekday >= 1 && weekday <= 5;
    case 'weekend': return weekday === 0 || weekday === 6;
    case 'cron': {
      // A 24-hour view can show fixed times, optionally restricted to weekdays.
      const [, , day, month, days] = timer.at.trim().split(/\s+/);
      return day === '*' && month === '*' &&
        (days === '*' || /^[0-6](,[0-6])*$/.test(days) && days.split(',').includes(String(weekday)));
    }
    default: return typeof timer.repeat === 'string' && timer.repeat.split(',').includes(weekdays[weekday]);
  }
}

function timerList(device) {
  return Array.isArray(device.timers) ? device.timers.filter(t => t && typeof t === 'object') : [];
}

function schedule(device, weekday) {
  const events = [];
  for (const timer of timerList(device)) {
    const at = points(timer);
    const action = timer.action || ({on_default: 'on', on: 'on', off: 'off'})[timer.type];
    if (at === null || !['on', 'off'].includes(action)) continue;
    // A UTC timer before 07:00 in Vietnam came from the previous UTC date.
    const utcDayShift = timer.timezone === 'UTC' && at < vietnamOffset ? 1 : 0;
    for (let offset = -7; offset <= 7; offset++) {
      if (runsOn(timer, (weekday + offset - utcDayShift + 14) % 7)) {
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
  const name = event.timer.channel ? event.device.name + ' · ' + event.timer.channel : event.device.name;
  const title = `${name} · ${timeLabel(event.at)} · ${changeLabel(event)}`;
  return `<span class="band${end === null ? ' marker' : ''}" title="${escape(title)}" style="left:${percent(start)};${position}${fill}"></span>`;
}

function timeline(device, events) {
  const today = events.filter(event => event.at >= 0 && event.at < dayMinutes);
  if (device.id === 'dosing') {
    return today.filter(event => event.action === 'on').map(event => band(event.at, null, event)).join('');
  }
  const previous = events.findLast(event => event.at < 0);
  const visible = previous ? [previous, ...today] : today;
  const following = events.find(event => event.at >= dayMinutes);
  const hasOff = events.some(event => event.action === 'off');
  return visible.map((event, index) => {
    if (event.action !== 'on') return '';
    const end = visible[index + 1]?.at ?? following?.at;
    const preset = device.id === 'bar_light' && lightPreset(event.timer);
    if (device.id === 'bar_light' && !preset) return '';
    if (end === undefined || (!preset && !hasOff)) {
      return event.at >= 0 ? band(event.at, null, event, preset) : '';
    }
    const start = Math.max(0, event.at);
    const stop = Math.min(dayMinutes, end);
    return stop > start ? band(start, stop, event, preset) : '';
  }).join('');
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

function details(device) {
  const timers = timerList(device).map(timer => {
    const preset = device.id === 'bar_light' && lightPreset(timer);
    const fields = [timer.at, timer.action || 'Unknown action', preset ? timer.brightness + '%' : '',
      timer.repeat, timer.channel, timer.enabled ? 'Enabled' : 'Disabled'];
    return `<li>${preset ? `<span class="swatch detail-color" style="background:${timer.color}"></span>` : ''}${fields.filter(Boolean).map(escape).join(' · ')}</li>`;
  });
  return `<section><h3>${escape(device.name)}</h3>
    ${validColor(device.color) ? `<span class="swatch detail-color" style="background:${device.color}"></span><small>Observed color</small>` : ''}
    ${device.schedule_state ? `<div class="muted">${escape(device.schedule_state)}</div>` : ''}
    ${device.next ? `<div class="muted">Reported next · ${escape(device.next)}</div>` : ''}
    ${timers.length ? '<ul>' + timers.join('') + '</ul>' : '<small>No schedule reported</small>'}
  </section>`;
}

function render(devices, owner, controls = false, now = new Date(), darkMode) {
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
    } else {
      lanes.set(device.id, {device, events: events.slice()});
    }
  }
  const theme = typeof darkMode === 'boolean' ? ` data-theme="${darkMode ? 'dark' : 'light'}"` : '';
  const ownerLine = owner === 'Loading' || owner === 'Unavailable'
    ? owner : 'Owner ' + escape(owner || 'Unconfirmed');
  return `<style>${style}</style><section class="aquarium"${theme}>
    <h1>Aquarium</h1>
    ${controls ? '' : `<p class="muted">${ownerLine} · Read only</p>`}
    ${hero(light?.events ?? [], minute, weekday)}
    <div class="timeline-heading">
      <h2>Today <small>· Vietnam time</small></h2>
      <span class="clock">Now ${timeLabel(minute)}</span>
    </div>
    <p class="muted next-change">Next change · ${next
      ? timeLabel(next.at, weekday) + ' · ' + escape(next.device.name) + ' · ' + changeLabel(next)
      : 'Unavailable'}</p>
    ${lanes.size ? `<div class="timeline">
      <div class="lanes">${[...lanes.values()].map(({device, events}) => `<div class="lane">
        <div class="lane-label">${escape(device.name)}${device.state ? `<small data-state="${escape(device.state)}">${escape(device.state)}</small>` : ''}</div>
        <div class="track" data-kind="${escape(device.id)}">${events.length ? timeline(device, events) :
          `<span class="empty">${timerList(device).length ? 'No recurring schedule' : 'No schedule reported'}</span>`}</div>
      </div>`).join('')}
        <div class="now-overlay" aria-hidden="true"><span class="now-line" style="left:${percent(minute)}"></span></div>
      </div>
      <div class="axis-row"><div></div><div class="axis"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div></div>
    </div>` : ''}
    ${controls ? `<div class="controls">${rows.map(({device}) => `<div class="control">
      <div><strong>${escape(device.name)}</strong><small data-state="${escape(device.state)}">${escape(device.state)}</small></div>
      <button data-id="${escape(device.entity)}" ${!['On', 'Off'].includes(device.state) ? 'disabled' : ''} aria-label="Toggle ${escape(device.name)}">${device.state === 'On' ? 'Turn off' : 'Turn on'}</button>
    </div>`).join('')}</div>` : ''}
    ${rows.length ? `<details><summary>Schedule details</summary><div class="schedule-details">${rows.map(({device}) => details(device)).join('')}</div></details>` : ''}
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

window.DeskAquarium = {render, mount, points};
const ids=['switch.aquarium_uv','switch.biotope_leds','switch.co2_reactor','light.bar_light','switch.dosing_macros','switch.dosing_water_change','switch.dosing_micros','switch.dosing_fe'];
class AquariumCard extends HTMLElement{
 constructor(){super();this.attachShadow({mode:'open'});this.pending=new Map();this.uncertain=new Map();this.shadowRoot.addEventListener('click',e=>{const id=e.target.dataset.id;if(id)this.toggle(id);});}
 setConfig(config){this.config=config;}
 set hass(hass){this._hass=hass;this.paint();}
 getCardSize(){return 12;}
 connectedCallback(){this.clock=setInterval(()=>this.paint(),15000);}
 disconnectedCallback(){clearInterval(this.clock);for(const p of this.pending.values())clearTimeout(p.timer);this.pending.clear();}
 paint(){if(!this._hass)return;const states=this._hass.states;const devices=ids.map(id=>{const e=states[id];const device=id.split('.')[1];const schedule=states['sensor.'+(device.startsWith('dosing_')?'dosing':device)+'_next_schedule'];let state=!e||e.state==='unavailable'?'Unavailable':e.state==='unknown'?'Unknown':['on','off'].includes(e.state)?(e.state==='on'?'On':'Off'):'Unknown';const metadata=schedule?.attributes||{};const status=metadata.schedule_status;if(status==='cloud_auth_expired')state='Cloud auth expired';if(status==='cloud_stale')state='Stale';if(this._hass.connection?.connected===false)state='Stale';if(this.uncertain.has(id)){if(e?.last_updated!==this.uncertain.get(id))this.uncertain.delete(id);else state='Unknown';}if(e?.attributes?.owner_conflict===true)state='Owner conflict';const pending=this.pending.get(id);if(pending){if(e?.state!==pending.before&&['on','off'].includes(e?.state)){clearTimeout(pending.timer);this.pending.delete(id);}else state='Sending';}const color=states['sensor.bar_light_color']?.state;return {color:device==='bar_light'&&/^#[0-9a-f]{6}$/i.test(color)?color:null,id:device.startsWith('dosing_')?'dosing':device,entity:id,name:e?.attributes?.friendly_name||device.replaceAll('_',' '),state,timers:(Array.isArray(e?.attributes?.timers)?e.attributes.timers:Array.isArray(metadata.timers)?metadata.timers:[]).filter(t=>!device.startsWith('dosing_')||!t.channel||t.channel==='channel_'+(['dosing_macros','dosing_water_change','dosing_micros','dosing_fe'].indexOf(device)+1)),next:schedule?.state==='unknown'?null:schedule?.state,schedule_state:status==='cloud_auth_expired'?'Cloud auth expired':device.startsWith('dosing_')&&Number.isFinite(Number(states['sensor.dosing_pulse']?.state))?'Pulse · '+states['sensor.dosing_pulse'].state+' s':''};});this.devices=devices;mount(this.shadowRoot,devices,null,true,new Date(),this._hass.themes?.darkMode);}
 async toggle(id){const d=this.devices?.find(d=>d.entity===id);if(!d||!['On','Off'].includes(d.state)||this.pending.has(id))return;const before=this._hass.states[id].state;const timer=setTimeout(()=>{this.pending.delete(id);this.uncertain.set(id,this._hass.states[id]?.last_updated);this.paint();},3000);this.pending.set(id,{before,timer});this.paint();try{await this._hass.callService(id.split('.')[0],before==='on'?'turn_off':'turn_on',{entity_id:id});}catch{clearTimeout(timer);this.pending.delete(id);this.uncertain.set(id,this._hass.states[id]?.last_updated);this.paint();}}
}
function register(){if(!customElements.get('desk-aquarium-card'))customElements.define('desk-aquarium-card',AquariumCard);}
if(customElements.get('home-assistant'))register();else customElements.whenDefined('home-assistant').then(register);
})();
