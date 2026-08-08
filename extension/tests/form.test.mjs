// ui/form.js: the search form -- single Location field, expand default + the
// this-location-only checkbox, country filter, validation, reset, fill.
import "./_stubs.mjs";
import { StubElement, findById, findByClass, makeEvent } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createSearchForm } from "../ui/form.js";

/**
 * A client whose autocomplete/lookup methods record the args they were called with
 * (so tests can assert the country filter is forwarded) and return nothing.
 */
function stubClient() {
  const calls = { listCities: [], searchAreas: [], lookupPincode: [] };
  return {
    calls,
    async listCategories() {
      return [];
    },
    async listCities(q, limit, country) {
      calls.listCities.push({ q, limit, country });
      return [];
    },
    async searchAreas(q, limit, country) {
      calls.searchAreas.push({ q, limit, country });
      return [];
    },
    async lookupPincode(pin) {
      calls.lookupPincode.push(pin);
      return [];
    },
  };
}

/** Build a form in a fresh container; return the controller + handles. */
function mountForm() {
  const container = new StubElement("div");
  /** @type {any[]} */
  const submitted = [];
  const client = stubClient();
  const controller = createSearchForm({
    container,
    client,
    onSubmit: (req) => submitted.push(req),
  });
  return {
    container,
    controller,
    client,
    submitted,
    form: container.children[0],
    category: findById(container, "sf-category"),
    location: findById(container, "sf-location"),
    pincode: findById(container, "sf-pincode"),
    maxResults: findById(container, "sf-max"),
    provider: findById(container, "sf-provider"),
    country: findById(container, "sf-country"),
    onlyHere: findById(container, "sf-only-here"),
    errorLine: findByClass(container, "form-error"),
  };
}

function submit(h) {
  h.form.dispatchEvent(makeEvent("submit"));
}

test("the this-location-only checkbox is present and unchecked by default", () => {
  const h = mountForm();
  assert.ok(h.onlyHere, "checkbox present");
  assert.equal(h.onlyHere.checked, false);
  // The old separate City field is gone.
  assert.equal(findById(h.container, "sf-city"), null);
});

test("a search expands by default (expand omitted from the request)", () => {
  const h = mountForm();
  h.category.value = "dentist";
  h.location.value = "New York";

  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].location, "New York");
  assert.equal(h.submitted[0].category, "dentist");
  assert.equal("expand" in h.submitted[0], false); // default → backend expands
});

test("checking 'only this location' sends expand:false", () => {
  const h = mountForm();
  h.category.value = "dentist";
  h.location.value = "Malviya Nagar";
  h.onlyHere.checked = true;

  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].expand, false);
  assert.equal(h.submitted[0].location, "Malviya Nagar");
});

test("blank category is rejected: no submit, error shown, field focused", () => {
  const h = mountForm();
  h.category.value = "   ";
  h.location.value = "Jaipur";

  submit(h);

  assert.equal(h.submitted.length, 0);
  assert.equal(h.errorLine.hidden, false);
  assert.match(h.errorLine.textContent, /category/i);
  assert.equal(h.category.focused, true);
});

test("no location or pincode is rejected with a helpful error", () => {
  const h = mountForm();
  h.category.value = "cafe";

  submit(h);

  assert.equal(h.submitted.length, 0);
  assert.match(h.errorLine.textContent, /city.*area.*pincode/i);
});

test("a too-short (non 5-or-6-digit) pincode is rejected", () => {
  const h = mountForm();
  h.category.value = "cafe";
  h.location.value = "Jaipur";
  h.pincode.value = "123";

  submit(h);

  assert.equal(h.submitted.length, 0);
  assert.match(h.errorLine.textContent, /5 digits|6 digits/i);
});

test("a 5-digit US ZIP is accepted and folded into the location", () => {
  const h = mountForm();
  h.category.value = "cafe";
  h.location.value = "New York";
  h.pincode.value = "10001";

  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].location, "New York 10001");
});

test("a valid pincode alone is a valid place to search", () => {
  const h = mountForm();
  h.category.value = "cafe";
  h.pincode.value = "302017";

  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].location, "302017");
  assert.equal("expand" in h.submitted[0], false);
});

test("the Country select defaults to India and drives request.countryCode", () => {
  const h = mountForm();
  assert.equal(h.country.value, "91");

  h.category.value = "dentist";
  h.location.value = "Jaipur";
  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].countryCode, "91");
});

