import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { dispatch, makeJob, World } from "./world.ts";

let world: World;

beforeEach(() => {
  world = new World({ MAX_CONCURRENT: "2" });
});

afterEach(() => {
  expect(world.problems).toEqual([]);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test("不合契约的消息丢弃并记数", async () => {
  expect(await world.deliver({ ...dispatch(), url: "https://files.example.com/?sig=SECRET" })).toBe(
    "ack",
  );
  expect(world.claims).toEqual([]);
  expect(world.logs).toEqual([
    JSON.stringify({ stage: "queue", code: "invalid_message", count: 1 }),
  ]);
});

test("并发数以内各用一个容器，满了就把消息退回队列，空出来再接", async () => {
  world.give(makeJob("probe", "job_1"), undefined, 0);
  world.give(makeJob("probe", "job_2"), undefined, 1);
  world.jobs.set("job_3", makeJob("probe", "job_3"));
  expect(await world.deliver(dispatch("job_1"))).toBe("ack");
  expect(await world.deliver(dispatch("job_2"))).toBe("ack");
  expect(await world.deliver(dispatch("job_3"))).toBe("retry");
  // 没有空闲就不领取，领了没人做会白白等到超时
  expect(world.claims).toEqual(["job_1", "job_2"]);

  await world.slot(0).finish();
  expect(await world.deliver(dispatch("job_3"))).toBe("ack");
  await world.slot(0).finish();
  await world.slot(1).finish();
  const done = world.callbacks.filter((c) => c.event === "done").map((c) => c.body.job_id);
  expect(done).toEqual(["job_1", "job_3", "job_2"]);
});

test("两条消息同时到：不会领到同一个容器里", async () => {
  world.give(makeJob("probe", "job_1"), undefined, 0);
  world.give(makeJob("probe", "job_2"), undefined, 1);
  const results = await Promise.all(["job_1", "job_2"].map((id) => world.deliver(dispatch(id))));
  expect(results).toEqual(["ack", "ack"]);
  await world.slot(0).finish();
  await world.slot(1).finish();
  expect(world.slots.map((slot) => slot.container.starts.length)).toEqual([1, 1]);
});

test("同一条消息投递两次：只领取一次", async () => {
  world.env.MAX_CONCURRENT = "1";
  world.give(makeJob("probe"));
  expect(await world.deliver()).toBe("ack");
  expect(await world.deliver()).toBe("ack");
  expect(world.claims).toEqual(["job_1"]);
});

test("快到平台的重试上限时换一条新消息，不让平台丢掉", async () => {
  world.env.ENGINE_KEY = "wrong";
  expect(await world.deliver(dispatch(), 89)).toBe("retry");
  expect(world.resent).toEqual([]);
  expect(await world.deliver(dispatch(), 90)).toBe("ack");
  expect(world.resent).toEqual([dispatch()]);
});

test("换新消息失败就照常重试", async () => {
  world.env.ENGINE_KEY = "wrong";
  world.env.JOBS.send = async () => {
    throw new Error("队列不可用");
  };
  expect(await world.deliver(dispatch(), 90)).toBe("retry");
});

test("对象连不上：退回消息", async () => {
  world.env.SLOTS.get = () => {
    throw new Error("不可用");
  };
  expect(await world.deliver()).toBe("retry");
});

test.each(["", "0", "abc", "1.5"])("并发数配置无效（%s）：不领取，消息留着", async (value) => {
  world.env.MAX_CONCURRENT = value;
  expect(await world.deliver()).toBe("retry");
  expect(world.claims).toEqual([]);
});
