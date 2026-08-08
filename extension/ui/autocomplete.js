// A reusable async autocomplete dropdown for a text input.
//
// Attaches a suggestion list under an input: it debounces typing, fetches
// suggestions through a caller-supplied async function (which goes via the
// ApiClient -- this component never calls the backend itself), renders them, and
// supports keyboard navigation. A request token guards against a slow earlier
// query landing after a newer one. The Category, Location, and Pincode-driven
// Area fields all reuse it with different fetchers.

import { createLogger } from "../core/log.js";

const log = createLogger("ui.autocomplete");

/**
 * @typedef {object} Autocomplete
 * @property {() => void} close
 * @property {() => void} destroy
 */

/**
 * @param {object} deps
 * @param {HTMLInputElement} deps.input
 * @param {(query: string) => Promise<any[]>} deps.fetchSuggestions
 * @param {(item: any) => string} deps.renderItem   display text for one suggestion
 * @param {(item: any) => void} deps.onSelect
 * @param {number} [deps.minChars]   min length before querying (0 = suggest on focus)
 * @param {number} [deps.debounceMs]
 * @returns {Autocomplete}
 */
export function createAutocomplete({
  input,
  fetchSuggestions,
  renderItem,
  onSelect,
  minChars = 1,
  debounceMs = 180,
}) {
  const list = document.createElement("ul");
  list.className = "autocomplete-list";
  list.hidden = true;
  // The parent (a .field, position:relative) anchors the absolutely-placed list.
  const parent = input.parentElement ?? input;
  parent.append(list);

  /** @type {any[]} */
  let items = [];
  let active = -1;
  let token = 0;
  /** @type {any} */
  let timer = null;

  const close = () => {
    list.hidden = true;
    list.replaceChildren();
    items = [];
    active = -1;
  };

  const render = () => {
    list.replaceChildren();
    items.forEach((item, index) => {
      const li = document.createElement("li");
      li.className = "autocomplete-item" + (index === active ? " autocomplete-item--active" : "");
      li.textContent = renderItem(item);
      // mousedown (not click) so selection happens before the input's blur closes
      // the list; preventDefault keeps focus on the input.
      li.addEventListener("mousedown", (event) => {
        event.preventDefault();
        choose(index);
      });
      list.append(li);
    });
    list.hidden = items.length === 0;
  };

  /** @param {number} index */
  const choose = (index) => {
    const item = items[index];
    if (item !== undefined) {
      onSelect(item);
    }
    close();
  };

  const runQuery = async () => {
    const value = input.value.trim();
    if (value.length < minChars) {
      close();
      return;
    }
    const mine = ++token;
    try {
      const results = await fetchSuggestions(value);
      if (mine !== token) {
        return; // a newer keystroke superseded this request
      }
      items = results;
      active = -1;
      render();
    } catch (error) {
      if (mine === token) {
        log.debug("suggestions failed", error?.code ?? error);
        close();
      }
    }
  };

  const schedule = () => {
    if (timer !== null) {
      clearTimeout(timer);
    }
    timer = setTimeout(() => {
      timer = null;
      void runQuery();
    }, debounceMs);
  };

  const onInput = () => schedule();
  const onFocus = () => {
    if (minChars === 0 || input.value.trim().length >= minChars) {
      void runQuery();
    }
  };
  /** @param {KeyboardEvent} event */
  const onKeydown = (event) => {
    if (list.hidden) {
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      active = Math.min(active + 1, items.length - 1);
      render();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      active = Math.max(active - 1, 0);
      render();
    } else if (event.key === "Enter") {
      if (active >= 0) {
        event.preventDefault();
        choose(active);
      }
    } else if (event.key === "Escape") {
      close();
    }
  };
  // Delay close so a suggestion mousedown lands first.
  const onBlur = () => setTimeout(close, 120);

  input.addEventListener("input", onInput);
  input.addEventListener("focus", onFocus);
  input.addEventListener("keydown", onKeydown);
  input.addEventListener("blur", onBlur);

  return {
    close,
    destroy() {
      input.removeEventListener("input", onInput);
      input.removeEventListener("focus", onFocus);
      input.removeEventListener("keydown", onKeydown);
      input.removeEventListener("blur", onBlur);
      list.remove();
    },
  };
}
