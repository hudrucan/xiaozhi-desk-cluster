const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');let Card,timers=[];
class Element{attachShadow(){this.shadowRoot={innerHTML:'',addEventListener(){},querySelector(){return null}};}}
const ctx={window:{},HTMLElement:Element,customElements:{get:n=>n==='home-assistant'?true:Card,define:(n,c)=>{Card=c},whenDefined:()=>Promise.resolve()},Date,Map,setTimeout:f=>(timers.push(f),timers.length),clearTimeout(){}};
vm.runInNewContext(fs.readFileSync('roles/desk_homeassistant/files/desk_cluster/aquarium-card.js','utf8'),ctx);
const r=ctx.window.DeskAquarium;assert.equal(r.points({enabled:true,at:'30 22 * * *',repeat:'cron',timezone:'UTC'}),330);
const actualTimers=[['08:00','#D6E7FF',60],['09:30','#FFFFFF',100],['13:00','#96CBFF',15],['16:00','#FFFFE8',75],['19:00','#FFE3C7',70]].map(([at,color,brightness])=>({at,color,brightness,type:'color',action:'on',repeat:'daily',enabled:true}));
actualTimers.push({at:'21:00',type:'off',action:'off',repeat:'daily',enabled:true});
const at = time => new Date('2026-12-03T' + time + ':00+07:00');
const daily = (at,action) => ({at,action,repeat:'daily',enabled:true});
const devices = [
  {id:'co2_reactor',name:'CO2 reactor',state:'Off',timers:[]},
  {id:'aquarium_uv',name:'UV light',state:'Off',timers:[daily('00:00','on'),daily('06:00','off')]},
  {id:'biotope_leds',name:'Biotope LEDs',state:'On',timers:[daily('11:00','on'),daily('16:00','off')]},
  {id:'bar_light',name:'Bar light',state:'On',timers:actualTimers},
  {id:'dosing',name:'Dosing',state:'Off',timers:[
    {enabled:true,at:'30 22 * * 3',repeat:'cron',timezone:'UTC',action:'on'},
    {enabled:true,at:'30 20 * * *',repeat:'cron',timezone:'UTC',action:'on',channel:'channel_2'},
    {enabled:true,at:'0 8 * * *',repeat:'cron',timezone:'UTC',action:'on',channel:'channel_3'},
    {enabled:false,at:'30 18 * * 1',repeat:'cron',timezone:'UTC',action:'off',channel:'channel_4'},
  ]},
];
let html = r.render(devices, false, at('11:20'));
assert(!html.includes('<button'));
assert(!html.includes('Owner'));
assert(html.includes('class="aquarium dc-surface"'));
assert(html.includes('Now 11:20'));
assert.match(html, /class="now-line" style="left:47\.2222%"/);
assert.equal((html.match(/class="now-line"/g) || []).length, 1);
assert.equal((html.match(/class="lane"/g) || []).length, devices.length);
assert(html.includes('Next change · 13:00 · Bar light · 15%'));
assert(html.includes('Bar light · 100%'));
assert(html.includes('09:30 scheduled preset'));
assert(html.includes('13:00 · 15%'));
assert(html.includes('Daily · 00:00–06:00'));
assert(html.includes('Water change · Daily 03:30'));
assert(html.includes('Micros · Daily 15:00'));
assert(html.includes('Thu 05:30'));
assert(html.includes('08:00 · 60%'));
assert(html.includes('<li>21:00 · Off</li>'));
assert.match(html, /detail-color" style="background:#D6E7FF"[^>]*><\/span>08:00 · 60%/);
assert(!html.includes('30 18 * * 1'));
assert(!html.includes('30 22 * * 3'));
assert.match(html, /title="Bar light · 13:00 · 15%" style="[^"]*background:#96CBFF;height:22%/);
assert.equal((html.match(/class="band"/g) || []).length, 7);
assert.match(html, /class="band marker" title="Dosing · 05:30 · Start"/);
assert.equal((html.match(/<summary>Schedule details<\/summary>/g) || []).length, 1);
assert(!html.includes('filter:brightness'));
assert(!html.includes('Configured plan'));

html = r.render(devices, false, at('23:59'));
assert(html.includes('Bar light · Off'));
assert(html.includes('Next change · Tomorrow 00:00 · UV light · On'));
assert(html.includes('Tomorrow 08:00 · 60%'));
const cron = (at, action) => ({at, action, repeat:'cron', enabled:true});
html = r.render([{id:'aquarium_uv',name:'UV',timers:[
  cron('0 0 * * 1-5', 'on'), cron('0 6 * * 1,2,3,4,5', 'off'),
  cron('0 11 * * 1,3', 'on'), cron('0 16 * * 1,3', 'off'),
  {enabled:true,at:'private raw calendar',type:'repeat',repeat:'unsupported_calendar'},
]}], false, at('11:20'));
assert(html.includes('Weekdays · 00:00–06:00'));
assert(html.includes('Mon, Wed · 11:00–16:00'));
assert(html.includes('Calendar-based timer'));
assert(!html.includes('private raw calendar'));
const changed=[{at:'10:00',color:'#123456',brightness:23,enabled:true,action:'on'},{at:'12:00',enabled:true,action:'off'}];
html=r.render([{id:'bar_light',name:'Light',timers:changed}],true,at('11:20'),true);assert.equal((html.match(/class="band"/g)||[]).length,1);assert(html.includes('background:#123456'));assert(html.includes('height:23%'));assert(html.includes('data-theme="dark"'));assert(!html.includes('Unconfirmed'));assert(!html.includes('Aquarium ·'));
assert(!r.render([{id:'bar_light',name:'Light',timers:[]}],true).includes('class="band"'));
assert(!r.render([{id:'bar_light',name:'Light',timers:[{...changed[0],enabled:false},changed[1]]}],true).includes('class="band"'));
assert(!r.render([{id:'bar_light',name:'Light',timers:[{...changed[0],color:'red;position:fixed'},changed[1]]}],true).includes('position:fixed'));
const c=new Card();c.setConfig({});let calls=[];const hass={connection:{connected:true},states:{'switch.aquarium_uv':{state:'off',last_updated:'2026-01-01',attributes:{friendly_name:'UV'}}},callService:async(...args)=>calls.push(args)};c.hass=hass;c.toggle('switch.aquarium_uv');assert.equal(calls.length,1);assert(c.shadowRoot.innerHTML.includes('Sending'));c.toggle('switch.aquarium_uv');assert.equal(calls.length,1);timers[0]();assert(c.devices.some(d=>d.entity==='switch.aquarium_uv'&&d.state==='Unknown'));
hass.states['switch.aquarium_uv']={state:'on',last_updated:'2026-01-02',attributes:{}};c.hass=hass;assert(c.devices.some(d=>d.entity==='switch.aquarium_uv'&&d.state==='On'));
hass.connection.connected=false;c.hass=hass;c.toggle('switch.aquarium_uv');assert.equal(calls.length,1);assert(c.shadowRoot.innerHTML.includes('Stale'));console.log('Aquarium renderer/card PASS');

// HA uses the deployed light's timers, ahead of optional sensor attributes.
hass.connection.connected=true;
hass.states['light.bar_light']={state:'on',last_updated:'2026-01-01',attributes:{timers:changed}};
hass.states['sensor.bar_light_next_schedule']={state:'10:00 on',attributes:{timers:actualTimers}};
c.hass=hass;assert.equal(JSON.stringify(c.devices.find(d=>d.entity==='light.bar_light').timers),JSON.stringify(changed));
assert(!c.shadowRoot.innerHTML.includes('Unconfirmed'));assert(!c.shadowRoot.innerHTML.includes('Aquarium ·'));
assert.equal((c.shadowRoot.innerHTML.match(/class="track" data-kind="dosing"/g) || []).length, 1);
assert.equal((c.shadowRoot.innerHTML.match(/data-id="switch\.dosing_/g) || []).length, 4);
console.log('PASS: shared timeline and clock, real preset hue and brightness, UTC dosing, midnight, HA controls');

hass.states['sensor.dosing_next_schedule'] = {state:'03:30 on',attributes:{timers:devices.find(d=>d.id==='dosing').timers.filter(t=>t.channel)}};
c.hass = hass;
assert(c.shadowRoot.innerHTML.includes('Water change · Daily 03:30'));
assert.equal((c.shadowRoot.innerHTML.match(/<h3>Dosing<\/h3>/g) || []).length, 1);

async function testClusterPower() {
  const page = fs.readFileSync('roles/desk_ui/templates/aquarium.html.j2', 'utf8');
  const source = page.match(/<script>\s*([\s\S]+?)<\/script>/)[1];
  for (const section of ['today', 'devices', 'schedules']) {
    assert(page.includes('href="#' + section + '"'));
    assert(page.includes('class="page-section" id="' + section + '"'));
  }
  assert.match(page, /Lights &amp; equipment[\s\S]*Dosing pump/);
  assert(page.includes('Read only · set in vendor apps'));
  assert(page.includes('HSV · W 0'));
  assert.doesNotMatch(page, /desk-cluster"|dc-aquarium|Power controls|Turn on|Turn off/);

  const now = at('14:30');
  const snapshot = {write_enabled: true, observed_at: now.getTime() / 1000 - 2, devices: devices.map(device =>
    device.id === 'dosing' ? {...device, channels: {channel_1: 'Off', channel_2: 'On', channel_3: 'Off', channel_4: 'Off'}}
      : device)};
  const pendingFetches = [];
  let poll, change;
  const elements = new Map();
  const byId = id => {
    if (!elements.has(id)) elements.set(id, {innerHTML: '', textContent: '', dataset: {}});
    return elements.get(id);
  };
  const view = byId('view');
  view.addEventListener = (name, handle) => {
    assert.equal(name, 'change');
    change = handle;
  };
  const request = () => {
    const next = pendingFetches.shift();
    assert(next, 'Expected a request');
    return next;
  };
  const rows = () => byId('equipment-rows').innerHTML + byId('dosing-rows').innerHTML;
  const row = id => [...rows().matchAll(/<div class="toggle-row[^"]*">[\s\S]*?<\/label><\/div>/g)]
    .map(([markup]) => markup).find(markup => markup.includes('data-id="' + id + '"'));
  const toggle = id => change({target: {dataset: {id}}});
  vm.runInNewContext(source, {
    document: {getElementById: byId, querySelector: () => ({}), querySelectorAll: () => []},
    window: {addEventListener() {}},
    Date: class extends Date {
      constructor(...args) { super(...(args.length ? args : [now.getTime()])); }
    },
    DeskAquarium: r, AbortSignal,
    fetch: (url, options) => new Promise(resolve => pendingFetches.push({url, options,
      reply: (body, ok = true) => resolve({ok, json: async () => body})})),
    setTimeout: (run, delay) => { assert.equal(delay, 5000); poll = run; },
    clearTimeout: () => { poll = undefined; },
  });

  const initial = request();
  assert.equal(initial.url, '/api/cluster/aquarium');
  initial.reply(snapshot);
  await new Promise(setImmediate);
  assert.equal((rows().match(/role="switch"/g) || []).length, 8);
  assert.match(row('channel_1'), />Macros<.*>Off</);
  assert.doesNotMatch(row('channel_1'), / checked| disabled/);
  assert.match(row('channel_2'), />Water change<.*class="on">On<.*<input[^>]+ checked>/);
  assert.match(row('channel_3'), />Micros</);
  assert.match(row('channel_4'), />Fe</);
  assert.match(row('bar_light'), /class="on">On · 15%/);
  assert.equal(byId('connection-state').textContent, 'Ready');
  assert.match(byId('connection-details').textContent, /5 devices · read from cluster · updated 2 s ago/);
  assert.equal(byId('clock').textContent, 'Now 14:30');
  assert.equal(byId('bar-summary').textContent, 'Bar light · 15% · next 16:00 at 75%');
  assert.match(byId('next-change').textContent, /15:00 — Micros dose/);
  assert.match(byId('summary-details').innerHTML, /<dt>Lights<\/dt><dd>2 of 2 on/);
  const timeline = byId('timeline').innerHTML;
  assert.equal((timeline.match(/class="aq-lane"/g) || []).length, 5);
  assert.equal((timeline.match(/class="now"/g) || []).length, 5);
  assert.match(timeline, /data-device="co2_reactor"><i class="none"/);
  assert.match(timeline, /class="tick" title="Micros · 15:00 · Start"/);
  assert.match(timeline, /background:#96CBFF;height:4px/);
  assert.match(timeline, /class="aq-axis"><span>00<\/span><span>06<\/span><span>12<\/span><span>18<\/span><span>24/);
  const scheduleDetails = byId('schedule-details').innerHTML;
  assert.match(scheduleDetails, /6 presets · 08:00 → 21:00 off/);
  assert.match(scheduleDetails, /<dt>Aquarium UV<\/dt><dd>On 00:00 · off 06:00/);
  assert.match(scheduleDetails, /<dt>Macros · Fe<\/dt><dd>No enabled schedule/);
  assert.match(scheduleDetails, /Thu 05:30/);
  assert.doesNotMatch(scheduleDetails, /30 22 \* \* 3|30 18 \* \* 1/);
  assert.match(byId('preset-details').innerHTML, /background:#D6E7FF.*08:00<\/dt><dd>60%<\/dd><dd>R 214 · G 231 · B 255/);

  const polling = poll();
  const stale = request();
  const sending = toggle('channel_2');
  const post = request();
  assert.equal(post.url, '/api/cluster/aquarium/toggle');
  assert.equal(post.options.method, 'POST');
  assert.equal(post.options.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(post.options.body), {device: 'dosing', on: false, channel: 'channel_2'});
  assert.match(row('channel_2'), /toggle-row pending.*Turning off… waiting for confirmation.* checked disabled>/);
  assert.match(page, /\.pending \.toggle-track\{opacity:\.45\}/);
  assert.match(row('aquarium_uv'), /<input[^>]+ disabled>/);
  await toggle('aquarium_uv');
  assert.equal(pendingFetches.length, 0);
  post.reply({state: 'confirmed', on: false});
  await sending;
  assert.doesNotMatch(row('channel_2'), / checked| disabled| pending/);
  stale.reply(snapshot);
  await polling;
  assert.doesNotMatch(row('channel_2'), / checked/);

  const failure = toggle('aquarium_uv');
  const failedPost = request();
  assert.deepEqual(JSON.parse(failedPost.options.body), {device: 'aquarium_uv', on: true});
  assert.match(row('aquarium_uv'), /Turning on… waiting for confirmation.* disabled>/);
  assert.doesNotMatch(row('aquarium_uv'), / checked/);
  failedPost.reply({state: 'mismatch', error: 'Read-back did not match the requested switch state.'}, false);
  await failure;
  assert.match(row('aquarium_uv'), /class="err" role="alert">Not confirmed · try again<.* disabled>/);
  assert.equal(pendingFetches.length, 0);

  const readOnly = poll();
  request().reply({...snapshot, write_enabled: false, devices: snapshot.devices
    .map(device => device.id === 'co2_reactor' ? {...device, state: 'Unavailable'} : device)});
  await readOnly;
  assert.match(row('biotope_leds'), /On · Writes disabled<.* disabled>/);
  assert.match(row('co2_reactor'), /Unavailable<.* disabled>/);
  assert.equal(byId('connection-state').textContent, 'Ready');

  const unavailable = poll();
  request().reply({}, false);
  await unavailable;
  assert.equal(byId('connection').dataset.state, 'Unavailable');
  assert.match(byId('connection-details').textContent, /showing last reported schedules/);
  assert.match(row('bar_light'), /Stale · Device offline<.* disabled>/);
  assert.match(byId('schedule-details').innerHTML, /6 presets/);

  const recover = poll();
  request().reply({...snapshot, devices: snapshot.devices.map(device => device.id === 'dosing'
    ? {...device, timers: device.timers.filter(timer => timer.channel === 'channel_2')}
    : device)});
  await recover;
  assert.match(byId('schedule-details').innerHTML, /<dt>Macros · Micros · Fe<\/dt><dd>No enabled schedule<\/dd>/);
  assert.match(row('aquarium_uv'), /Not confirmed · try again/);
  assert.doesNotMatch(row('aquarium_uv'), / disabled/);
  console.log('PASS: cluster layout, schedules, switches, pending, read-back, stale GET, errors and disabled states');
}

testClusterPower().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
