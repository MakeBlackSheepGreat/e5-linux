#!/usr/bin/env node
'use strict';

const fs = require('node:fs');
const path = require('node:path');

const MENU_SOURCE = path.resolve(
  __dirname,
  '../root/www/luci-static/resources/menu-aurora.js'
);

function assert(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

class MockClassList {
  constructor() {
    this.values = new Set();
  }

  add(...names) {
    for (const name of names) {
      this.values.add(name);
    }
  }

  remove(...names) {
    for (const name of names) {
      this.values.delete(name);
    }
  }

  contains(name) {
    return this.values.has(name);
  }

  toggle(name, force) {
    const enabled = force === undefined ? !this.values.has(name) : Boolean(force);
    if (enabled) {
      this.values.add(name);
    } else {
      this.values.delete(name);
    }
    return enabled;
  }
}

class MockElement {
  constructor(name) {
    this.name = name;
    this.attributes = new Map();
    this.classList = new MockClassList();
    this.listeners = new Map();
    this.listenerRecords = [];
    this.style = {};
  }

  addEventListener(type, listener, options) {
    if (!this.listeners.has(type)) {
      this.listeners.set(type, []);
    }
    this.listeners.get(type).push(listener);
    this.listenerRecords.push({ type, listener, options });
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }

  querySelector(selector) {
    if (this.name === 'mobile-menu-overlay' && selector === '#mobile-nav-list') {
      return new MockElement('mobile-nav-list');
    }
    return null;
  }

  querySelectorAll() {
    return [];
  }

  contains(node) {
    return node === this;
  }
}

function dispatch(element, type, overrides = {}) {
  const event = {
    target: element,
    stopPropagation() {},
    preventDefault() {},
    ...overrides
  };
  for (const listener of [...(element.listeners.get(type) || [])]) {
    listener(event);
  }
}

function createDocument() {
  const body = new MockElement('body');
  body.dataset = { navType: 'mega-menu' };

  const button = new MockElement('navigation-toggle');
  const overlay = new MockElement('mobile-menu-overlay');
  const documentObject = new MockElement('document');
  documentObject.body = body;
  documentObject.querySelector = selector => {
    if (selector === '#navigation-toggle') {
      return button;
    }
    if (selector === '#mobile-menu-overlay') {
      return overlay;
    }
    return null;
  };
  documentObject.querySelectorAll = () => [];
  return { documentObject, body, button, overlay };
}

function createWindow() {
  const storage = new Map();
  return {
    matchMedia: () => ({
      matches: false,
      addEventListener() {}
    }),
    localStorage: {
      getItem: name => (storage.has(name) ? storage.get(name) : null),
      setItem: (name, value) => storage.set(name, String(value))
    }
  };
}

function main() {
  const source = fs.readFileSync(MENU_SOURCE, 'utf8');
  const { documentObject, body, button, overlay } = createDocument();
  const windowObject = createWindow();

  const baseclass = {
    extend(definition) {
      function Constructor() {
        if (typeof definition.__init__ === 'function') {
          definition.__init__.apply(this, arguments);
        }
      }
      Object.assign(Constructor.prototype, definition);
      return Constructor;
    }
  };
  const ui = {
    menu: {
      load: () => new Promise(() => {})
    },
    changes: {}
  };
  const L = {
    env: {
      dispatchpath: ['admin', 'home']
    }
  };
  const factory = new Function(
    'baseclass',
    'ui',
    'L',
    '_',
    'E',
    'window',
    'document',
    'localStorage',
    source
  );
  const Menu = factory(
    baseclass,
    ui,
    L,
    value => value,
    () => new MockElement('generated'),
    windowObject,
    documentObject,
    windowObject.localStorage
  );

  const menu = new Menu();
  const clickRecords = button.listenerRecords.filter(record => record.type === 'click');
  assert(clickRecords.length === 1, `expected one button click listener, got ${clickRecords.length}`);
  assert(!clickRecords[0].options, 'button click listener must use bubble phase');
  assert(button.getAttribute('aria-expanded') === 'false', 'button must start collapsed');

  dispatch(button, 'click');
  assert(button.getAttribute('aria-expanded') === 'true', 'first click must expand button');
  assert(overlay.classList.contains('mobile-menu-open'), 'first click must open overlay');
  assert(body.classList.contains('mobile-navigation-open'), 'first click must mark body open');
  assert(body.style.overflow === 'hidden', 'first click must lock page overflow');

  dispatch(button, 'click');
  assert(button.getAttribute('aria-expanded') === 'false', 'second click must collapse button');
  assert(!overlay.classList.contains('mobile-menu-open'), 'second click must hide overlay');

  dispatch(button, 'click');
  dispatch(overlay, 'click', { target: overlay });
  assert(button.getAttribute('aria-expanded') === 'false', 'overlay click must collapse button');
  assert(!overlay.classList.contains('mobile-menu-open'), 'overlay click must hide overlay');
  assert(!body.classList.contains('mobile-navigation-open'), 'overlay click must clear body state');
  assert(body.style.overflow === '', 'overlay click must restore page overflow');
  assert(typeof menu.closeMobileNavigation === 'function', 'closeMobileNavigation must remain exposed');

  console.log(
    JSON.stringify({
      status: 'ok',
      source: path.relative(process.cwd(), MENU_SOURCE),
      listenerCount: clickRecords.length,
      bubblePhase: true,
      buttonToggle: true,
      overlayClose: true
    })
  );
}

try {
  main();
} catch (error) {
  console.error(error.stack || String(error));
  process.exitCode = 1;
}
