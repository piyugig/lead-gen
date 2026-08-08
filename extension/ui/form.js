// The search form.
//
// Builds its own markup into the search region and collects a category, a place to
// search, a result cap, a provider, and a country. Autocomplete drives the place:
// the Category field suggests from /categories, and one Location field suggests from
// both /locations/cities (whole cities) and /locations/search (specific areas),
// while the Pincode field autofills the Location from /locations/pincode (and picking
// an area fills the pincode) -- two-way targeting. It validates client-side and hands
// a clean SearchRequestInput to onSubmit; it never calls the backend directly (all
// lookups go through the injected ApiClient).
//
// One Country choice drives two things: request.countryCode (the calling-code digits
// "91"/"1" sent to the backend) and an "IN"/"US" filter passed to the location
// lookups so suggestions match the selected country.
//
// Expansion (Milestone 5) is the default: a search grows outward across the nearest
// areas until it reaches Max results. The single "Search only this exact location"
// checkbox turns that off (expand=false), sending only the one location. `expand` is
// left out of the request when it is the default (true), so the backend applies it.

import { createLogger } from "../core/log.js";
import { createAutocomplete } from "./autocomplete.js";

const log = createLogger("ui.form");

/** @typedef {import("../api/types.js").SearchRequestInput} SearchRequestInput */
/** @typedef {import("../api/client.js").ApiClient} ApiClient */
/** @typedef {import("../api/types.js").LocationHit} LocationHit */
/** @typedef {LocationHit & { kind: "city" | "area" }} PlaceHit */

// Accepts a US ZIP (5 digits) or an India pincode (6 digits).
const _PINCODE = /^\d{5,6}$/;

// Maps the Country select's value (a calling code) to the location-filter country
// code the /locations endpoints expect. One user selection drives both.
const _COUNTRY_FILTER = { "91": "IN", "1": "US" };

/**
 * @param {string} tag
 * @param {Record<string, string>} [attrs]
 * @param {(Node | string)[]} [children]
 * @returns {HTMLElement}
 */
function h(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    node.setAttribute(key, value);
  }
  for (const child of children) {
    node.append(child);
  }
  return node;
}

/**
 * @typedef {object} SearchFormController
 * @property {(providers: string[]) => void} setProviders
 * @property {(enabled: boolean) => void} setEnabled
 * @property {(message: string | null) => void} setError
 * @property {() => void} reset
 * @property {(values: Partial<SearchRequestInput>) => void} fill
 * @property {() => void} focusFirst
 */

/**
 * Build the search form.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.container
 * @param {ApiClient} deps.client
 * @param {(request: SearchRequestInput) => void} deps.onSubmit
 * @returns {SearchFormController}
 */
