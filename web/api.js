// Talks to the BI Operations Agent API on the same origin.
// The session token lives in sessionStorage, so closing the tab signs out.

const TOKEN_KEY = "bia.token";
const WORKSPACE_KEY = "bia.workspace";

export const session = {
  get token() { return sessionStorage.getItem(TOKEN_KEY); },
  set token(value) { value ? sessionStorage.setItem(TOKEN_KEY, value) : sessionStorage.removeItem(TOKEN_KEY); },
  get workspace() { return sessionStorage.getItem(WORKSPACE_KEY); },
  set workspace(value) { value ? sessionStorage.setItem(WORKSPACE_KEY, value) : sessionStorage.removeItem(WORKSPACE_KEY); },
  clear() { sessionStorage.removeItem(TOKEN_KEY); sessionStorage.removeItem(WORKSPACE_KEY); },
};

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function detailText(body, status) {
  if (body && typeof body.detail === "string") return body.detail;
  if (body && Array.isArray(body.detail)) {
    return body.detail.map((d) => d.msg || "Invalid value").join("; ");
  }
  return `Something went wrong (${status}).`;
}

export async function api(method, path, { json, body, headers, workspace } = {}) {
  const h = { ...(headers || {}) };
  if (session.token) h.Authorization = `Bearer ${session.token}`;
  if (workspace) h["X-Workspace-Id"] = workspace;
  let payload = body;
  if (json !== undefined) {
    h["Content-Type"] = "application/json";
    payload = JSON.stringify(json);
  }
  let res;
  try {
    res = await fetch(path, { method, headers: h, body: payload, credentials: "omit" });
  } catch {
    throw new ApiError(0, "Can't reach the server. Check your connection and try again.");
  }
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    if (res.status === 401 && session.token) {
      session.clear();
      window.location.hash = "#/signin";
    }
    throw new ApiError(res.status, detailText(data, res.status));
  }
  return data;
}

// Save a file the server sends (exports, activity CSV) without putting the token in a link.
export async function download(path, filename) {
  const res = await fetch(path, { headers: session.token ? { Authorization: `Bearer ${session.token}` } : {}, credentials: "omit" });
  if (!res.ok) {
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    throw new ApiError(res.status, detailText(data, res.status));
  }
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url; a.download = filename;
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
