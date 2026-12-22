import { createHash } from "node:crypto";
import { expect, test } from "vitest";
import { relay } from "../src/transfer.ts";

const chunk = new Uint8Array(64 * 1024).fill(7);
const never = new AbortController().signal;

/** 要多少给多少的来源，记下已经给出的字节数 */
function source(chunks: number) {
  const state = { given: 0, cancelled: false };
  const body = new ReadableStream(
    {
      type: "bytes",
      pull(controller) {
        if (state.given === chunks * chunk.length) {
          controller.close();
          controller.byobRequest?.respond(0);
          return;
        }
        state.given += chunk.length;
        controller.enqueue(chunk.slice());
      },
      cancel: () => void (state.cancelled = true),
    },
    { highWaterMark: 0 },
  );
  return { state, response: new Response(body) };
}

test("50 MiB 边读边写，在途的只有几小块", async () => {
  const count = 800;
  const hash = createHash("sha256");
  for (let i = 0; i < count; i++) hash.update(chunk);
  const { state, response } = source(count);
  let taken = 0;
  let most = 0;
  const file = { bytes: count * chunk.length, sha256: hash.digest("hex") };
  await relay(response, file, never, async (body) => {
    for await (const part of body as unknown as AsyncIterable<Uint8Array>) {
      taken += part.length;
      most = Math.max(most, state.given - taken);
    }
    return new Response();
  });
  expect(taken).toBe(50 * 1024 * 1024);
  expect(most).toBeLessThanOrEqual(8 * chunk.length);
});

test("接收方一直不读：到时限就结束，并放开来源", async () => {
  const { state, response } = source(100);
  const file = { bytes: 100 * chunk.length, sha256: "" };
  const stuck = relay(response, file, AbortSignal.timeout(50), () => new Promise(() => {}));
  await expect(stuck).rejects.toThrow("传输超时");
  await expect.poll(() => state.cancelled).toBe(true);
});

test("接收方提前拒收：马上结束，不把剩下的读完", async () => {
  const { state, response } = source(100);
  const file = { bytes: 100 * chunk.length, sha256: "" };
  const refused = relay(response, file, never, async () => new Response(null, { status: 403 }));
  await expect(refused).rejects.toThrow("写入失败");
  await expect.poll(() => state.cancelled).toBe(true);
  expect(state.given).toBeLessThan(10 * chunk.length);
});
