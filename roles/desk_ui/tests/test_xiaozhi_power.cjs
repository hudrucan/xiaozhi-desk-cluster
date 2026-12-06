const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const {join} = require('node:path');

const template = readFileSync(join(__dirname, '../templates/index.html.j2'), 'utf8');
const script = template.slice(template.indexOf('function installXiaozhiPower()'),
  template.indexOf('installXiaozhiPower();') + 'installXiaozhiPower();'.length);

function fixture(writeReply) {
  const elements = {};
  for (const id of ['toggle', 'status', 'dialog', 'confirmation', 'confirm', 'message', 'cancel']) {
    elements[id] = {
      listeners: {}, attributes: new Map(), value: '',
      addEventListener(event, fn) { this.listeners[event] = fn; },
      showModal() { this.open = true; },
      close() { this.open = false; this.listeners.close(); },
      setAttribute(key, value) { this.attributes.set(key, value); },
      removeAttribute(key) { this.attributes.delete(key); },
      focus() { this.focused = true; },
    };
  }
  let now = 1000;
  let desired = 'on';
  const calls = [];
  const timers = new Map();
  let timerID = 0;
  const document = {
    hidden: false,
    getElementById: id => elements[id.replace('xiaozhi-power-', '')],
    addEventListener() {},
  };
  vm.runInNewContext(script, {
    document, Date: {now: () => now},
    setTimeout: fn => { timers.set(++timerID, fn); return timerID; },
    clearTimeout: id => timers.delete(id),
    async nodeAction(path, body) {
      calls.push([path, body === undefined ? undefined : JSON.parse(JSON.stringify(body))]);
      if (path.endsWith('/prepare')) return {token: 'fixture', expires: now / 1000 + 60};
      if (body) desired = body.xiaozhi_power;
      if (body && writeReply) return writeReply(body);
      return {xiaozhi_power: desired, result: 'done'};
    },
  });
  return { ...elements, calls, timers, advance: ms => { now += ms; } };
}

const flush = () => new Promise(resolve => setImmediate(resolve));
async function prepareOff(ui) {
  await ui.toggle.listeners.click();
  ui.confirmation.value = 'OFF';
  ui.confirmation.listeners.input();
}

