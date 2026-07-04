// Dashboard configuration.
//
// apiBase = "" means same-origin: correct when this dashboard is served by
// the FastAPI app itself, INCLUDING through a GitHub Codespaces forwarded
// URL (e.g. https://<codespace>-8000.app.github.dev) — relative requests
// follow the forwarded origin automatically, so you normally do NOT need to
// change this. Only set an absolute URL (never "localhost" when opening
// from a phone!) if you host the frontend somewhere else, e.g.:
//   apiBase: "https://mycodespace-8000.app.github.dev"
window.JOURNAL_CONFIG = {
  apiBase: "",
  pollSeconds: 15,
};
