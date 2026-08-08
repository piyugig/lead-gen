# Extension tests

Runnable regression tests for the extension's core logic, using Node's built-in
test runner (`node:test` + `node:assert/strict`). No dependencies, no build step —
the tests import the real ESM modules from `../api`, `../core`, and `../ui`.

## How to run

Node does its own glob expansion for `--test`, so **quote the pattern** and it
works identically in Bash and PowerShell.

From the repo root (`D:\Lead Generator`):

```
node --test "extension/tests/*.test.mjs"
```

Or from inside the `extension/` folder:

```
cd extension
node --test "tests/*.test.mjs"
```

Requires Node 21+ (verified on Node 24). A passing run ends with:

```
ℹ tests 122
ℹ pass 122
ℹ fail 0
```

### Note on the invocation

A bare directory argument (`node --test tests/`) does **not** work on this Node
build — it tries to load `tests` as a single module rather than scanning it. The
quoted glob above is the reliable, cross-shell command. Test files are named
`*.test.mjs` so they also match the runner's default discovery patterns.

## Layout

- `_stubs.mjs` — shared test doubles (not a test file): a minimal DOM
  (`document`/element nodes with `append`/`replaceChildren`/`addEventListener`/
  `classList`/`value`/`checked`/`textContent`/`hidden`/`children`/`focus`/…), an
  in-memory `chrome.storage.local`, `fetch`/`Response` helpers, a controllable
  fake timer for the poller, and `URL.createObjectURL` stubs. It installs the
  browser globals (`document`, `chrome`) on import, so every test file imports it
  first.
- `client.test.mjs` — `ApiClient`: the `expand` request contract (sent only when
  false), `expand`→`query.expand` mapping (incl. the missing→`true` default), lead
  shape mapping, and `ApiError` from the error envelope / network failures.
- `state.test.mjs` — `ui/state.js`: store transitions, subscribe/unsubscribe,
  `isTerminalStatus`.
- `poller.test.mjs` — `ui/poller.js`: happy path to terminal, transient-error
  capped backoff + recovery, 404→gone, `stop()` halting — all via the injectable
  timer.
- `form.test.mjs` — `ui/form.js`: the single Location field, the this-location-only
  checkbox driving `request.expand=false` (expand omitted by default), the country
  filter forwarded to both location lookups, validation, `reset()`, `fill()`.
- `status.test.mjs` — `ui/status.js`: badge, live count, the expanding-search tag,
  and the expansion-aware PARTIAL summary vs the this-location-only wording.
- `results.test.mjs` — `ui/results.js` + `ui/export.js`: lead cards and the XLSX
  download anchor.
- `auth.test.mjs`, `login.test.mjs`, `locked.test.mjs` — the sign-in gate and the
  subscription renew-lock screen (Milestone 6).
- `pagination.test.mjs` — `scraping/pagination.js`: every stop condition (end
  sentinel, cycle, no-progress, step cap, time cap, cannot-advance), the
  load-more→scroll fallback, and loud failure on a malformed plan or limits. Driven
  by a fake controller, so no browser is involved.
- `scrape-engine.test.mjs` — `scraping/engine.js`: the decisions one task makes —
  blocked vs empty vs done, stopping at the requested count, not delivering the same
  card twice, refusing an unknown contract version, and closing the tab on every
  path. `chrome.tabs`, `chrome.scripting` and the HTML parser are injected, the last
  because `DOMParser` does not exist in Node.
- `scrape-worker.test.mjs` — `scraping/worker.js`: the poll/deliver/complete
  protocol, batching, 409 ending the loop for good, and an outcome always being
  reported even when the scrape or the delivery failed.
- `disclosure.test.mjs` — `ui/disclosure.js` + `core/consent.js`: asserts *what the
  screen says* (what is collected, and that the scrape runs in the user's own
  signed-in session), that consent needs an explicit tick, and that bumping the
  disclosure version re-prompts. These are Chrome Web Store policy obligations, so
  the tests are written against the wording, not the markup.
- `sidepanel.test.mjs` — the composition root actually boots, against a document
  built from the **real `sidepanel.html`**. Renaming an id on either side fails this
  test; in a browser it would instead be a blank panel and a console error.

### Parser parity lives on the Python side

`extension/scraping/parser.js` has no test here. It is exercised by
`backend/tests/integration/test_client_parser_parity.py`, which runs **this exact
file** inside real Chromium against the same saved fixtures as the server's parser
and compares them record for record. A Node DOM library would test agreement with
that library's CSS engine rather than the one that actually runs, and would mean
adding npm to an extension that deliberately has no dependencies.
