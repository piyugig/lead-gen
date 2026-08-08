// ApiClient: wire<->domain mapping and the expand contract.
import "./_stubs.mjs";
import { installFetch, jsonResponse } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { ApiClient } from "../api/client.js";
import { ApiError } from "../api/errors.js";

const BASE = "http://127.0.0.1:8000";
const provider = async () => BASE;

test("submitSearch sends expand:false only when expand is false", async () => {
  const calls = installFetch(() => jsonResponse({ job_id: "j1", status: "pending" }));
  const client = new ApiClient(provider);

  const accepted = await client.submitSearch({
    category: "dentist",
    location: "Malviya Nagar",
    expand: false,
  });

  assert.deepEqual(accepted, { jobId: "j1", status: "pending" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "http://127.0.0.1:8000/api/v1/search");
  assert.equal(calls[0].init.method, "POST");
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.expand, false);
  assert.equal(body.category, "dentist");
  assert.equal(body.location, "Malviya Nagar");
});

test("submitSearch omits expand by default (auto-expand is the backend default)", async () => {
  const client = new ApiClient(provider);

  const callsA = installFetch(() => jsonResponse({ job_id: "j2", status: "pending" }));
  await client.submitSearch({ category: "cafe", location: "Jaipur" });
  const bodyA = JSON.parse(callsA[0].init.body);
  assert.equal("expand" in bodyA, false);

  const callsB = installFetch(() => jsonResponse({ job_id: "j3", status: "pending" }));
  await client.submitSearch({ category: "cafe", location: "Jaipur", expand: true });
  const bodyB = JSON.parse(callsB[0].init.body);
  assert.equal("expand" in bodyB, false);
});

test("submitSearch forwards maxResults and providers only when present", async () => {
  const calls = installFetch(() => jsonResponse({ job_id: "j4", status: "pending" }));
  const client = new ApiClient(provider);
  await client.submitSearch({
    category: "gym",
    location: "Delhi",
    maxResults: 25,
    providers: ["google_maps"],
  });
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.max_results, 25);
  assert.deepEqual(body.providers, ["google_maps"]);
});

test("submitSearch sends country_code only when countryCode is set", async () => {
  const client = new ApiClient(provider);

  const callsA = installFetch(() => jsonResponse({ job_id: "c1", status: "pending" }));
  await client.submitSearch({ category: "cafe", location: "New York", countryCode: "1" });
  const bodyA = JSON.parse(callsA[0].init.body);
  assert.equal(bodyA.country_code, "1");

  const callsB = installFetch(() => jsonResponse({ job_id: "c2", status: "pending" }));
  await client.submitSearch({ category: "cafe", location: "Jaipur" });
  const bodyB = JSON.parse(callsB[0].init.body);
  assert.equal("country_code" in bodyB, false);
});

test("mapQuery reads country_code (and defaults to empty string)", async () => {
  installFetch(() =>
    jsonResponse({
      job_id: "c3",
      status: "running",
      query: {
        category: "dentist",
        location: "New York",
        max_results: 50,
        providers: [],
        expand: false,
        country_code: "1",
      },
      leads_found: 2,
      created_at: "2026-01-01T00:00:00Z",
    }),
  );
  const client = new ApiClient(provider);
  const status = await client.getJob("c3");
  assert.equal(status.query.countryCode, "1");

  installFetch(() =>
    jsonResponse({
      job_id: "c4",
      status: "running",
      query: { category: "cafe", location: "Jaipur", max_results: 50, providers: [] },
      leads_found: 0,
      created_at: "2026-01-01T00:00:00Z",
    }),
  );
  const noCountry = await client.getJob("c4");
  assert.equal(noCountry.query.countryCode, "");
});

test("mapLead maps socials (object) and defaults to {} when absent", async () => {
  installFetch(() =>
    jsonResponse({
      job_id: "c5",
      count: 2,
      leads: [
        {
          name: "Acme",
          source: "google_maps",
          status: "enriched",
          socials: { instagram: "https://instagram.com/acme", whatsapp: "https://wa.me/12125551234" },
        },
        { name: "Bare Co", source: "just_dial", status: "new" },
      ],
    }),
  );
  const client = new ApiClient(provider);
  const results = await client.getResults("c5");
  assert.deepEqual(results.leads[0].socials, {
    instagram: "https://instagram.com/acme",
    whatsapp: "https://wa.me/12125551234",
  });
  assert.deepEqual(results.leads[1].socials, {});
});

