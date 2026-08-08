// The settings view: edit and persist the backend URL.
//
// A collapsible section in the panel. It shows the URL currently in effect, lets
// the user change it, validates on save (via core/config), and on success asks the
// caller to re-check health so the header dot reflects the new target immediately.

import {
  CONFIG,
  getBackendBaseUrl,
  hostPermissionFor,
  needsHostPermission,
  parseBackendBaseUrl,
  setBackendBaseUrl,
} from "../core/config.js";
import { createLogger } from "../core/log.js";

const log = createLogger("ui.settings");

/**
 * Ask Chrome for access to one backend origin, if it is not already granted.
 *
 * The manifest declares no remote hosts at install time; this requests the single
 * origin the user just typed. Chrome shows its own prompt, and it will only do so
 * during a user gesture — which the Save click is, so this must be called
 * synchronously enough from that click to still count as one.
 *
 * @param {string} baseUrl a value already validated by `parseBackendBaseUrl`
 * @param {object} [permissions] chrome.permissions, injectable for tests
 * @returns {Promise<boolean>} whether the extension may now reach it
 */
async function ensureHostAccess(baseUrl, permissions = globalThis.chrome?.permissions) {
  if (!needsHostPermission(baseUrl)) {
    return true; // local addresses are declared in the manifest
  }
  if (!permissions) {
    // No permissions API (a test harness, or a very old Chrome). Saving anyway
    // would look like success and then fail at fetch time with an opaque network
    // error, so say plainly that access could not be arranged.
    return false;
  }
  const origins = [hostPermissionFor(baseUrl)];
  if (await permissions.contains({ origins })) {
    return true;
  }
  return await permissions.request({ origins });
}

/**
 * Wire the settings section.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.section   the container (toggled hidden/visible)
 * @param {HTMLInputElement} deps.input
 * @param {HTMLButtonElement} deps.saveButton
 * @param {HTMLElement} deps.message    inline validation / confirmation line
 * @param {() => Promise<unknown>} deps.onSaved  called after a successful save
 * @param {object} [deps.permissions] chrome.permissions, injectable for tests
 * @returns {{ open: () => Promise<void>, close: () => void, toggle: () => Promise<void>, isOpen: () => boolean }}
 */
export function createSettings({
  section,
  input,
  saveButton,
  message,
  onSaved,
  permissions = globalThis.chrome?.permissions,
}) {
  /**
   * @param {string} text
   * @param {"ok" | "error" | ""} tone
   */
  const setMessage = (text, tone) => {
    message.textContent = text;
    message.className = tone ? `settings-message settings-message--${tone}` : "settings-message";
  };

  const loadCurrent = async () => {
    input.value = await getBackendBaseUrl();
    input.placeholder = CONFIG.defaultBackendBaseUrl;
    setMessage("", "");
  };

  const save = async () => {
    saveButton.disabled = true;
    try {
      // Validated before saving, and permission obtained before saving, so a URL
      // the panel cannot actually reach is never left sitting in storage looking
      // like it worked.
      const parsed = parseBackendBaseUrl(input.value);
      if (!parsed.ok) {
        setMessage(parsed.error, "error");
        log.debug("rejected url:", parsed.error);
        return;
      }

      if (!(await ensureHostAccess(parsed.value, permissions))) {
        setMessage(
          `Chrome did not grant access to ${parsed.value}. The backend URL was not changed.`,
          "error"
        );
        log.info("host permission refused for", parsed.value);
        return;
      }

      const result = await setBackendBaseUrl(parsed.value);
      if (!result.ok) {
        setMessage(result.error, "error");
        return;
      }
      input.value = result.value;
      setMessage(`Saved. Backend set to ${result.value}`, "ok");
      log.info("backend url saved:", result.value);
      await onSaved();
    } finally {
      saveButton.disabled = false;
    }
  };

  saveButton.addEventListener("click", () => {
    void save();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      void save();
    }
  });

  const open = async () => {
    await loadCurrent();
    section.hidden = false;
  };
  const close = () => {
    section.hidden = true;
  };
  const isOpen = () => !section.hidden;
  const toggle = async () => {
    if (isOpen()) {
      close();
    } else {
      await open();
    }
  };

  return { open, close, toggle, isOpen };
}
