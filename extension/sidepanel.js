// Composition root for the side panel.
//
// The only module that touches both the DOM and the module graph: it resolves the
// elements, builds the ApiClient, and wires the health indicator, settings view,
// search form, view-state machine, live poller, and status view together. Module
// 6.5 adds the results table + CSV export into the same terminal transition.

import { CONFIG, STORAGE_KEYS, getBackendBaseUrl } from "./core/config.js";
import { createLogger, setLogLevel } from "./core/log.js";
import { getValue, removeValue, setValue } from "./core/storage.js";
import { clearAuthToken, getAuthToken, setAuthToken } from "./core/auth.js";
import { grantScrapeConsent, hasScrapeConsent } from "./core/consent.js";
import { ApiClient } from "./api/client.js";
import { createHealthIndicator } from "./ui/health.js";
import { createSettings } from "./ui/settings.js";
import { createLoginView } from "./ui/login.js";
import { createLockedView } from "./ui/locked.js";
import { createDisclosureView } from "./ui/disclosure.js";
import { createSearchForm } from "./ui/form.js";
import { ViewState, createViewStateStore } from "./ui/state.js";
import { createPoller } from "./ui/poller.js";
import { createStatusView } from "./ui/status.js";
import { createResultsView } from "./ui/results.js";
import { downloadXlsx } from "./ui/export.js";
import { createScrapeWorker } from "./scraping/worker.js";

setLogLevel(CONFIG.logLevel);
const log = createLogger("panel");

/**
 * Look up an element by id, failing loudly if the markup and code drift apart.
 * @template {HTMLElement} T
 * @param {string} id
 * @returns {T}
 */
function el(id) {
  const node = document.getElementById(id);
  if (node === null) {
    throw new Error(`Missing required element #${id}`);
  }
  return /** @type {T} */ (node);
}

