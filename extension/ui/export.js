// Workbook download.
//
// The backend renders the leads to an XLSX workbook (phone/pincode kept as text so
// Excel does not mangle them); this fetches it through the ApiClient as a Blob and
// saves it via a synthetic anchor + object URL. No `downloads` permission needed;
// the filename mirrors the backend's.

import { createLogger } from "../core/log.js";

const log = createLogger("ui.export");

/** @typedef {import("../api/client.js").ApiClient} ApiClient */

/**
 * Fetch a job's leads as an .xlsx workbook and trigger a browser download. Throws
 * an ApiError on failure (the caller shows it); resolves once the download starts.
 *
 * @param {ApiClient} client
 * @param {string} jobId
 * @returns {Promise<void>}
 */
export async function downloadXlsx(client, jobId) {
  const blob = await client.exportXlsx(jobId);
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `search-${jobId}.xlsx`;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    log.info("workbook downloaded for", jobId);
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}