test("getJob maps expand -> query.expand (false)", async () => {
  installFetch(() =>
    jsonResponse({
      job_id: "j5",
      status: "running",
      query: {
        category: "dentist",
        location: "Malviya Nagar",
        max_results: 50,
        providers: ["google_maps"],
        expand: false,
      },
      leads_found: 7,
      created_at: "2026-01-01T00:00:00Z",
    }),
  );
  const client = new ApiClient(provider);
  const status = await client.getJob("j5");
  assert.equal(status.jobId, "j5");
  assert.equal(status.status, "running");
  assert.equal(status.leadsFound, 7);
  assert.equal(status.query.expand, false);
  assert.deepEqual(status.query.providers, ["google_maps"]);
  // Absent optional timestamps default to null.
  assert.equal(status.startedAt, null);
  assert.equal(status.finishedAt, null);
});

test("getJob defaults a missing expand to true", async () => {
  installFetch(() =>
    jsonResponse({
      job_id: "j6",
      status: "completed",
      query: { category: "cafe", location: "Jaipur", max_results: 50, providers: [] },
      leads_found: 3,
      created_at: "2026-01-01T00:00:00Z",
    }),
  );
  const client = new ApiClient(provider);
  const status = await client.getJob("j6");
  assert.equal(status.query.expand, true);
  assert.deepEqual(status.query.providers, []);
});

test("getResults maps lead shape (snake_case -> camelCase, defaults)", async () => {
  installFetch(() =>
    jsonResponse({
      job_id: "j7",
      count: 1,
      leads: [
        {
          lead_id: 42,
          name: "Acme Dental",
          category: "dentist",
          phone: "+919812345678",
          primary_email: "hi@acme.example",
          emails: ["hi@acme.example", "info@acme.example"],
          website: "https://acme.example",
          address: "1 Main St",
          city: "Jaipur",
          rating: 4.5,
          reviews_count: 120,
          source: "google_maps",
          source_ref: "gm:abc",
          status: "enriched",
        },
        { name: "Bare Co", source: "just_dial", status: "new" },
      ],
    }),
  );
  const client = new ApiClient(provider);
  const results = await client.getResults("j7");
  assert.equal(results.jobId, "j7");
  assert.equal(results.count, 1);
  assert.equal(results.leads.length, 2);

  const a = results.leads[0];
  assert.equal(a.leadId, 42);
  assert.equal(a.primaryEmail, "hi@acme.example");
  assert.deepEqual(a.emails, ["hi@acme.example", "info@acme.example"]);
  assert.equal(a.reviewsCount, 120);
  assert.equal(a.sourceRef, "gm:abc");

  const b = results.leads[1];
  assert.equal(b.leadId, null);
  assert.equal(b.phone, null);
  assert.equal(b.primaryEmail, null);
  assert.deepEqual(b.emails, []);
  assert.equal(b.city, null);
});

test("_request raises ApiError from the error envelope on a non-2xx response", async () => {
  installFetch(() =>
    jsonResponse(
      { error: { code: "JOB_NOT_FOUND", message: "No such job.", retryable: false, request_id: "req-9" } },
      { ok: false, status: 404 },
    ),
  );
  const client = new ApiClient(provider);
  await assert.rejects(
    () => client.getJob("nope"),
    (err) => {
      assert.ok(err instanceof ApiError);
      assert.equal(err.code, "JOB_NOT_FOUND");
      assert.equal(err.status, 404);
      assert.equal(err.requestId, "req-9");
      assert.equal(err.retryable, false);
      return true;
    },
  );
});

test("_request wraps a network failure as BACKEND_UNREACHABLE (retryable)", async () => {
  globalThis.fetch = async () => {
    throw new TypeError("Failed to fetch");
  };
  const client = new ApiClient(provider);
  await assert.rejects(
    () => client.listProviders(),
    (err) => {
      assert.ok(err instanceof ApiError);
      assert.equal(err.code, "BACKEND_UNREACHABLE");
      assert.equal(err.retryable, true);
      return true;
    },
  );
});

