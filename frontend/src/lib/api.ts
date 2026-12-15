/**
 * API client. All requests go to the S.A.M. backend under /api (same origin, cookie session).
 * State-changing requests carry the per-session CSRF token obtained from GET /api/auth/me.
 * The frontend never talks to infrastructure APIs.
 */
import { toQuery } from "./utils";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

let csrfToken = "";
export function setCsrfToken(t: string) {
  csrfToken = t;
}
export function getCsrfToken() {
  return csrfToken;
}

type Listener = () => void;
const unauthListeners = new Set<Listener>();
export function onUnauthenticated(fn: Listener) {
  unauthListeners.add(fn);
  return () => void unauthListeners.delete(fn);
}

function messageFrom(detail: unknown, status: number): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => (typeof d === "string" ? d : `${(d?.loc ?? []).slice(-1)[0] ?? ""}: ${d?.msg ?? JSON.stringify(d)}`)).join("; ");
  }
  if (status === 403) return "You do not have permission to do this.";
  if (status >= 500) return "The server could not complete the request.";
  return `Request failed (${status})`;
}

export async function request<T = any>(method: string, path: string, opts: { params?: Record<string, unknown>; body?: unknown; raw?: boolean } = {}): Promise<T> {
  const url = `/api${path}${opts.params ? toQuery(opts.params) : ""}`;
  const headers: Record<string, string> = { Accept: "application/json" };
  const form = typeof FormData !== "undefined" && opts.body instanceof FormData;  // the browser sets the multipart boundary itself
  if (opts.body !== undefined && !form) headers["Content-Type"] = "application/json";
  if (!["GET", "HEAD"].includes(method) && csrfToken) headers["X-CSRF-Token"] = csrfToken;
  let resp: Response;
  try {
    resp = await fetch(url, { method, headers, credentials: "same-origin", body: opts.body === undefined ? undefined : form ? (opts.body as FormData) : JSON.stringify(opts.body) });
  } catch {
    throw new ApiError(0, "Cannot reach the S.A.M. server. Check your network connection.");
  }
  if (resp.status === 401) {
    if (!path.startsWith("/auth/me")) unauthListeners.forEach((fn) => fn());
    throw new ApiError(401, "Your session has expired. Please sign in again.");
  }
  if (!resp.ok) {
    let detail: unknown;
    try {
      detail = (await resp.json())?.detail;
    } catch {
      detail = undefined;
    }
    throw new ApiError(resp.status, messageFrom(detail, resp.status), detail);
  }
  if (opts.raw) return resp as unknown as T;
  if (resp.status === 204) return undefined as T;
  const ct = resp.headers.get("content-type") ?? "";
  return (ct.includes("json") ? resp.json() : resp.text()) as Promise<T>;
}

export const api = {
  get: <T = any>(path: string, params?: Record<string, unknown>) => request<T>("GET", path, { params }),
  post: <T = any>(path: string, body?: unknown) => request<T>("POST", path, { body: body ?? {} }),
  put: <T = any>(path: string, body?: unknown) => request<T>("PUT", path, { body: body ?? {} }),
  patch: <T = any>(path: string, body?: unknown) => request<T>("PATCH", path, { body: body ?? {} }),
  del: <T = any>(path: string) => request<T>("DELETE", path),
  /** Send a file (multipart form). */
  upload: <T = any>(path: string, file: File, fields: Record<string, string> = {}) => {
    const body = new FormData();
    body.append("file", file, file.name);
    for (const [k, v] of Object.entries(fields)) body.append(k, v);
    return request<T>("POST", path, { body });
  },
};

/** Download a server-generated file (CSV/PDF) through the authenticated session. */
export async function download(path: string, params: Record<string, unknown>, fallbackName: string) {
  const resp = await request<Response>("GET", path, { params, raw: true });
  const blob = await resp.blob();
  const cd = resp.headers.get("content-disposition") ?? "";
  const name = /filename="?([^";]+)"?/.exec(cd)?.[1] ?? fallbackName;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