test('only the Xiaozhi power write gets the longer actual fetch timeout', async () => {
  const source = template.match(/^async function nodeAction\(.*\n/m)[0];
  const delays = [];
  const request = vm.runInNewContext(source + '\nnodeAction', {
    AbortController,
    setTimeout: (_fn, delay) => delays.push(delay),
    clearTimeout() {},
    fetch: async () => ({ok: true, json: async () => ({})}),
  });
  await request('/xiaozhi-power', {xiaozhi_power: 'on'});
  await request('/xiaozhi-power');
  await request('/xiaozhi-power/prepare', {});
  await request('/reboot', {token: 'fixture'});
  assert.deepEqual(delays, [58000, 23000, 23000, 23000]);
});

test('root Xiaozhi card requires a fresh typed OFF and sends only one write', async () => {
  assert.match(template, /id="xiaozhi-power-dialog"/);
  assert.match(template, /580 MB/);
  assert.match(template, /class="sw"[^>]+role="switch"/);
  const {toggle, status, dialog, confirmation, confirm, cancel, calls, timers, advance} = fixture();
  await flush();
  assert.equal(status.textContent, 'On');
  assert.equal(toggle.attributes.get('aria-checked'), 'true');
  await toggle.listeners.click();
  assert.equal(dialog.open, true);
  assert.equal(confirm.disabled, true);
  confirmation.value = 'off';
  confirmation.listeners.input();
  assert.equal(confirm.disabled, true);
  confirmation.value = 'OFF';
  confirmation.listeners.input();
  assert.equal(confirm.disabled, false);
  advance(61000);
  confirm.listeners.click();
  assert.equal(confirm.disabled, true);
  assert.equal(calls.length, 2);
  cancel.listeners.click();
  await toggle.listeners.click();
  confirmation.value = 'OFF';
  confirmation.listeners.input();
  confirm.listeners.click();
  confirm.listeners.click();
  await flush();
  assert.equal(dialog.open, false);
  assert.equal(status.textContent, 'Off');
  assert.equal(toggle.attributes.get('aria-checked'), 'false');
  assert.deepEqual(calls.filter(([path, body]) => path === '/xiaozhi-power' && body), [
    ['/xiaozhi-power', {xiaozhi_power: 'off', token: 'fixture', confirm: 'OFF'}],
  ]);
  await [...timers.values()].at(-1)();
  await toggle.listeners.click();
  assert.deepEqual(calls.at(-1), ['/xiaozhi-power', {xiaozhi_power: 'on'}]);
  assert.equal(status.textContent, 'On');
  assert.equal(toggle.attributes.get('aria-checked'), 'true');
});

test('pending Off keeps the modal open and pending On stays on the card', async () => {
  let resolve;
  const ui = fixture(() => new Promise(done => { resolve = done; }));
  await flush();
  await prepareOff(ui);
  ui.confirm.listeners.click();
  assert.equal(ui.status.textContent, 'Stopping…');
  assert.equal(ui.confirm.textContent, 'Turning off…');
  assert.equal(ui.confirm.attributes.get('aria-busy'), 'true');
  assert.ok(ui.toggle.disabled && ui.confirm.disabled && ui.dialog.open);
  ui.cancel.listeners.click();
  let prevented = false;
  ui.dialog.listeners.cancel({preventDefault() { prevented = true; }});
  assert.ok(prevented && ui.dialog.open);
  ui.advance(24000);
  await flush();
  assert.equal(ui.status.textContent, 'Stopping…');
  assert.equal(ui.calls.length, 3);
  resolve({xiaozhi_power: 'off', result: 'done'});
  await flush();
  assert.equal(ui.dialog.open, false);
  assert.equal(ui.status.textContent, 'Off');
  const on = ui.toggle.listeners.click();
  assert.equal(ui.status.textContent, 'Starting…');
  assert.equal(ui.toggle.attributes.get('aria-checked'), 'false');
  assert.equal(ui.toggle.attributes.get('aria-busy'), 'true');
  assert.equal(ui.toggle.disabled, true);
  resolve({xiaozhi_power: 'on', result: 'done'});
  await on;
  assert.equal(ui.status.textContent, 'On');
  assert.equal(ui.toggle.disabled, false);
  assert.equal(ui.toggle.attributes.has('aria-busy'), false);
});

test('partial and failed Off remain visible without leaving the old confirmation usable', async () => {
  for (const result of ['partial', 'failed']) {
    const ui = fixture(() => ({xiaozhi_power: 'off', result}));
    await flush();
    await prepareOff(ui);
    ui.confirm.listeners.click();
    await flush();
    assert.equal(ui.dialog.open, true);
    assert.equal(ui.status.textContent.toLowerCase(), result);
    assert.ok(ui.message.textContent.toLowerCase().startsWith(result));
    assert.ok(ui.confirm.disabled && ui.cancel.focused);
    const count = ui.calls.length;
    ui.confirm.listeners.click();
    assert.equal(ui.calls.length, count);
    ui.cancel.listeners.click();
    assert.equal(ui.dialog.open, false);
  }
});

test('lost reply is confirmed by GET without repeating the write', async () => {
  const ui = fixture(() => { throw Error('Connection lost'); });
  await flush();
  await prepareOff(ui);
  ui.confirm.listeners.click();
  await flush();
  assert.equal(ui.status.textContent, 'Off');
  assert.equal(ui.dialog.open, false);
  assert.deepEqual(ui.calls.slice(-2).map(([path, body]) => [path, !!body]), [
    ['/xiaozhi-power', true], ['/xiaozhi-power', false],
  ]);
});
