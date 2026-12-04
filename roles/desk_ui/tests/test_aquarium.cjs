const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');let timers=[];
class Element{attachShadow(){this.shadowRoot={innerHTML:'',addEventListener(){},querySelector(){return null}};}}
const ctx={window:{},HTMLElement:Element,Date,Map,AbortController,setTimeout:f=>(timers.push(f),timers.length),clearTimeout(){}};
vm.runInNewContext(fs.readFileSync('roles/desk_ui/files/aquarium-view.js','utf8'),ctx);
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
console.log('Aquarium renderer PASS');

const {createPolling, parseFeedTime, tabFor} = ctx.window.DeskAquariumPage;

async function testPolling() {
  const requests = [];
  const rendered = [];
  const failures = [];
  let pending;
  const polling = createPolling({
    read: (tab, signal) => new Promise((resolve, reject) => requests.push({tab, signal, resolve, reject})),
    render: (tab, data) => rendered.push([tab, data]),
    fail: (tab, error) => failures.push([tab, error.message]),
    setTimer: (run, delay) => (pending = {run, delay}),
    clearTimer: () => { pending = undefined; },
  });

  for (const name of ['today', 'devices', 'feeding', 'water', 'schedules']) {
    assert.equal(tabFor('#' + name), name);
  }
  for (const hash of ['', '#nothing', '#constructor', '#__proto__']) assert.equal(tabFor(hash), 'today');
  for (const [input, expected] of [['00:00', 0], ['12:01', 721], ['23:59', 1439]]) {
    assert.equal(parseFeedTime(input), expected);
  }
  for (const input of ['24:00', '09:60', '9:00', '09:00 AM', '09:00\n', ' 09:00', '０９:００', null]) {
    assert.equal(parseFeedTime(input), null);
  }

  const initial = polling.open('today', true);
  const deviceLoad = polling.open('devices', true);
  assert.equal(requests[0].signal.aborted, true);
  assert.equal(requests[1].tab, 'devices');
  requests[0].resolve('discard');
  await initial;
  assert.deepEqual(rendered, []);
  requests[1].resolve('devices');
  await deviceLoad;
  assert.deepEqual(rendered, [['devices', 'devices']]);
  assert.equal(pending.delay, 15000);
  const waiting = pending.run();
  await polling.open('devices', false);
  assert.equal(requests[2].signal.aborted, true);
  assert.equal(pending, undefined);
  requests[2].reject(new Error('abort'));
  await waiting;
  assert.deepEqual(failures, []);
  await polling.refresh();
  assert.equal(requests.length, 3);

  const reopened = polling.open('devices', true);
  requests.at(-1).resolve('resumed');
  await reopened;
  assert.equal(pending.delay, 15000);
  for (const [tab, interval] of [['schedules', 60000], ['feeding', 0], ['water', 0], ['today', 15000]]) {
    const loading = polling.open(tab, true);
    assert.equal(pending, undefined);
    assert.equal(requests.at(-1).tab, tab);
    requests.at(-1).resolve(tab);
    await loading;
    assert.equal(pending?.delay ?? 0, interval);
  }
  polling.stop();
  assert.equal(pending, undefined);
}

