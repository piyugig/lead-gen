// Shared test stubs for the Lead Generator extension.
//
// The extension modules are written for a browser (DOM + chrome + fetch). Under
// Node we supply just enough of each surface for the logic under test to run.
// Importing this module for its side effects installs the globals the source
// modules touch at call time (document, chrome), so it MUST be imported before
// the modules that use them. Timers are left as Node's real timers: the poller
// takes an injectable timer, and export/autocomplete's setTimeout(…, 0) work
// fine against real timers.

// --- A minimal DOM ----------------------------------------------------------

/** A text node -- childNodes may hold these alongside elements. */
class StubText {
  /** @param {string} text */
  constructor(text) {
    this.nodeType = 3;
    this.textContent = String(text);
    this.parentElement = null;
  }
}

/** A minimal element node covering the surface the UI modules use. */
export class StubElement {
  /** @param {string} tag */
  constructor(tag) {
    this.nodeType = 1;
    this.tagName = String(tag).toUpperCase();
    /** @type {(StubElement | StubText)[]} */
    this.childNodes = [];
    /** @type {Record<string, string>} */
    this.attributes = {};
    /** @type {Record<string, Function[]>} */
    this._listeners = {};
    this.parentElement = null;

    // Common element properties the modules read/write directly.
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.href = "";
    this.download = "";
    this.target = "";
    this.rel = "";
    this.id = "";
    this.focused = false;
    this.clicked = false;
    this._className = "";
    this.style = {};

    this.classList = {
      add: (c) => {
        const set = new Set(this._className.split(/\s+/).filter(Boolean));
        set.add(c);
        this._className = [...set].join(" ");
      },
      remove: (c) => {
        const set = new Set(this._className.split(/\s+/).filter(Boolean));
        set.delete(c);
        this._className = [...set].join(" ");
      },
      contains: (c) => this._className.split(/\s+/).includes(c),
      toggle: (c) => {
        if (this.classList.contains(c)) this.classList.remove(c);
        else this.classList.add(c);
      },
    };
  }

  get className() {
    return this._className;
  }
  set className(v) {
    this._className = String(v);
    this.attributes.class = this._className;
  }

  setAttribute(key, value) {
    this.attributes[key] = String(value);
    if (key === "id") this.id = String(value);
    if (key === "class") this._className = String(value);
    if (key === "hidden") this.hidden = true;
  }
  getAttribute(key) {
    return Object.prototype.hasOwnProperty.call(this.attributes, key) ? this.attributes[key] : null;
  }

  /** @param {(StubElement | StubText | string | number)[]} kids */
  append(...kids) {
    for (const kid of kids) {
      const node =
        kid instanceof StubElement || kid instanceof StubText ? kid : new StubText(String(kid));
      node.parentElement = this;
      this.childNodes.push(node);
    }
  }

  replaceChildren(...kids) {
    for (const child of this.childNodes) child.parentElement = null;
    this.childNodes = [];
    this.append(...kids);
  }

  remove() {
    const parent = this.parentElement;
    if (parent) {
      parent.childNodes = parent.childNodes.filter((n) => n !== this);
      this.parentElement = null;
    }
  }

  /** @returns {StubElement[]} element children only */
  get children() {
    return /** @type {StubElement[]} */ (this.childNodes.filter((n) => n.nodeType === 1));
  }

  get firstChild() {
    return this.childNodes[0] ?? null;
  }

  get textContent() {
    return this.childNodes
      .map((n) => (n.nodeType === 3 ? n.textContent : n.textContent))
      .join("");
  }
  set textContent(v) {
    for (const child of this.childNodes) child.parentElement = null;
    this.childNodes = v === "" || v === null || v === undefined ? [] : [new StubText(v)];
  }

  addEventListener(type, fn) {
    (this._listeners[type] ??= []).push(fn);
  }
  removeEventListener(type, fn) {
    const list = this._listeners[type];
    if (list) this._listeners[type] = list.filter((f) => f !== fn);
  }
  dispatchEvent(event) {
    for (const fn of this._listeners[event.type] ?? []) fn(event);
    return true;
  }

  focus() {
    this.focused = true;
  }
  click() {
    this.clicked = true;
    this.dispatchEvent(makeEvent("click"));
  }
}

/** Build a DOM-ish event object with a working preventDefault(). */
export function makeEvent(type, extra = {}) {
  return {
    type,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    ...extra,
  };
}