export function createSearchForm({ container, client, onSubmit }) {
  const category = /** @type {HTMLInputElement} */ (
    h("input", { id: "sf-category", class: "field__input", type: "text", autocomplete: "off", placeholder: "e.g. dentist" })
  );
  const location = /** @type {HTMLInputElement} */ (
    h("input", { id: "sf-location", class: "field__input", type: "text", autocomplete: "off", placeholder: "city or area, e.g. New York or Malviya Nagar" })
  );
  const pincode = /** @type {HTMLInputElement} */ (
    h("input", { id: "sf-pincode", class: "field__input", type: "text", inputmode: "numeric", autocomplete: "off", maxlength: "6", placeholder: "optional, e.g. 302017 or 10001" })
  );
  const maxResults = /** @type {HTMLInputElement} */ (
    h("input", { id: "sf-max", class: "field__input", type: "number", min: "1", step: "1", placeholder: "server default" })
  );
  const provider = /** @type {HTMLSelectElement} */ (h("select", { id: "sf-provider", class: "field__input" }));
  const country = /** @type {HTMLSelectElement} */ (
    h("select", { id: "sf-country", class: "field__input" }, [
      h("option", { value: "91" }, ["India (+91)"]),
      h("option", { value: "1" }, ["USA (+1)"]),
    ])
  );
  country.value = "91";
  const onlyHere = /** @type {HTMLInputElement} */ (
    h("input", { id: "sf-only-here", class: "field-check__input", type: "checkbox" })
  );
  const errorLine = h("p", { class: "form-error", role: "alert", hidden: "" });
  const submit = /** @type {HTMLButtonElement} */ (
    h("button", { type: "submit", class: "button button--primary button--block" }, ["Search"])
  );

  const form = /** @type {HTMLFormElement} */ (
    h("form", { class: "search-form", novalidate: "" }, [
      h("div", { class: "field" }, [h("label", { class: "field__label", for: "sf-category" }, ["Category"]), category]),
      h("div", { class: "field" }, [h("label", { class: "field__label", for: "sf-country" }, ["Country"]), country]),
      h("div", { class: "field" }, [
        h("label", { class: "field__label", for: "sf-location" }, ["Location"]),
        location,
        h("span", { class: "field__hint" }, ["A city, an area, or a pincode. The search expands outward from here."]),
      ]),
      h("div", { class: "field-row" }, [
        h("div", { class: "field" }, [h("label", { class: "field__label", for: "sf-pincode" }, ["Pincode"]), pincode]),
        h("div", { class: "field" }, [h("label", { class: "field__label", for: "sf-max" }, ["Max results"]), maxResults]),
      ]),
      h("div", { class: "field" }, [h("label", { class: "field__label", for: "sf-provider" }, ["Provider"]), provider]),
      h("div", { class: "field-check" }, [
        h("label", { class: "field-check__label", for: "sf-only-here" }, [
          onlyHere,
          h("span", { class: "field-check__text" }, ["Search only this exact location"]),
        ]),
        h("span", { class: "field-check__hint" }, ["Off (default): keep expanding to nearby areas until Max results is reached."]),
      ]),
      errorLine,
      submit,
    ])
  );

  container.replaceChildren(form);

  // The current location-filter country ("IN"/"US"), derived from the Country
  // select. Read fresh on each fetch so changing the country reflects in the next
  // suggestion request without re-opening any dropdown.
  const countryFilter = () => _COUNTRY_FILTER[country.value];

  // --- Autocomplete wiring -------------------------------------------------
  // Category: suggest on focus (blank query returns the first page).
  createAutocomplete({
    input: category,
    fetchSuggestions: (q) => client.listCategories(q, 10),
    renderItem: (name) => name,
    onSelect: (name) => {
      category.value = name;
    },
    minChars: 0,
  });

  // Location: one field, suggesting both whole cities and specific areas. Cities
  // come first (a broad choice); picking a city sets the location to its name and
  // clears any pincode, picking an area sets "Area, District" and fills the pincode.
  createAutocomplete({
    input: location,
    fetchSuggestions: async (q) => {
      const [cities, areas] = await Promise.all([
        client.listCities(q, 4, countryFilter()),
        client.searchAreas(q, 6, countryFilter()),
      ]);
      return [
        ...cities.map((loc) => ({ ...loc, kind: "city" })),
        ...areas.map((loc) => ({ ...loc, kind: "area" })),
      ];
    },
    /** @param {PlaceHit} loc */
    renderItem: (loc) =>
      loc.kind === "city"
        ? `${loc.district}, ${loc.state} — whole city`
        : `${loc.area} — ${loc.district}, ${loc.state} (${loc.pincode})`,
    /** @param {PlaceHit} loc */
    onSelect: (loc) => {
      if (loc.kind === "city") {
        location.value = loc.district;
        pincode.value = "";
      } else {
        location.value = `${loc.area}, ${loc.district}`;
        pincode.value = loc.pincode;
      }
      setError(null);
    },
    minChars: 2,
  });

  // Pincode -> area autofill: as soon as a valid pincode (5-digit US ZIP or 6-digit
  // India pincode) is entered, fill the location from the pincode's area. Fires on
  // `input` (so it triggers the moment the last digit is typed, not only on blur) and
  // on `change`, guarded so it looks a pincode up at most once.
  let lastAutofilledPin = "";
  const autofillFromPincode = () => {
    const value = pincode.value.trim();
    if (!_PINCODE.test(value) || value === lastAutofilledPin) {
      return;
    }
    lastAutofilledPin = value;
    void client
      .lookupPincode(value)
      .then((hits) => {
        if (hits.length > 0) {
          const first = hits[0];
          location.value = `${first.area}, ${first.district}`;
          setError(null);
          log.debug("pincode autofill", value, "->", first.area);
        }
      })
      .catch((error) => log.debug("pincode lookup failed", error?.code ?? error));
  };
  pincode.addEventListener("input", autofillFromPincode);
  pincode.addEventListener("change", autofillFromPincode);

  /** @param {string | null} message */
  const setError = (message) => {
    if (message) {
      errorLine.textContent = message;
      errorLine.hidden = false;
    } else {
      errorLine.textContent = "";
      errorLine.hidden = true;
    }
  };

  /**
   * Validate inputs and build a request, or return null (having shown an error).
   * @returns {SearchRequestInput | null}
   */
  const collect = () => {
    const categoryValue = category.value.trim();
    const locationValue = location.value.trim();
    const pin = pincode.value.trim();

    if (categoryValue === "") {
      setError("Enter a category to search for.");
      category.focus();
      return null;
    }
    if (pin !== "" && !_PINCODE.test(pin)) {
      setError("A pincode must be 5 digits (US ZIP) or 6 digits (India).");
      pincode.focus();
      return null;
    }

    // The place to search: the Location field (with the pincode folded in for
    // precision), or a bare valid pincode when only that was given.
    let searchLocation;
    if (locationValue !== "") {
      searchLocation = pin && !locationValue.includes(pin) ? `${locationValue} ${pin}` : locationValue;
    } else if (_PINCODE.test(pin)) {
      searchLocation = pin;
    } else {
      setError("Enter a city, an area, or a pincode to search in.");
      location.focus();
      return null;
    }

    /** @type {SearchRequestInput} */
    const request = { category: categoryValue, location: searchLocation };

    const rawMax = maxResults.value.trim();
    if (rawMax !== "") {
      const parsed = Number(rawMax);
      if (!Number.isInteger(parsed) || parsed < 1) {
        setError("Max results must be a whole number of 1 or more.");
        maxResults.focus();
        return null;
      }
      request.maxResults = parsed;
    }

    if (provider.value !== "") {
      request.providers = [provider.value];
    }
    // expand is the default; only send it when the user opted OUT (this-location-only).
    if (onlyHere.checked) {
      request.expand = false;
    }
    if (country.value !== "") {
      request.countryCode = country.value;
    }

    setError(null);
    return request;
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const request = collect();
    if (request !== null) {
      log.debug("submit", request);
      onSubmit(request);
    }
  });

  return {
    setProviders(providers) {
      provider.replaceChildren();
      if (providers.length === 0) {
        provider.append(h("option", { value: "" }, ["(none available)"]));
        provider.disabled = true;
        return;
      }
      provider.disabled = false;
      for (const source of providers) {
        provider.append(h("option", { value: source }, [source]));
      }
    },
    setEnabled(enabled) {
      for (const control of [category, location, pincode, maxResults, country, provider, onlyHere, submit]) {
        control.disabled = !enabled;
      }
    },
    setError,
    reset() {
      category.value = "";
      location.value = "";
      pincode.value = "";
      maxResults.value = "";
      country.value = "91";
      onlyHere.checked = false;
      setError(null);
    },
    fill(values) {
      if (typeof values.category === "string") {
        category.value = values.category;
      }
      // The persisted lastQuery is a request (location + expand). Restore the
      // location and the this-location-only checkbox; best-effort on missing fields.
      if (typeof values.location === "string") {
        location.value = values.location;
      }
      onlyHere.checked = values.expand === false;
      if (typeof values.maxResults === "number") {
        maxResults.value = String(values.maxResults);
      }
      if (Array.isArray(values.providers) && values.providers.length > 0) {
        provider.value = values.providers[0];
      }
      if (typeof values.countryCode === "string" && values.countryCode !== "") {
        country.value = values.countryCode;
      }
    },
    focusFirst() {
      category.focus();
    },
  };
}