async function testClusterPower() {
  const page = fs.readFileSync('roles/desk_ui/templates/aquarium.html.j2', 'utf8');
  for (const name of ['today', 'devices', 'feeding', 'water', 'schedules']) {
    assert(page.includes('href="#' + name + '"'));
    assert.match(page, new RegExp('id="' + name + '"'));
  }
  assert.match(page, /Lights &amp; equipment[\s\S]*Dosing pump/);
  assert.match(page, /Lights &amp; UV<\/span>/);
  assert.doesNotMatch(page, /type="time"/);

  const handlers = new Map();
  const formFields = ['date', 'temp', 'ph', 'tds', 'gh', 'kh', 'nh3', 'no2', 'no3', 'po4', 'time', 'portions', 'note'];
  const elements = new Map();
  const byId = id => {
    if (!elements.has(id)) elements.set(id, {
      innerHTML: '', textContent: '', dataset: {}, classList: {toggle() {}},
      elements: Object.fromEntries(formFields.map(field => [field, {value: '', focus() {}}])),
      addEventListener: (event, fn) => handlers.set(id + ':' + event, fn),
      querySelectorAll: () => [], querySelector: () => null, replaceChildren() {},
    });
    return elements.get(id);
  };
  const now = at('14:30');
  let elapsed = 0;
  const snapshot = {write_enabled: true, devices: devices.map(device => device.id === 'dosing'
    ? {...device, channels: {channel_1: 'Off', channel_2: 'On', channel_3: 'Off', channel_4: 'Off'}} : device)};
  const requests = [];
  let pending;
  const location = {hash: '#today'};
  const document = {getElementById: byId, querySelectorAll: () => [], createElement: () => ({}), hidden: false,
    addEventListener: (event, fn) => handlers.set(event, fn)};
  const window = {scrollTo() {}, addEventListener: (event, fn) => handlers.set(event, fn)};
  vm.runInNewContext(fs.readFileSync('roles/desk_ui/files/aquarium-view.js', 'utf8'), {
    document, window, location, HTMLElement: Element, AbortController, AbortSignal,
    Date: class extends Date { static now() { return now.getTime() + elapsed; } },
    fetch: (url, options) => new Promise(resolve => requests.push({url, options,
      reply: (body, ok = true) => resolve({ok, json: async () => body})})),
    setTimeout: (run, delay) => (pending = {run, delay}),
    clearTimeout: () => { pending = undefined; },
  });

  const settle = () => new Promise(setImmediate);
  const deviceRows = () => byId('equipment-rows').innerHTML + byId('dosing-rows').innerHTML;
  const row = id => deviceRows().split('<div class="dev">').find(markup => markup.includes('data-power="' + id + '"'));
  const toggle = id => {
    const input = {dataset: {power: id}, checked: false};
    handlers.get('view:change')({target: input});
    return input;
  };
  const withChannel = state => ({...snapshot, devices: snapshot.devices.map(device =>
    device.id === 'dosing' ? {...device, channels: {...device.channels, channel_2: state}} : device)});

  assert.equal(requests.at(-1).url, '/api/cluster/aquarium?view=today');
  requests.at(-1).reply({...snapshot, devices: snapshot.devices.map(device =>
    device.id === 'aquarium_uv' ? {...device, state: 'On'} : device),
    feeder: {feeds: [{time: '15:00', portions: 2, enabled: true}]}});
  await settle();
  assert.equal((byId('timeline').innerHTML.match(/class="lane"/g) || []).length, 5);
  assert.equal((byId('timeline').innerHTML.match(/class="now"/g) || []).length, 5);
  assert.match(byId('timeline').innerHTML, /15:00 · 2 portions/);
  assert.equal(byId('feeder-summary').textContent, 'Next 15:00');
  assert.equal(byId('lights-summary').textContent, '3 of 3 on');
  assert.match(byId('lights-detail').textContent, /Bar light 15%.*Biotope LEDs.*Aquarium UV/);
  pending.run();
  requests.at(-1).reply({...snapshot, devices: snapshot.devices.map(device =>
    device.id === 'biotope_leds' ? {...device, state: 'Off'} : device)});
  await settle();
  assert.equal(byId('lights-summary').textContent, '1 of 3 on');
  assert.doesNotMatch(byId('lights-detail').textContent, /Biotope LEDs|Aquarium UV/);

  location.hash = '#water';
  handlers.get('hashchange')();
  assert.match(requests.at(-1).url, /view=water|water\?days=90/);
  requests.at(-1).reply([{id:'one', date:'2026-12-03', nh3:0, no2:0}]);
  await settle();
  assert.match(byId('water-trends').innerHTML, /NH3 · NO2.*Clear · 1 test/);
  assert.doesNotMatch(byId('water-trends').innerHTML, /Clear for/);

  location.hash = '#schedules';
  handlers.get('hashchange')();
  requests.at(-1).reply({...snapshot, devices: snapshot.devices.map(device =>
    ['aquarium_uv', 'dosing'].includes(device.id)
      ? {...device, schedule_status:'cloud_stale', schedule_state:'Schedule stale'} : device)});
  await settle();
  assert.match(byId('schedule-rows').innerHTML, /Aquarium UV.*Schedule stale.*06:00/);
  assert.match(byId('schedule-rows').innerHTML, /Water change.*Schedule stale.*03:30/);
  location.hash = '#devices';
  handlers.get('hashchange')();
  assert.equal(requests.at(-1).url, '/api/cluster/aquarium?view=devices');
  requests.at(-1).reply(snapshot);
  await settle();
  assert.equal((deviceRows().match(/role="switch"/g) || []).length, 7);
  assert.match(row('channel_1'), /Macros.*Off/);
  assert.match(row('channel_2'), /Water change.*On.*checked/);

  pending.run();
  const stale = requests.at(-1);
  assert.equal(toggle('channel_2').checked, true);
  const post = requests.at(-1);
  assert.equal(stale.options.signal.aborted, true);
  assert.equal(post.url, '/api/cluster/aquarium/toggle');
  assert.equal(post.options.method, 'POST');
  assert.deepEqual(JSON.parse(post.options.body), {device: 'dosing', on: false, channel: 'channel_2'});
  assert.match(row('channel_2'), /Waiting for confirmation.*checked disabled/);
  assert.match(row('aquarium_uv'), /disabled/);
  post.reply({state: 'confirmed', on: false});
  await settle();
  assert.doesNotMatch(row('channel_2'), /checked/);
  assert.match(row('channel_2'), /Waiting for confirmation.*disabled/);
  stale.reply(snapshot);
  await settle();
  assert.doesNotMatch(row('channel_2'), /checked/);
  requests.at(-1).reply(withChannel('Unknown'));
  await settle();
  assert.doesNotMatch(row('channel_2'), /checked|Not confirmed/);
  assert.equal(pending.delay, 1000);
  pending.run();
  const off = withChannel('Off');
  requests.at(-1).reply(off);
  await settle();
  assert.doesNotMatch(row('channel_2'), /checked|disabled|Waiting for confirmation/);
  assert.equal(pending.delay, 15000);

  toggle('channel_2');
  const uncertain = requests.at(-1);
  assert.deepEqual(JSON.parse(uncertain.options.body), {device: 'dosing', on: true, channel: 'channel_2'});
  uncertain.reply({state: 'unknown', error: 'Aquarium did not confirm the switch state.'}, false);
  await settle();
  assert.match(row('channel_2'), /Waiting for confirmation/);
  assert.doesNotMatch(row('channel_2'), /checked|Not confirmed/);
  requests.at(-1).reply(off);
  await settle();
  assert.equal(pending.delay, 1000);
  pending.run();
  requests.at(-1).reply(snapshot);
  await settle();
  assert.match(row('channel_2'), /On.*checked/);
  assert.doesNotMatch(row('channel_2'), /disabled|Waiting for confirmation/);
  assert.equal(requests.filter(r => r.options.method === 'POST').length, 2);

  toggle('channel_2');
  requests.at(-1).reply({state: 'unknown'}, false);
  await settle();
  elapsed += 8000;
  requests.at(-1).reply(snapshot);
  await settle();
  assert.match(row('channel_2'), /State not confirmed.*checked/);
  assert.equal(pending.delay, 15000);

  toggle('aquarium_uv');
  requests.at(-1).reply({state: 'mismatch', error: 'Read-back did not match.'}, false);
  await settle();
  assert.match(row('aquarium_uv'), /role="alert">Not confirmed · try again/);
  assert.doesNotMatch(row('aquarium_uv'), /checked/);
  requests.at(-1).reply({...snapshot, write_enabled: false});
  await settle();
  assert.match(row('biotope_leds'), /disabled/);

  document.hidden = true;
  handlers.get('visibilitychange')();
  assert.equal(pending, undefined);
  console.log('PASS: cluster layout, hashes, polling, and device read-back');
}

Promise.all([testPolling(), testClusterPower()]).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
