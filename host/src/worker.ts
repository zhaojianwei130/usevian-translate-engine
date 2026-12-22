import { log, type Env } from "./env.ts";
import { validate } from "./schema.ts";
import type { Dispatch, Outcome } from "./slot.ts";

export { EngineSlot } from "./slot.ts";

const retrySeconds = 30;
// 平台最多重试 100 次，之后会丢弃消息。快到时换一条新消息继续排队
const maxAttempts = 90;

/** 逐个询问，直到有一个空着的接下。空闲的那个会自己去领取作业。 */
async function offer(env: Env, message: Dispatch): Promise<Outcome> {
  const slots = Number(env.MAX_CONCURRENT);
  if (!Number.isSafeInteger(slots) || slots < 1) {
    log("error", { stage: "queue", code: "bad_max_concurrent" });
    return "retry";
  }
  for (let i = 0; i < slots; i++) {
    const slot = env.SLOTS.get(env.SLOTS.idFromName(`slot-${i}`));
    const response = await slot.fetch("https://slot.internal/", {
      method: "POST",
      body: JSON.stringify(message),
    });
    const { outcome } = await response.json<{ outcome: Outcome }>();
    if (outcome !== "busy") return outcome;
  }
  return "busy";
}

async function putBack(env: Env, message: Message): Promise<void> {
  if (message.attempts >= maxAttempts) {
    try {
      await env.JOBS.send(message.body, { delaySeconds: retrySeconds });
      message.ack();
      return;
    } catch {
      // 没放进去就照常重试，剩下的次数还够再试几次
    }
  }
  message.retry({ delaySeconds: retrySeconds });
}

export default {
  async queue(batch: MessageBatch, env: Env): Promise<void> {
    let invalid = 0;
    for (const message of batch.messages) {
      if (validate("dispatch", message.body)) {
        invalid += 1;
        message.ack();
        continue;
      }
      const outcome = await offer(env, message.body as Dispatch).catch((): Outcome => {
        // 对象可能已经领到了。再问一次会得到「已接下」或 409，不会做两遍
        log("error", { stage: "queue", code: "slot_unreachable" });
        return "retry";
      });
      if (outcome === "accepted" || outcome === "discard") message.ack();
      else await putBack(env, message);
    }
    if (invalid) log("error", { stage: "queue", code: "invalid_message", count: invalid });
  },
} satisfies ExportedHandler<Env>;