test("exportXlsx requests the export path with blob parse", async () => {
  const calls = installFetch(() => jsonResponse({ __ignored: true }));
  const client = new ApiClient(provider);
  const blob = await client.exportXlsx("j8");
  assert.equal(calls[0].url, "http://127.0.0.1:8000/api/v1/search/j8/export");
  assert.equal(calls[0].init.method, "GET");
  assert.ok(blob && blob.__blob === true);
});

test("listCities builds the URL (q, limit, country) and maps results", async () => {
  const calls = installFetch(() =>
    jsonResponse({
      locations: [
        { pincode: "302017", area: "Malviya Nagar", district: "Jaipur", state: "Rajasthan" },
      ],
    }),
  );
  const client = new ApiClient(provider);
  const hits = await client.listCities("jai", 5, "IN");

  assert.equal(calls.length, 1);
  const url = new URL(calls[0].url);
  assert.equal(url.pathname, "/api/v1/locations/cities");
  assert.equal(url.searchParams.get("q"), "jai");
  assert.equal(url.searchParams.get("limit"), "5");
  assert.equal(url.searchParams.get("country"), "IN");
  assert.equal(calls[0].init.method, "GET");
  assert.deepEqual(hits, [
    { pincode: "302017", area: "Malviya Nagar", district: "Jaipur", state: "Rajasthan" },
  ]);
});

test("listCities omits country when it is not given, and allows a blank query", async () => {
  const calls = installFetch(() => jsonResponse({ locations: [] }));
  const client = new ApiClient(provider);
  await client.listCities("");
  const url = new URL(calls[0].url);
  assert.equal(url.searchParams.get("q"), "");
  assert.equal(url.searchParams.has("country"), false);
});

test("searchAreas appends country only when set (existing callers unaffected)", async () => {
  const client = new ApiClient(provider);

  const callsA = installFetch(() => jsonResponse({ locations: [] }));
  await client.searchAreas("malv", 8, "US");
  const urlA = new URL(callsA[0].url);
  assert.equal(urlA.pathname, "/api/v1/locations/search");
  assert.equal(urlA.searchParams.get("country"), "US");

  const callsB = installFetch(() => jsonResponse({ locations: [] }));
  await client.searchAreas("malv");
  const urlB = new URL(callsB[0].url);
  assert.equal(urlB.searchParams.has("country"), false);
});

test("health never throws and reports unreachable on failure", async () => {
  globalThis.fetch = async () => {
    throw new Error("down");
  };
  const client = new ApiClient(provider);
  const result = await client.health();
  assert.equal(result.reachable, false);
  assert.equal(result.status, "unreachable");
  assert.equal(result.httpStatus, null);
});

// --- Auth: bearer attach + 401 handling (Milestone 6, P2.3) ----------------
test("attaches Authorization when the tokenProvider returns a token", async () => {
  const calls = installFetch(() => jsonResponse({ providers: [] }));
  const client = new ApiClient(provider, { tokenProvider: async () => "tok-123" });
  await client.listProviders();
  assert.equal(calls[0].init.headers.Authorization, "Bearer tok-123");
});

test("omits Authorization when there is no token", async () => {
  const calls = installFetch(() => jsonResponse({ providers: [] }));
  const client = new ApiClient(provider); // default tokenProvider -> null
  await client.listProviders();
  assert.equal("Authorization" in calls[0].init.headers, false);
});

test("a 401 calls onUnauthorized and throws an ApiError", async () => {
  installFetch(() =>
    jsonResponse(
      { error: { code: "UNAUTHENTICATED", message: "Sign in." } },
      { ok: false, status: 401 },
    ),
  );
  let called = 0;
  const client = new ApiClient(provider, { onUnauthorized: () => (called += 1) });
  await assert.rejects(() => client.listProviders(), (e) => e instanceof ApiError && e.code === "UNAUTHENTICATED");
  assert.equal(called, 1);
});

test("a 402 calls onSubscriptionRequired and throws an ApiError", async () => {
  installFetch(() =>
    jsonResponse(
      { error: { code: "SUBSCRIPTION_REQUIRED", message: "Renew." } },
      { ok: false, status: 402 },
    ),
  );
  let seen = null;
  const client = new ApiClient(provider, { onSubscriptionRequired: (e) => (seen = e) });
  await assert.rejects(() => client.listProviders(), (e) => e instanceof ApiError && e.code === "SUBSCRIPTION_REQUIRED");
  assert.ok(seen instanceof ApiError && seen.code === "SUBSCRIPTION_REQUIRED");
});
