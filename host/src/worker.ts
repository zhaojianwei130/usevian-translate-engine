import { log, type Env } from "./env.ts";
import { validate } from "./schema.ts";
import type { Dispatch, Outcome } from "./slot.ts";

export { EngineSlot } from "./slot.ts";

const retrySeconds = 30;
// 平台最多重试 100 次，之后会丢弃消息。快到时换一条新消息继续排队
const maxAttempts = 90;

/**
 * 逐个询问，直到有一个空着的接下。空闲的那个会自己去领取作业。
 *
 * 一个对象出错只跳过它，接着问后面的：否则 slot-0 一直坏着，每条消息都会在它这里退回，别的空闲对象永远轮不到。
 * 出错的那个可能已经领到了作业，只是回答没送回来；后面的对象再领会得到 409 而丢弃消息，作业仍由它做，不会做两遍。
 */
async function offer(env: Env, message: Dispatch): Promise<Outcome> {
  const slots = Number(env.MAX_CONCURRENT);
  if (!Number.isSafeInteger(slots) || slots < 1) {
    log("error", { stage: "queue", code: "bad_max_concurrent" });
    return "retry";
  }
  let unreachable = 0;
  for (let i = 0; i < slots; i++) {
    let outcome: Outcome;
    try {
      const slot = env.SLOTS.get(env.SLOTS.idFromName(`slot-${i}`));
      const response = await slot.fetch("https://slot.internal/", {
        method: "POST",
        body: JSON.stringify(message),
      });
      if (!response.ok) {
        await response.body?.cancel();
        unreachable += 1;
        continue;
      }
      ({ outcome } = await response.json<{ outcome: Outcome }>());
      if (!["busy", "accepted", "discard", "retry"].includes(outcome)) {
        unreachable += 1;
        continue;
      }
    } catch {
      unreachable += 1;
      continue;
    }
    if (outcome !== "busy") return noteUnreachable(unreachable, outcome);
  }
  return noteUnreachable(unreachable, unreachable ? "retry" : "busy");
}

/** 后面的对象接下了也要记，否则一个对象长期坏着却没有报警 */
function noteUnreachable(count: number, outcome: Outcome): Outcome {
  if (count) log("error", { stage: "queue", code: "slot_unreachable", count });
  return outcome;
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
      const outcome = await offer(env, message.body as Dispatch);
      if (outcome === "accepted" || outcome === "discard") message.ack();
      else await putBack(env, message);
    }
    if (invalid) log("error", { stage: "queue", code: "invalid_message", count: invalid });
  },
} satisfies ExportedHandler<Env>;
