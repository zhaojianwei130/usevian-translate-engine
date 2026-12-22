export interface Env {
  /** 领取作业用的密钥，用 wrangler secret 写入 */
  ENGINE_KEY: string;
  ENVIRONMENT: string;
  /** 系统的公网源。领取和回调只发往这里 */
  SYSTEM_ORIGIN: string;
  /** "true" 时允许本机的 http 地址，只在 ENVIRONMENT 为 dev 时有效 */
  ALLOW_LOCAL_HTTP?: string;
  MAX_CONCURRENT: string;
  INSTANCE_TYPE: string;
  SLOTS: DurableObjectNamespace;
  JOBS: Queue;
}

// 同时看两个变量：预发和生产误设了开关，也不能放行明文地址
export function localHttp(env: Env): boolean {
  return env.ENVIRONMENT === "dev" && env.ALLOW_LOCAL_HTTP === "true";
}

function allowed(address: string, env: Env): boolean {
  const url = URL.parse(address);
  if (url?.protocol === "https:") return true;
  return (
    localHttp(env) &&
    url?.protocol === "http:" &&
    (url.hostname === "127.0.0.1" || url.hostname === "localhost")
  );
}

/** 所有出网请求都从这里走。错误说明不带地址，因为地址里有签名。 */
export async function send(address: string, env: Env, init: RequestInit): Promise<Response> {
  if (!allowed(address, env)) throw new Error("地址不允许");
  return fetch(address, { ...init, redirect: "manual" });
}

export function tenantBase(env: Env, tenantId: string): string {
  return `${new URL(env.SYSTEM_ORIGIN).origin}/internal/engine/t/${tenantId}`;
}

/** 契约只认 https。本地开发时把本机的 http 地址写成 https 再校验。 */
export function contractForm<T>(job: T, env: Env): T {
  if (!localHttp(env)) return job;
  const text = JSON.stringify(job).replace(
    /"http:\/\/(?=(?:127\.0\.0\.1|localhost)[:/])/g,
    '"https://',
  );
  return JSON.parse(text) as T;
}

/** 日志只有这几项。不要加入异常对象、地址或响应内容，里面可能有签名、令牌或原文。 */
export function log(
  level: "info" | "error",
  entry: { job_id?: string; stage: string; code: string; ms?: number; count?: number },
): void {
  console[level](JSON.stringify(entry));
}
