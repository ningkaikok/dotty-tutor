import type { operations } from "../types/generated/api";

export const DEMO_LEARNER_ID = "local-demo";

const API_ORIGIN = (import.meta.env.VITE_API_ORIGIN ?? "").replace(/\/$/, "");

export function installApiOrigin(): void {
  if (!API_ORIGIN || typeof window === "undefined") return;
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (input, init) =>
    nativeFetch(typeof input === "string" && input.startsWith("/api/") ? `${API_ORIGIN}${input}` : input, init);
}

export function apiResourceUrl(path: string): string {
  return path.startsWith("/api/") ? `${API_ORIGIN}${path}` : path;
}

export class ApiRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiRequestError";
  }
}

export type JsonRequest<Operation extends keyof operations> =
  operations[Operation] extends { requestBody: { content: { "application/json": infer Body } } } ? Body : never;

export type JsonResponse<
  Operation extends keyof operations,
  Status extends keyof (operations[Operation] extends { responses: infer Responses } ? Responses : never),
> = operations[Operation] extends { responses: infer Responses }
  ? Status extends keyof Responses
    ? Responses[Status] extends { content: { "application/json": infer Body } } ? Body : never
    : never
  : never;

export type GeneratedSuccess<Operation extends keyof operations> =
  operations[Operation] extends { responses: infer Responses }
    ? Responses extends { 200: { content: { "application/json": infer Payload } } } ? Payload : never
    : never;

export async function parse<T>(response: Response): Promise<T> {
  const data = (await response.json().catch(() => null)) as (T & {
    detail?: string | { message?: string; code?: string };
    message?: string;
  }) | null;
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    throw new ApiRequestError(data?.message || message || `请求失败：${response.status}`, response.status);
  }
  if (!data) throw new Error("后端返回了无法解析的数据");
  return data;
}

export const enc = encodeURIComponent;

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const query = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") query.set(k, String(v));
  }
  return query.size ? `?${query}` : "";
}

export const apiGet = <T>(url: string, signal?: AbortSignal): Promise<T> =>
  fetch(url, { cache: "no-store", signal }).then((r) => parse<T>(r));

export const apiSend = <T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  url: string,
  body?: unknown,
  headers?: Record<string, string>,
  signal?: AbortSignal,
): Promise<T> =>
  fetch(url, {
    method,
    signal,
    ...(body !== undefined
      ? { headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) }
      : headers ? { headers } : {}),
  }).then((r) => parse<T>(r));