function main() {
  const dom = {
    healthDot: el("health-dot"),
    healthLabel: el("health-label"),
    settingsToggle: /** @type {HTMLButtonElement} */ (el("settings-toggle")),
    settingsRegion: el("settings-region"),
    backendUrlInput: /** @type {HTMLInputElement} */ (el("backend-url")),
    backendUrlSave: /** @type {HTMLButtonElement} */ (el("backend-url-save")),
    settingsMessage: el("settings-message"),
    connectionRegion: el("connection-region"),
    connectionRetry: /** @type {HTMLButtonElement} */ (el("connection-retry")),
    connectionSettings: /** @type {HTMLButtonElement} */ (el("connection-settings")),
    loginRegion: el("login-region"),
    lockedRegion: el("locked-region"),
    disclosureRegion: el("disclosure-region"),
    logoutButton: /** @type {HTMLButtonElement} */ (el("logout-button")),
    searchRegion: el("search-region"),
    statusRegion: el("status-region"),
    resultsRegion: el("results-region"),
    readyHint: el("ready-hint"),
  };

  // The client resolves the base URL and bearer token fresh per call, so saving a
  // new URL in settings, or signing in/out, is picked up on the very next request
  // with no rewiring. A 401 drops the panel to the login screen.
  const client = new ApiClient(getBackendBaseUrl, {
    tokenProvider: getAuthToken,
    onUnauthorized: () => void handleUnauthorized(),
    onSubscriptionRequired: (error) => enterLocked(error),
  });
  const store = createViewStateStore(ViewState.IDLE);

  // Gate mode: "login" until signed in, "app" once verified, "locked" when signed
  // in but not subscribed (402). `applyState` and the health callback only touch
  // the app UI in "app" mode, so a background probe never un-hides the app behind
  // the login or renew-lock screen.
  let mode = /** @type {"login" | "app" | "locked"} */ ("login");
  let appStarted = false;
  // True only while the login screen is verifying a token, so the global 401 hook
  // stays out of the way and the login view shows its own error.
  let verifying = false;

  /** Whether the last health probe reached the backend. */
  let reachable = false;
  /** Providers are fetched once, the first time the backend is reachable. */
  let providersLoaded = false;
  /** The job currently being polled, and its poller (null when not tracking). */
  let trackingJobId = /** @type {string | null} */ (null);
  let poller = /** @type {import("./ui/poller.js").Poller | null} */ (null);
  // The scrape worker for a client-executed job. Null whenever this browser is
  // not doing anyone's fetching, which is every job in server execution mode.
  let worker = /** @type {ReturnType<typeof createScrapeWorker> | null} */ (null);
  // A search held back until the client-scraping disclosure is accepted.
  let pendingRequest = /** @type {object | null} */ (null);

  const form = createSearchForm({
    container: dom.searchRegion,
    client,
    onSubmit: (request) => void handleSubmit(request),
  });

  const statusView = createStatusView({
    container: dom.statusRegion,
    onCancel: () => void handleCancel(),
    onNewSearch: () => void handleNewSearch(),
  });

  const resultsView = createResultsView({
    container: dom.resultsRegion,
    client,
    onExport: (jobId) => downloadXlsx(client, jobId),
  });

  /**
   * Submit a search: disable the form, POST it, persist the job, enter TRACKING.
   * On failure, show the backend's message and return to IDLE.
   * @param {import("./api/types.js").SearchRequestInput} request
   */
  async function handleSubmit(request) {
    form.setError(null);
    // The disclosure is a precondition, not a notice: a search that would scrape
    // in this browser is held here until the user has read and accepted what that
    // means for their own Google account (conditions C2 and C4).
    if (requestNeedsThisBrowser(request) && !(await hasScrapeConsent())) {
      pendingRequest = request;
      enterDisclosure();
      return;
    }
    store.set(ViewState.SUBMITTING);
    try {
      const accepted = await client.submitSearch(request);
      await setValue(STORAGE_KEYS.activeJobId, accepted.jobId);
      await setValue(STORAGE_KEYS.lastQuery, request);
      log.info("submitted job", accepted.jobId, "status", accepted.status);
      store.set(ViewState.TRACKING, { jobId: accepted.jobId });
    } catch (error) {
      form.setError(error?.message ?? "The search could not be submitted.");
      store.set(ViewState.IDLE);
      if (error?.code === "BACKEND_UNREACHABLE") {
        void health.refresh();
      }
    }
  }

  /** Request cancellation of the tracked job; the poller reflects the result. */
  async function handleCancel() {
    if (!trackingJobId) {
      return;
    }
    statusView.setCancelling();
    try {
      await client.cancelJob(trackingJobId);
      log.info("cancel requested for", trackingJobId);
    } catch (error) {
      // A 409 means it already finished; the poller will show the real state.
      log.warn("cancel failed", error?.code ?? error);
    }
  }

  /** Abandon the finished/observed job and return to a fresh form. */
  async function handleNewSearch() {
    await removeValue(STORAGE_KEYS.activeJobId);
    form.reset();
    store.set(ViewState.IDLE);
    form.focusFirst();
  }

  /**
   * Start polling a job and rendering its status. Replaces any prior poller.
   * @param {string} jobId
   */
  function startTracking(jobId) {
    stopTracking();
    trackingJobId = jobId;
    statusView.showLoading();
    resultsView.clear();
    poller = createPoller({
      client,
      jobId,
      intervalMs: CONFIG.pollIntervalMs,
      backoffMaxMs: CONFIG.pollBackoffMaxMs,
      onTick: (status) => {
        statusView.render(status);
        // Started from the job's own reported providers rather than from what was
        // submitted, so a re-attached job (the panel reopened onto a search
        // already running) starts its worker too -- otherwise that job would wait
        // out its lease with nobody scraping for it.
        maybeStartWorker(status);
      },
      onTerminal: (status) => {
        statusView.render(status);
        stopWorker();
        log.info("job", jobId, "finished:", status.status);
        // Load the leads the job produced (empty for a 0-lead / failed run).
        void resultsView.load(status.jobId, status);
      },
      onGone: () => void handleJobGone(),
      onError: () => statusView.showReconnecting(),
    });
    poller.start();
  }

  /** Tear down the active poller (leaves the rendered status in place). */
  function stopTracking() {
    if (poller) {
      poller.stop();
      poller = null;
    }
    stopWorker();
    trackingJobId = null;
  }

  /**
   * Start scraping for this job here, if it is a job that needs this browser.
   *
   * Idempotent: the poller calls it on every tick, and only the first one that
   * sees a client-executed provider starts anything.
   *
   * @param {import("./api/types.js").SearchStatus} status
   */
  function maybeStartWorker(status) {
    if (worker || !isClientExecuted(status)) {
      return;
    }
    worker = createScrapeWorker({
      client,
      onProgress: (event) => {
        log.debug("scrape", event);
        statusView.setScrapeActivity(describeScrapeProgress(event));
      },
    });
    log.info("scraping for job", status.jobId, "in this browser");
    void worker.serve(status.jobId);
  }

  function stopWorker() {
    if (worker) {
      worker.stop();
      worker = null;
    }
  }

  /** Whether this job expects the browser to do its fetching. */
  function isClientExecuted(status) {
    const providers = status?.query?.providers;
    return Array.isArray(providers) && providers.some(isClientProvider);
  }

  /** Whether a submitted request would scrape in this browser. */
  function requestNeedsThisBrowser(request) {
    return Array.isArray(request?.providers) && request.providers.some(isClientProvider);
  }

  /**
   * A provider whose fetching happens here.
   *
   * Matched by suffix rather than by an exact name so a future client-executed
   * source needs no change in the panel -- the same reason the backend keys its
   * registry on a declared property rather than a hardcoded list.
   */
  function isClientProvider(name) {
    return typeof name === "string" && name.endsWith("_client");
  }

  /** Turn a worker event into one short line for the status card. */
  function describeScrapeProgress(event) {
    if (event.phase === "waiting") return "Waiting for the next area to search…";
    if (event.phase === "found") return `Reading results in this browser — ${event.count} so far`;
    if (event.phase === "scraping") return "Reading results in this browser…";
    if (event.phase === "task_done" && event.outcome === "blocked") {
      return "The map site asked for a check — open the search tab to continue.";
    }
    return null;
  }

  /** The tracked job no longer exists (cleared/expired): drop it and reset. */
  async function handleJobGone() {
    await removeValue(STORAGE_KEYS.activeJobId);
    stopTracking();
    store.set(ViewState.IDLE);
    form.setError("That search is no longer available.");
  }

  /** Paint the regions for the current view state and drive the poller. */
  function applyState() {
    if (mode !== "app") {
      return; // the login screen owns the layout until sign-in
    }
    const state = store.get();
    const tracking = state === ViewState.TRACKING;
    dom.readyHint.hidden = true;
    dom.searchRegion.hidden = tracking;
    dom.statusRegion.hidden = !tracking;
    // The results region is owned here too, and not only by the screens that hide
    // it. The login, renew-lock and disclosure screens each hide it on the way in;
    // if unhiding were left to whichever of them happens to be dismissed, the one
    // that forgot would leave a signed-in user staring at a finished search with no
    // leads and no Export button — which is exactly what happened before this line
    // existed, on every install that had to sign in.
    dom.resultsRegion.hidden = false;
    form.setEnabled(state === ViewState.IDLE && reachable);

    if (tracking) {
      const jobId = String(store.context().jobId ?? "");
      if (jobId && jobId !== trackingJobId) {
        startTracking(jobId);
      }
    } else if (trackingJobId) {
      stopTracking();
      statusView.clear();
      resultsView.clear();
    }
  }

  store.subscribe(applyState);

  /** Fetch the provider list once, when the backend first becomes reachable. */
  async function ensureProviders() {
    if (providersLoaded) {
      return;
    }
    try {
      const providers = await client.listProviders();
      form.setProviders(providers);
      providersLoaded = true;
      log.debug("providers loaded", providers);
    } catch (error) {
      form.setProviders([]);
      log.warn("could not load providers", error);
    }
  }

  const health = createHealthIndicator({
    dot: dom.healthDot,
    label: dom.healthLabel,
    client,
    onChange: (result) => {
      reachable = result.reachable;
      if (mode !== "app") {
        return; // don't paint the app's connection banner behind the login screen
      }
      dom.connectionRegion.hidden = reachable;
      if (reachable) {
        void ensureProviders().then(applyState);
      }
      applyState();
    },
  });

  const settings = createSettings({
    section: dom.settingsRegion,
    input: dom.backendUrlInput,
    saveButton: dom.backendUrlSave,
    message: dom.settingsMessage,
    onSaved: async () => {
      // A new backend may expose different providers; re-fetch on next probe.
      providersLoaded = false;
      await health.refresh();
    },
  });

  dom.settingsToggle.addEventListener("click", () => void settings.toggle());
  dom.connectionRetry.addEventListener("click", () => void health.refresh());
  dom.connectionSettings.addEventListener("click", () => void settings.open());

  // --- Authentication gate ------------------------------------------------
  const loginView = createLoginView({
    container: dom.loginRegion,
    onSubmitToken: (token) => void handleLogin(token),
  });

  const lockedView = createLockedView({
    container: dom.lockedRegion,
    billingUrl: CONFIG.nqdBillingUrl,
    onRetry: () => void boot(),
  });

  dom.logoutButton.addEventListener("click", () => void handleLogout());

  // --- Client-scraping disclosure (Milestone 7, conditions C2 + C4) --------
  const disclosureView = createDisclosureView(dom.disclosureRegion, {
    onAccept: () => void handleDisclosureAccepted(),
    onDecline: () => handleDisclosureDeclined(),
  });
  disclosureView.hide();

  /** Show the disclosure and hide the search form behind it. */
  function enterDisclosure() {
    dom.searchRegion.hidden = true;
    dom.statusRegion.hidden = true;
    dom.resultsRegion.hidden = true;
    disclosureView.show();
  }

  /** Consent given: record it, then run the search that was waiting on it. */
  async function handleDisclosureAccepted() {
    disclosureView.setBusy(true);
    await grantScrapeConsent();
    disclosureView.hide();
    const request = pendingRequest;
    pendingRequest = null;
    log.info("client-scraping disclosure accepted");
    if (request) {
      await handleSubmit(request);
    } else {
      applyState();
    }
  }

  /** Declined: drop the search and go back to the form, saying why. */
  function handleDisclosureDeclined() {
    pendingRequest = null;
    disclosureView.hide();
    store.set(ViewState.IDLE);
    applyState();
    form.setError(
      "This search runs in your browser, so it needs your agreement first. " +
        "You can use the OpenStreetMap provider instead, which runs on the server."
    );
  }

  /** Signed in but not subscribed (402): show the renew-lock screen. */
  function enterLocked(error) {
    mode = "locked";
    stopTracking();
    disclosureView.hide();
    dom.loginRegion.hidden = true;
    dom.lockedRegion.hidden = false;
    dom.searchRegion.hidden = true;
    dom.statusRegion.hidden = true;
    dom.resultsRegion.hidden = true;
    dom.connectionRegion.hidden = true;
    dom.readyHint.hidden = true;
    dom.logoutButton.hidden = false;
    lockedView.setBusy(false);
    lockedView.render(error?.message ?? "An active subscription is required.");
  }

  /** Show the login screen and hide the app. */
  function enterLogin() {
    mode = "login";
    stopTracking();
    dom.loginRegion.hidden = false;
    dom.lockedRegion.hidden = true;
    dom.logoutButton.hidden = true;
    dom.searchRegion.hidden = true;
    dom.statusRegion.hidden = true;
    dom.resultsRegion.hidden = true;
    dom.connectionRegion.hidden = true;
    dom.readyHint.hidden = true;
    loginView.clear();
    loginView.focus();
  }

  /** Enter the app: hide the login screen and run the one-time bring-up. */
  function enterApp() {
    mode = "app";
    dom.loginRegion.hidden = true;
    dom.lockedRegion.hidden = true;
    dom.logoutButton.hidden = false;
    if (!appStarted) {
      appStarted = true;
      void startApp();
    }
    // Unconditional: `startApp` does asynchronous bring-up, so on the very first
    // entry the layout would otherwise stay as the login screen left it until
    // something else happened to repaint.
    applyState();
  }

  /** A 401 anywhere: forget the token and return to the login screen. */
  async function handleUnauthorized() {
    if (verifying) {
      return; // the login flow surfaces its own 401
    }
    log.info("session rejected (401); signing out");
    await clearAuthToken();
    providersLoaded = false;
    appStarted = false;
    enterLogin();
  }

  /**
   * Verify a pasted token against the backend, then enter the app.
   * @param {string} token
   */
  async function handleLogin(token) {
    loginView.setError(null);
    loginView.setBusy(true);
    await setAuthToken(token);
    verifying = true;
    try {
      const providers = await client.listProviders(); // 200 proves the token works
      form.setProviders(providers);
      providersLoaded = true;
      enterApp();
    } catch (error) {
      if (error?.code === "SUBSCRIPTION_REQUIRED") {
        // The token is valid (authenticated) but unsubscribed: keep it; the 402
        // hook already showed the renew-lock screen.
        return;
      }
      await clearAuthToken();
      loginView.setBusy(false);
      loginView.setError(
        error?.code === "UNAUTHENTICATED"
          ? "That token was rejected. Check it and try again."
          : (error?.message ?? "Could not reach the backend. Check the URL in settings."),
      );
    } finally {
      verifying = false;
    }
  }

  /** Sign out: forget the token, reset the form, show the login screen. */
  async function handleLogout() {
    await clearAuthToken();
    await removeValue(STORAGE_KEYS.activeJobId);
    providersLoaded = false;
    appStarted = false;
    form.reset();
    enterLogin();
  }

  /** One-time app bring-up: prefill, re-attach a running job, then probe health. */
  async function startApp() {
    const lastQuery = await getValue(STORAGE_KEYS.lastQuery, null);
    if (lastQuery && typeof lastQuery === "object") {
      form.fill(/** @type {import("./api/types.js").SearchRequestInput} */ (lastQuery));
    }
    const activeJobId = await getValue(STORAGE_KEYS.activeJobId, null);
    if (typeof activeJobId === "string" && activeJobId !== "") {
      log.info("re-attaching to job", activeJobId);
      store.set(ViewState.TRACKING, { jobId: activeJobId });
    } else {
      applyState();
    }
    log.info("panel loaded; backend =", await getBackendBaseUrl());
    await health.refresh();
  }

  /** Decide the initial gate: a working /providers call means we are signed in. */
  async function boot() {
    try {
      const providers = await client.listProviders();
      form.setProviders(providers);
      providersLoaded = true;
      enterApp();
    } catch (error) {
      if (error?.code === "UNAUTHENTICATED") {
        enterLogin(); // the 401 hook also fired; enterLogin is idempotent
      } else if (error?.code === "SUBSCRIPTION_REQUIRED") {
        // The 402 hook already showed the renew-lock screen; nothing more to do.
      } else {
        // Unreachable/other: enter the app and let the connection banner guide the user.
        enterApp();
      }
    }
  }

  void boot();
}

main();
