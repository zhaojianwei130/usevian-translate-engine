import { send, tenantBase, type Env } from "./env.ts";
import { validate } from "./schema.ts";
import { hex } from "./transfer.ts";

export type CallbackEvent = "progress" | "done" | "failed";

const encoder = new TextEncoder();

export async function sign(
  token: string,
  timestamp: string,
  path: string,
  body: string,
): Promise<string> {
  // 密钥是令牌这 64 个字符本身，不解成 32 字节
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(token),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  return hex(await crypto.subtle.sign("HMAC", key, encoder.encode(`${timestamp}.${path}.${body}`)));
}

/** 每次调用都用当前时间重新签名。返回状态码，连不上时抛错。 */
export async function callback(
  env: Env,
  to: { tenant_id: string; token: string },
  event: CallbackEvent,
  payload: unknown,
  deadline = Infinity,
): Promise<number> {
  if (validate(event, payload)) throw new Error("回调不合契约");
  const url = `${tenantBase(env, to.tenant_id)}/${event}`;
  const body = JSON.stringify(payload);
  const timestamp = String(Date.now());
  const signature = await sign(to.token, timestamp, new URL(url).pathname, body);
  const remaining = deadline - Date.now();
  if (remaining <= 0) throw new Error("作业超过时限");
  const response = await send(url, env, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-translate-timestamp": timestamp,
      "x-translate-signature": signature,
    },
    body,
    // 进度只是顺带报告，不能为它停太久
    signal: AbortSignal.timeout(event === "progress" ? Math.min(remaining, 5_000) : 30_000),
  });
  await response.body?.cancel();
  return response.status;
}