test("selecting USA sends countryCode = 1", () => {
  const h = mountForm();
  h.category.value = "dentist";
  h.location.value = "New York";
  h.country.value = "1";

  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].countryCode, "1");
});

test("Country drives the IN/US filter passed to listCities and searchAreas", async () => {
  const h = mountForm();

  // Default India -> "IN". The single Location field queries both endpoints.
  h.location.value = "Jaip";
  h.location.dispatchEvent(makeEvent("input"));
  await new Promise((r) => setTimeout(r, 200));

  assert.equal(h.client.calls.listCities.at(-1).country, "IN");
  assert.equal(h.client.calls.searchAreas.at(-1).country, "IN");

  // Switch to USA -> "US".
  h.country.value = "1";
  h.location.value = "New";
  h.location.dispatchEvent(makeEvent("input"));
  await new Promise((r) => setTimeout(r, 200));

  assert.equal(h.client.calls.listCities.at(-1).country, "US");
  assert.equal(h.client.calls.searchAreas.at(-1).country, "US");
});

test("a 5-digit pincode triggers the area autofill lookup", async () => {
  const container = new StubElement("div");
  const looked = [];
  const client = {
    async listCategories() {
      return [];
    },
    async listCities() {
      return [];
    },
    async searchAreas() {
      return [];
    },
    async lookupPincode(pin) {
      looked.push(pin);
      return [{ area: "Chelsea", district: "Manhattan", state: "NY", pincode: pin }];
    },
  };
  createSearchForm({ container, client, onSubmit: () => {} });
  const pincode = findById(container, "sf-pincode");

  pincode.value = "10001";
  pincode.dispatchEvent(makeEvent("input"));
  await new Promise((r) => setTimeout(r, 0));

  assert.deepEqual(looked, ["10001"]);
  const location = findById(container, "sf-location");
  assert.equal(location.value, "Chelsea, Manhattan");
});

test("reset() returns the Country select to India", () => {
  const h = mountForm();
  h.country.value = "1";
  h.controller.reset();
  assert.equal(h.country.value, "91");
});

test("fill() restores a saved countryCode", () => {
  const h = mountForm();
  h.controller.fill({ category: "gym", location: "Austin", countryCode: "1" });
  assert.equal(h.country.value, "1");
});

test("a valid pincode is folded into the location", () => {
  const h = mountForm();
  h.category.value = "cafe";
  h.location.value = "Malviya Nagar";
  h.pincode.value = "302017";

  submit(h);

  assert.equal(h.submitted.length, 1);
  assert.equal(h.submitted[0].location, "Malviya Nagar 302017");
});

test("max results must be a positive whole number", () => {
  const h = mountForm();
  h.category.value = "cafe";
  h.location.value = "Jaipur";
  h.maxResults.value = "0";

  submit(h);

  assert.equal(h.submitted.length, 0);
  assert.match(h.errorLine.textContent, /whole number/i);
});

test("reset() clears Location, Pincode, Max, the checkbox, and the error", () => {
  const h = mountForm();
  h.category.value = "cafe";
  h.location.value = "Malviya Nagar";
  h.pincode.value = "302017";
  h.maxResults.value = "10";
  h.onlyHere.checked = true;
  h.controller.setError("boom");
  assert.equal(h.errorLine.hidden, false);

  h.controller.reset();

  assert.equal(h.category.value, "");
  assert.equal(h.location.value, "");
  assert.equal(h.pincode.value, "");
  assert.equal(h.maxResults.value, "");
  assert.equal(h.onlyHere.checked, false);
  assert.equal(h.errorLine.hidden, true);
});

test("fill() restores an expanding query with the checkbox unchecked", () => {
  const h = mountForm();
  h.controller.fill({ category: "gym", location: "Delhi", maxResults: 30, expand: true });
  assert.equal(h.category.value, "gym");
  assert.equal(h.location.value, "Delhi");
  assert.equal(h.maxResults.value, "30");
  assert.equal(h.onlyHere.checked, false);
});

test("fill() checks the only-here box when expand is false", () => {
  const h = mountForm();
  h.controller.fill({ category: "gym", location: "Malviya Nagar", expand: false });
  assert.equal(h.location.value, "Malviya Nagar");
  assert.equal(h.onlyHere.checked, true);
});
