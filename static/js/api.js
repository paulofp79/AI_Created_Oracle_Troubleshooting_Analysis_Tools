// Calls to the server. Errors are thrown with the server's own sentence.
export const session = { user: null, role: null, version: "", tls: false, setup: false };
export const isAdmin = () => session.role === "admin";
let onLogout = () => {};
export const whenLoggedOut = (fn) => { onLogout = fn; };

const csrf = () => document.cookie.split("; ").find((c) => c.startsWith("exatk_csrf="))?.slice(11) ?? "";

export class ApiError extends Error {
  constructor(message, status, errors) { super(message); this.status = status; this.errors = errors || {}; }
}

export function query(params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) if (v !== undefined && v !== null && v !== "" && v !== false) q.set(k, v);
  const s = q.toString();
  return s ? `?${s}` : "";
}

async function call(method, path, body, signal) {
  let r;
  try {
    r = await fetch(path, { method, signal, credentials: "same-origin",
      headers: { ...(body !== undefined ? { "Content-Type": "application/json" } : {}), ...(method !== "GET" ? { "X-CSRF-Token": csrf() } : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new ApiError("The server cannot be reached. Is it still running?", 0);
  }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && !path.startsWith("/api/auth/")) onLogout();
  if (!r.ok) throw new ApiError(data.error || `The server answered ${r.status}.`, r.status, data.errors);
  return data;
}
export const get = (path, params, signal) => call("GET", path + query(params), undefined, signal);
export const post = (path, body = {}) => call("POST", path, body);
export const put = (path, body) => call("PUT", path, body);
export const patch = (path, body) => call("PATCH", path, body);
export const del = (path) => call("DELETE", path);

// XMLHttpRequest, because fetch cannot report upload progress.
export function upload(caseId, file, name, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", `/api/cases/${caseId}/files${query({ name })}`);
    x.setRequestHeader("X-CSRF-Token", csrf());
    x.setRequestHeader("Content-Type", "application/octet-stream");
    x.upload.onprogress = (e) => onProgress?.(e.loaded, e.total);
    x.onerror = () => reject(new ApiError("The upload was interrupted.", 0));
    x.onload = () => {
      let data = {};
      try { data = JSON.parse(x.responseText); } catch { /* not JSON */ }
      if (x.status === 401) onLogout();
      if (x.status >= 200 && x.status < 300) resolve(data);
      else reject(new ApiError(data.error || `The server answered ${x.status}.`, x.status));
    };
    x.send(file);
  });
}
