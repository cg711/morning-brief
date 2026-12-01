// Remembers which section windows (details.win[data-fold]) the user folded. A stored choice always wins over what
// the server rendered (including the "attention" auto-open); with no stored choice the rendered state stands.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.MBFold = api;
})(typeof self !== "undefined" ? self : this, function () {
  const storageKey = (key) => "fold:" + key;

  function read(storage, key) {
    try {
      const value = storage.getItem(storageKey(key));
      return value === "open" || value === "closed" ? value : null;
    } catch (e) {
      return null;
    }
  }

  function write(storage, key, open) {
    try {
      storage.setItem(storageKey(key), open ? "open" : "closed");
    } catch (e) { /* storage unavailable: the page still works with the defaults */ }
  }

  function decide(stored, renderedOpen) {
    if (stored === "open") return true;
    if (stored === "closed") return false;
    return !!renderedOpen;
  }

  // Apply stored choices under `root`. Only user clicks are ever saved (see init), never programmatic changes or the
  // toggle events a freshly inserted <details open> fires, so a swap can't overwrite the user's choice.
  function applyAll(root, storage) {
    for (const el of root.querySelectorAll("details.win[data-fold]")) {
      const next = decide(storage ? read(storage, el.dataset.fold) : null, el.open);
      if (next !== el.open) el.open = next;
    }
  }

  // A click on a window's title bar is about to flip it: remember the state it is about to have.
  function onSummaryClick(storage, details) {
    if (storage && details && details.dataset && details.dataset.fold) write(storage, details.dataset.fold, !details.open);
  }

  // Open the window inside the element with this id (nav links to a folded section).
  function openTarget(root, id) {
    const target = root.getElementById ? root.getElementById(id) : null;
    if (!target) return false;
    const win = target.matches && target.matches("details.win") ? target : target.querySelector("details.win");
    if (win) win.open = true;
    return true;
  }

  function init(doc, getStorage) {
    const storage = () => { try { return getStorage(); } catch (e) { return null; } };
    const run = () => applyAll(doc, storage());
    doc.addEventListener("DOMContentLoaded", run);
    doc.addEventListener("htmx:afterSettle", run);
    doc.addEventListener("click", (event) => {
      const summary = event.target.closest && event.target.closest("details.win[data-fold] > summary");
      if (summary) onSummaryClick(storage(), summary.parentElement);
      const link = event.target.closest && event.target.closest(".topnav a[href^='#']");
      if (link) openTarget(doc, link.getAttribute("href").slice(1));
    });
  }

  return { storageKey, read, write, decide, applyAll, onSummaryClick, openTarget, init };
});

if (typeof window !== "undefined" && typeof document !== "undefined") {
  window.MBFold.init(document, () => window.localStorage);
}
