// ui/results.js + ui/export.js: lead cards and the XLSX download anchor.
import "./_stubs.mjs";
import { StubElement, findByClass, findAllByClass, flush } from "./_stubs.mjs";
import { test } from "node:test";
import assert from "node:assert/strict";

import { createResultsView } from "../ui/results.js";
import { downloadXlsx } from "../ui/export.js";

function lead(overrides = {}) {
  return {
    leadId: 1,
    name: "Acme Dental",
    category: "dentist",
    phone: "+919812345678",
    primaryEmail: "hi@acme.example",
    emails: ["hi@acme.example"],
    website: "https://acme.example",
    address: "1 Main St",
    city: "Jaipur",
    rating: 4.5,
    reviewsCount: 120,
    source: "google_maps",
    sourceRef: "gm:abc",
    status: "enriched",
    socials: {},
    ...overrides,
  };
}

function status(overrides = {}) {
  return { jobId: "j1", status: "completed", leadsFound: 2, ...overrides };
}

test("renders one card per lead with name, count, and export button", async () => {
  const container = new StubElement("div");
  const client = {
    async getResults() {
      return { jobId: "j1", count: 2, leads: [lead({ name: "Acme Dental" }), lead({ leadId: 2, name: "Beta Clinic" })] };
    },
  };
  const view = createResultsView({ container, client, onExport: async () => {} });

  await view.load("j1", status());

  const cards = findAllByClass(container, "lead-card");
  assert.equal(cards.length, 2);

  const names = findAllByClass(container, "lead-card__name").map((n) => n.textContent);
  assert.deepEqual(names, ["Acme Dental", "Beta Clinic"]);

  const header = findByClass(container, "results-header__count");
  assert.match(header.textContent, /2 leads/);

  const exportButton = findByClass(container, "button--primary");
  assert.ok(exportButton);
  assert.equal(exportButton.disabled, false);
});

test("renders social links (in order) when a lead has socials, none when empty", async () => {
  const container = new StubElement("div");
  const client = {
    async getResults() {
      return {
        jobId: "j1",
        count: 2,
        leads: [
          lead({
            name: "With Socials",
            socials: {
              whatsapp: "https://wa.me/12125551234",
              instagram: "https://instagram.com/acme",
              linkedin: "https://linkedin.com/company/acme",
            },
          }),
          lead({ leadId: 2, name: "No Socials", socials: {} }),
        ],
      };
    },
  };
  const view = createResultsView({ container, client, onExport: async () => {} });

  await view.load("j1", status());

  const rows = findAllByClass(container, "lead-socials");
  assert.equal(rows.length, 1); // only the first card has a social row

  const links = findAllByClass(container, "lead-social");
  assert.equal(links.length, 3);
  // Fixed display order: instagram, whatsapp, linkedin, ...
  assert.deepEqual(links.map((l) => l.textContent), ["Instagram", "WhatsApp", "LinkedIn"]);
  assert.equal(links[0].href, "https://instagram.com/acme");
  assert.equal(links[0].target, "_blank");
  assert.equal(links[0].getAttribute("aria-label"), "Instagram profile");
});

test("empty result set disables export and shows the empty note", async () => {
  const container = new StubElement("div");
  const client = {
    async getResults() {
      return { jobId: "j1", count: 0, leads: [] };
    },
  };
  const view = createResultsView({ container, client, onExport: async () => {} });

  await view.load("j1", status({ leadsFound: 0 }));

  assert.equal(findAllByClass(container, "lead-card").length, 0);
  const empty = findByClass(container, "results-empty");
  assert.match(empty.textContent, /No leads were found/i);
  const exportButton = findByClass(container, "button--primary");
  assert.equal(exportButton.disabled, true);
});

test("clicking Export invokes onExport with the jobId", async () => {
  const container = new StubElement("div");
  const client = {
    async getResults() {
      return { jobId: "j1", count: 1, leads: [lead()] };
    },
  };
  const exported = [];
  const view = createResultsView({
    container,
    client,
    onExport: async (jobId) => exported.push(jobId),
  });
  await view.load("j1", status({ leadsFound: 1 }));

  const exportButton = findByClass(container, "button--primary");
  exportButton.dispatchEvent({ type: "click", preventDefault() {} });
  await flush();

  assert.deepEqual(exported, ["j1"]);
});

test("downloadXlsx creates a download anchor and clicks it", async () => {
  const clicked = [];
  const client = {
    async exportXlsx(jobId) {
      return { __blob: true, jobId };
    },
  };
  // Record anchors that get clicked.
  const origCreate = globalThis.document.createElement.bind(globalThis.document);
  globalThis.document.createElement = (tag) => {
    const el = origCreate(tag);
    if (String(tag).toLowerCase() === "a") {
      const realClick = el.click.bind(el);
      el.click = () => {
        clicked.push({ href: el.href, download: el.download });
        realClick();
      };
    }
    return el;
  };

  try {
    await downloadXlsx(client, "job-77");
  } finally {
    globalThis.document.createElement = origCreate;
  }

  assert.equal(clicked.length, 1);
  assert.equal(clicked[0].download, "search-job-77.xlsx");
  assert.match(clicked[0].href, /^blob:/);
});
