#!/usr/bin/env node
'use strict';

const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '../assets/mu300');

function assert(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

class MockNode {
  constructor(tag, attributes, children) {
    this.tag = tag;
    this.attributes = attributes || {};
    this.children = [];
    this._text = '';
    this.disabled = false;
    this.listeners = {};
    this.isConnected = true;
    this.className = this.attributes.class || '';
    for (const child of children) {
      if (Array.isArray(child)) {
        this.children.push(...child);
      } else if (child != null) {
        this.children.push(child);
      }
    }
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }

  set textContent(value) {
    this._text = String(value == null ? '' : value);
    this.children = [];
  }

  get textContent() {
    return this._text;
  }

  addEventListener(type, listener) {
    (this.listeners[type] ||= []).push(listener);
  }

  walk(visitor) {
    visitor(this);
    for (const child of this.children) {
      if (child instanceof MockNode) {
        child.walk(visitor);
      }
    }
  }

  querySelector(selector) {
    if (!selector.startsWith('#')) {
      return null;
    }
    const id = selector.slice(1);
    let found = null;
    this.walk(node => {
      if (!found && node.attributes.id === id) {
        found = node;
      }
    });
    return found;
  }

  text() {
    let value = this._text || '';
    for (const child of this.children) {
      value += child instanceof MockNode ? child.text() : String(child);
    }
    return value;
  }
}

function E(tag, attributes, children) {
  if (typeof attributes === 'string') {
    children = attributes;
    attributes = {};
  }
  if (children == null) {
    children = [];
  }
  if (!Array.isArray(children)) {
    children = [children];
  }
  return new MockNode(tag, attributes, children);
}

function loadFactory(filename, responder) {
  const source = fs.readFileSync(path.join(ROOT, filename), 'utf8');
  const declarations = [];
  const view = {
    extend(definition) {
      function View() {}
      Object.assign(View.prototype, definition);
      return View;
    }
  };
  const rpc = {
    declare(definition) {
      declarations.push(definition);
      return (...args) => responder(definition, args);
    }
  };
  const factory = new Function(
    'view',
    'rpc',
    'E',
    'Promise',
    source
  );
  const View = factory(view, rpc, E, Promise);
  return { View, declarations };
}

async function checkSounds() {
  const unavailable = loadFactory('sounds.js', () => Promise.reject(new Error('object not found')));
  assert(unavailable.declarations.length === 1, 'sounds must declare one RPC');
  assert(
    unavailable.declarations[0].object === 'e5-sounds' &&
      unavailable.declarations[0].method === 'status',
    'sounds may only declare e5-sounds.status'
  );
  let instance = new unavailable.View();
  let initial = await instance.load();
  assert(initial.state === 'unavailable', 'missing sounds backend must be unavailable');
  let root = instance.render(initial);
  let banner = root.querySelector('#nx-sounds-banner');
  assert(banner.attributes['data-state'] === 'unavailable', 'sounds banner must be unavailable');
  assert(banner.text().includes('当前不可用'), 'sounds page must state unavailable');
  let buttons = [];
  root.walk(node => {
    if (node.tag === 'button') {
      buttons.push(node.text());
    }
  });
  assert(
    buttons.every(label => label === '重新检查后端'),
    'unavailable sounds page must not expose write controls'
  );

  const available = loadFactory('sounds.js', () => Promise.resolve({ ok: true }));
  instance = new available.View();
  initial = await instance.load();
  assert(initial.state === 'read-only', 'responder must remain read-only');
  root = instance.render(initial);
  banner = root.querySelector('#nx-sounds-banner');
  assert(banner.text().includes('后端已响应'), 'available backend must be read-only probe');
  assert(
    available.declarations.length === 1 &&
      available.declarations[0].method === 'status',
    'available sounds page must not declare writes'
  );
}

async function checkNv() {
  const unavailable = loadFactory('nv-readonly.js', () => Promise.reject(new Error('object not found')));
  assert(unavailable.declarations.length === 1, 'NV must declare one RPC');
  assert(
    unavailable.declarations[0].object === 'e5-nv' &&
      unavailable.declarations[0].method === 'status',
    'NV may only declare e5-nv.status'
  );
  let instance = new unavailable.View();
  let initial = await instance.load();
  assert(initial.state === 'unavailable', 'missing NV backend must be unavailable');
  let root = instance.render(initial);
  let banner = root.querySelector('#nx-nv-banner');
  assert(banner.attributes['data-state'] === 'unavailable', 'NV banner must be unavailable');
  assert(root.querySelector('#nx-nv-profile').text() === '不可用', 'NV fields must show unavailable');

  const readonly = loadFactory('nv-readonly.js', () =>
    Promise.resolve({
      ok: true,
      read_only: true,
      profile: 'nx302j',
      firmware_slot: 'b',
      initialized: true,
      original_validated: true,
      work_validated: false,
      last_sync: { direction: 'from-original', ok: true, reboot_required: false },
      job: { state: 'complete' }
    })
  );
  instance = new readonly.View();
  initial = await instance.load();
  assert(initial.state === 'available', 'read-only NV backend must be available');
  root = instance.render(initial);
  banner = root.querySelector('#nx-nv-banner');
  assert(banner.attributes['data-state'] === 'available', 'NV banner must be available');
  assert(root.querySelector('#nx-nv-profile').text() === 'nx302j', 'NV profile must render');
  assert(root.querySelector('#nx-nv-slot').text() === 'B', 'NV slot must render');
  assert(root.querySelector('#nx-nv-readonly').text() === '已启用', 'NV read-only mode must render');
  assert(readonly.declarations.length === 1, 'NV must not add write declarations');

  const notReadonly = loadFactory('nv-readonly.js', () =>
    Promise.resolve({ ok: true, read_only: false, profile: 'nx302j' })
  );
  instance = new notReadonly.View();
  initial = await instance.load();
  assert(initial.state === 'not-readonly', 'unsafe NV backend must be disabled');
  root = instance.render(initial);
  banner = root.querySelector('#nx-nv-banner');
  assert(banner.text().includes('已停用'), 'non-readonly NV backend must be disabled');
  assert(root.querySelector('#nx-nv-profile').text() === '不可用', 'disabled NV must hide data');
}

Promise.resolve()
  .then(checkSounds)
  .then(checkNv)
  .then(() => {
    console.log(JSON.stringify({
      status: 'ok',
      sounds: ['unavailable', 'read-only'],
      nv: ['unavailable', 'available', 'not-readonly']
    }));
  })
  .catch(error => {
    console.error(error.stack || String(error));
    process.exitCode = 1;
  });
