export type FetchResult<T> =
  | { kind: "ok"; data: T }
  | { kind: "not_modified"; data?: T }
  | { kind: "aborted" }
  | { kind: "error"; status: number; reason: string; message: string };

interface CacheEntry {
  etag: string;
  data: unknown;
}

/**
 * ETag/304-aware read-only JSON fetcher with AbortSignal support.
 * - Caches { etag, data } per URL so switching A -> B -> A with a 304 restores
 *   A's cached payload instead of leaving B's data on screen (TL M-1).
 * - Evicts cached ETag on error so subsequent retries fetch a fresh payload.
 * - Re-checks signal.aborted after every await (fetch and JSON parse) so a slow
 *   aborted response can never overwrite fresher state (TL m-1 / QA m-2).
 * - Guards response.json() on 200 responses against non-JSON proxy pages (QA n-1).
 */
export class EtagJsonClient {
  private readonly cache = new Map<string, CacheEntry>();
  private readonly fetchImpl: typeof fetch;

  constructor(fetchImpl: typeof fetch = window.fetch.bind(window)) {
    this.fetchImpl = fetchImpl;
  }

  clearCache(url?: string): void {
    if (url) {
      this.cache.delete(url);
    } else {
      this.cache.clear();
    }
  }

  async get<T>(url: string, signal?: AbortSignal): Promise<FetchResult<T>> {
    if (signal?.aborted) {
      return { kind: "aborted" };
    }

    const headers: Record<string, string> = {
      Accept: "application/json",
    };
    const cached = this.cache.get(url);
    if (cached?.etag) {
      headers["If-None-Match"] = cached.etag;
    }

    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        method: "GET",
        headers,
        credentials: "same-origin",
        signal,
      });
    } catch (err) {
      if ((err instanceof DOMException && err.name === "AbortError") || signal?.aborted) {
        return { kind: "aborted" };
      }
      this.cache.delete(url);
      return {
        kind: "error",
        status: 0,
        reason: "network_error",
        message: err instanceof Error ? err.message : "Network request failed.",
      };
    }

    if (signal?.aborted) {
      return { kind: "aborted" };
    }

    if (response.status === 304) {
      const etag = response.headers.get("ETag");
      if (etag && cached) {
        this.cache.set(url, { etag, data: cached.data });
      }
      return cached ? { kind: "not_modified", data: cached.data as T } : { kind: "not_modified" };
    }

    if (!response.ok) {
      this.cache.delete(url);
      let message = `Request failed with HTTP ${response.status}.`;
      let reason = response.status === 503 ? "service_unavailable" : "http_error";
      try {
        const body = (await response.json()) as { error?: string; reason?: string };
        if (signal?.aborted) {
          return { kind: "aborted" };
        }
        if (typeof body.error === "string" && body.error) message = body.error;
        if (typeof body.reason === "string" && body.reason) reason = body.reason;
      } catch {
        if (signal?.aborted) {
          return { kind: "aborted" };
        }
      }
      return { kind: "error", status: response.status, reason, message };
    }

    let data: T;
    try {
      data = (await response.json()) as T;
    } catch {
      if (signal?.aborted) {
        return { kind: "aborted" };
      }
      this.cache.delete(url);
      return {
        kind: "error",
        status: response.status,
        reason: "invalid_json",
        message: "Server returned a non-JSON response.",
      };
    }

    if (signal?.aborted) {
      return { kind: "aborted" };
    }

    const etag = response.headers.get("ETag");
    if (etag) {
      this.cache.set(url, { etag, data });
    } else {
      this.cache.delete(url);
    }
    return { kind: "ok", data };
  }
}

export function buildQueryUrl(
  base: string,
  params: Record<string, string | number | boolean | null | undefined>,
): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === "") continue;
    qs.set(k, String(v));
  }
  const encoded = qs.toString();
  return encoded ? `${base}?${encoded}` : base;
}