/** Create a fresh document stub with a body element. */
export function createDocument() {
  const body = new StubElement("body");
  return {
    body,
    createElement: (tag) => new StubElement(tag),
  };
}

/**
 * Depth-first search for the first descendant (or root) with a matching id.
 * @param {StubElement} root
 * @param {string} id
 * @returns {StubElement | null}
 */
export function findById(root, id) {
  if (root.id === id) return root;
  for (const child of root.children) {
    const hit = findById(child, id);
    if (hit) return hit;
  }
  return null;
}

/** @param {StubElement} el @param {string} token whole class token (not a substring) */
function hasClass(el, token) {
  return typeof el.className === "string" && el.className.split(/\s+/).includes(token);
}

/**
 * Depth-first search for the first descendant carrying the exact class token.
 * @param {StubElement} root
 * @param {string} token
 * @returns {StubElement | null}
 */
export function findByClass(root, token) {
  if (hasClass(root, token)) return root;
  for (const child of root.children) {
    const hit = findByClass(child, token);
    if (hit) return hit;
  }
  return null;
}

/** Collect every descendant element (and the root) carrying the exact class token. */
export function findAllByClass(root, token, acc = []) {
  if (hasClass(root, token)) acc.push(root);
  for (const child of root.children) findAllByClass(child, token, acc);
  return acc;
}

// --- A minimal chrome.storage.local -----------------------------------------

/** Create an in-memory chrome stub (chrome.storage.local get/set/remove). */
export function createChrome() {
  /** @type {Record<string, unknown>} */
  const store = {};
  return {
    storage: {
      local: {
        async get(key) {
          if (typeof key === "string") {
            return Object.prototype.hasOwnProperty.call(store, key) ? { [key]: store[key] } : {};
          }
          return { ...store };
        },
        async set(obj) {
          Object.assign(store, obj);
        },
        async remove(key) {
          delete store[key];
        },
      },
    },
    _store: store,
  };
}

// --- fetch / Response helpers -----------------------------------------------

/**
 * Build a Response-like object for the client's _request/ApiError paths.
 * @param {unknown} body
 * @param {{ ok?: boolean, status?: number, kind?: "json" | "invalid" }} [opts]
 */
export function jsonResponse(body, { ok = true, status = 200, kind = "json" } = {}) {
  return {
    ok,
    status,
    async json() {
      if (kind === "invalid") throw new Error("not json");
      return body;
    },
    async text() {
      return typeof body === "string" ? body : JSON.stringify(body);
    },
    async blob() {
      return { __blob: true, body };
    },
  };
}

/**
 * Install a recording fetch stub. `handler(url, init)` returns a Response-like.
 * Returns the calls array; each entry is { url, init }.
 */
export function installFetch(handler) {
  /** @type {{ url: string, init: any }[]} */
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init });
    return handler(url, init, calls.length - 1);
  };
  return calls;
}

// --- Install the browser globals the source modules read at call time -------

if (!globalThis.chrome) globalThis.chrome = createChrome();
if (!globalThis.document) globalThis.document = createDocument();

// Stub URL.createObjectURL / revokeObjectURL so export.js can pass any blob-like
// (the native Node 24 implementation rejects non-Blob objects). We override
// without disturbing the real URL constructor (config.js uses `new URL`).
{
  let n = 0;
  URL.createObjectURL = () => `blob:stub/${++n}`;
  URL.revokeObjectURL = () => {};
}

/** A controllable fake timer for the poller's injectable timer dependency. */
export function makeFakeTimer() {
  /** @type {{ id: number, cb: () => void, ms: number }[]} */
  const queue = [];
  let seq = 0;
  return {
    set(cb, ms) {
      const id = ++seq;
      queue.push({ id, cb, ms });
      return id;
    },
    clear(id) {
      const i = queue.findIndex((t) => t.id === id);
      if (i >= 0) queue.splice(i, 1);
    },
    /** number of scheduled timers */
    count() {
      return queue.length;
    },
    /** the delay of the most recently scheduled timer */
    lastMs() {
      return queue.length ? queue[queue.length - 1].ms : null;
    },
    /** fire the earliest scheduled timer and drain microtasks */
    async fire() {
      const t = queue.shift();
      if (!t) throw new Error("no timer scheduled to fire");
      t.cb();
      await flush();
    },
  };
}

/** Resolve after the current microtask queue drains (via a real macrotask). */
export function flush() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}
