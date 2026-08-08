// Minimal MV3 background service worker.
//
// Its ONLY responsibility (Step 6 design decision D3) is to make a click on the
// toolbar action icon open the side panel. It runs no poll loop, holds no job
// state, and contains no business logic -- all of that lives in the panel, alive
// only while the panel is open. Keeping the worker this small means there is no
// service-worker lifecycle (idle eviction, restart) to reason about.

// `openPanelOnActionClick` tells Chrome to toggle the side panel when the user
// clicks the toolbar icon, instead of opening a popup. This is the single,
// deliberate use of the service worker.
chrome.sidePanel
  .setPanelBehavior({ openPanelOnActionClick: true })
  .catch((error) => {
    // There is no UI here to show; log so the failure is visible in the worker's
    // console (chrome://extensions -> service worker -> Inspect).
    console.error("[lead-generator] Failed to set side panel behavior:", error);
  });
