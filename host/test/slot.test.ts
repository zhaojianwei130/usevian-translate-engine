import { afterEach, beforeEach, describe as group, expect, test, vi } from "vitest";
import {
  containerDone,
  describe,
  dispatch,
  engineVersion,
  files,
  makeJob,
  outputs,
  startAt,
  token,
  World,
} from "./world.ts";
import { validate } from "../src/schema.ts";

let world: World;

beforeEach(() => {
  world = new World();
});

// 每条用例都附带检查：回调的签名、时间戳和 Schema 全对，日志里没有敏感内容
afterEach(() => {
  expect(world.problems).toEqual([]);
  const logs = world.logs.join("\n");
  for (const secret of ["SECRET", "https://", "http://", token, "example-engine-key", "一段"]) {
    expect(logs).not.toContain(secret);
  }
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const fail = () => {
  throw new Error("断开，附带 https://files.example.com/pdf?sig=SECRET-pdf 和原文一段");
};

/** 作业结束后：文件删了、容器收了、状态清了 */
function expectClean(slot = world.slot()) {
  expect(slot.container.running).toBe(false);
  expect(slot.storage.data.size).toBe(0);
  expect(slot.storage.alarm).toBeNull();
}

group("完整流程", () => {
  test("排版：三份输入搬进去，三份产物交出来，再报完成", async () => {
    world.give(makeJob("render"), [
      { state: "running", done: 0, total: 40 },
      { state: "running", done: 20, total: 40 },
      containerDone("render"),
    ]);
    expect(await world.deliver()).toBe("ack");
    const { container } = world.slot();
    let inputs = {};
    await world.slot().finish(() => {
      if (container.body) inputs = { ...container.inputs };
    });

    expect(container.starts).toEqual([
      { image: "image-ref", instance: "standard-3", enableInternet: false },
    ]);
    const [pdf, segments, translations] = Object.values(files);
    expect(inputs).toEqual({ pdf, segments, translations });
    expect(world.uploads).toEqual({
      mono: { data: outputs.mono, type: "application/pdf" },
      dual: { data: outputs.dual, type: "application/pdf" },
      layout: { data: outputs.layout, type: "application/json" },
    });
    expect(world.final.event).toBe("done");
    expect(world.final.body).toEqual({
      contract: 1,
      job_id: "job_1",
      kind: "render",
      engine_version: engineVersion,
      duration_ms: world.final.at - startAt,
      outputs: containerDone("render").outputs,
    });
    const stages = world.callbacks.slice(0, -1).map((c) => c.body.stage);
    expect([...new Set(stages)]).toEqual(["download", "process", "upload"]);
    expect(world.callbacks.at(-2)!.body).toMatchObject({ pages_done: 40, pages_total: 40 });
    expect(container.requests.at(-1)).toBe("DELETE /jobs/job_1");
    expect(container.destroyed).toBe(1);
    expectClean();
  });

  test("探测：没有产物，结论写在完成回调里", async () => {
    world.give(makeJob("probe"));
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.probe).toEqual(containerDone("probe").probe);
    expect(world.final.body).not.toHaveProperty("outputs");
    expect(world.uploads).toEqual({});
    expectClean();
  });

  test("解析：交段清单", async () => {
    world.give(makeJob("extract"));
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.outputs).toEqual({ segments: describe(outputs.segments!) });
    expect(world.uploads.segments?.type).toBe("application/json");
  });

  test("交给容器的作业换掉了时限，去掉了签名地址和令牌", async () => {
    const job = world.give(makeJob("extract"));
    world.slot().container.intercept = (key) => {
      if (key === "GET /health" && Date.now() < startAt + 10_000) fail();
    };
    await world.deliver();
    await world.slot().until("poll");
    const body = world.slot().container.body;
    const { timeout_ms } = body;
    const full = job.timeout_ms;
    // 解析要用的原样交给容器；签名地址和令牌容器用不到，不给
    expect(body).toMatchObject({ job_id: job.job_id, kind: job.kind, parse: job.parse });
    expect(body.input).toMatchObject({ sha256: job.input.sha256, bytes: job.input.bytes });
    expect(Object.keys(body.output_urls)).toEqual(Object.keys(job.output_urls));
    expect(JSON.stringify(body)).not.toMatch(new RegExp(`SECRET|${token}|example\\.com`));
    expect(validate("job", body)).toBeUndefined();
    expect(timeout_ms).toBeGreaterThan(full - 15_000);
    expect(timeout_ms).toBeLessThanOrEqual(full - 10_000);
  });

  test("剩余时间少于契约下限时按下限交给容器，由宿主掐时间", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 });
    world.slot().container.intercept = (key) => {
      if (key === "GET /health" && Date.now() < startAt + 10_000) fail();
    };
    await world.deliver();
    await world.slot().until("poll");
    expect(world.slot().container.body.timeout_ms).toBe(60_000);
  });
});

group("领取", () => {
  test.each([404, 409])("%i：丢弃消息，不启动容器", async (status) => {
    world.intercept = (key) =>
      key.endsWith("/claim") ? new Response(null, { status }) : undefined;
    expect(await world.deliver()).toBe("ack");
    expect(world.slot().container.starts).toEqual([]);
    expectClean();
  });

  test("401：退回消息并报警", async () => {
    world.give(makeJob("probe"));
    world.env.ENGINE_KEY = "wrong";
    expect(await world.deliver()).toBe("retry");
    expect(world.logs.join()).toContain("unauthorized");
    expectClean();
  });

  test.each([302, 429, 500, 503])("%i：退回消息", async (status) => {
    world.intercept = (key) =>
      key.endsWith("/claim") ? new Response(null, { status }) : undefined;
    expect(await world.deliver()).toBe("retry");
    expectClean();
  });

  test("连不上系统：退回消息", async () => {
    world.intercept = fail;
    expect(await world.deliver()).toBe("retry");
    expectClean();
  });

  test("没有配置密钥：不去领取", async () => {
    world.env.ENGINE_KEY = "";
    expect(await world.deliver()).toBe("retry");
    expect(world.claims).toEqual([]);
  });

  test.each<[string, (job: any) => void]>([
    ["多出未知字段", (job) => (job.extra = 1)],
    ["回调地址指向别处", (job) => (job.callback_url = "https://evil.example.com/internal")],
    ["编号与派发的不同", (job) => (job.job_id = "job_other")],
    ["输入地址是 http", (job) => (job.input.url = "http://127.0.0.1/pdf")],
  ])("作业不合契约（%s）：报 invalid_job，不启动容器", async (_, change) => {
    const job = makeJob("probe");
    change(job);
    world.jobs.set("job_1", job);
    expect(await world.deliver()).toBe("ack");
    await world.slot().finish();
    expect(world.final.body).toMatchObject({
      job_id: "job_1",
      code: "invalid_job",
      retryable: false,
    });
    expect(world.slot().container.starts).toEqual([]);
    expectClean();
  });

  test.each(["不是 JSON", "{}", '{"callback_token":1}'])(
    "领到的内容连令牌都读不出：丢弃（%s）",
    async (text) => {
      world.intercept = (key) => (key.endsWith("/claim") ? new Response(text) : undefined);
      expect(await world.deliver()).toBe("ack");
      expect(world.logs.join()).toContain("job_unreadable");
      expectClean();
    },
  );
});

group("搬文件", () => {
  const downloads = () => world.slot().container.requests.filter((r) => r.startsWith("PUT"));

  test.each<[string, string]>([
    ["摘要不符", "%PDF 原文体"],
    ["少了字节", "%PDF"],
    ["多了字节", "%PDF 原文件，多出一截"],
  ])("输入%s：重试后仍不对就报 internal", async (_, data) => {
    world.give(makeJob("probe"));
    world.intercept = (key) => (key === "GET /pdf" ? new Response(data) : undefined);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "internal", retryable: true });
    expect(downloads()).toHaveLength(6);
    expect(world.slot().container.requests).not.toContain("POST /jobs/job_1");
    expectClean();
  });

  test("输入地址重定向算失败，不跟过去", async () => {
    world.give(makeJob("probe"));
    world.intercept = (key) =>
      key === "GET /pdf"
        ? new Response(null, { status: 302, headers: { location: "https://evil.example.com/" } })
        : undefined;
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("internal");
    expect(downloads()).toEqual([]);
  });

  test("上传失败两次后成功，只报一次完成", async () => {
    world.give(makeJob("extract"));
    let failures = 0;
    world.intercept = (key) => {
      if (key !== "PUT /out/segments" || failures === 2) return;
      failures += 1;
      return failures === 1 ? new Response(null, { status: 503 }) : fail();
    };
    await world.deliver();
    await world.slot().finish();
    expect(failures).toBe(2);
    expect(world.uploads.segments?.data).toBe(outputs.segments);
    expect(world.final.event).toBe("done");
  });

  test("一直传不上去：报 internal，不报完成", async () => {
    world.give(makeJob("extract"));
    world.intercept = (key) =>
      key.startsWith("PUT") ? new Response(null, { status: 403 }) : undefined;
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "internal", retryable: true });
    expectClean();
  });

  test("容器交出的产物与它报的摘要不同：不报完成", async () => {
    const done = containerDone("extract");
    done.outputs.segments.sha256 = "0".repeat(64);
    world.give(makeJob("extract"), [done]);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("internal");
  });
});

group("执行", () => {
  test("容器报的错误码照样转达，可否重试按契约的表填", async () => {
    world.give(makeJob("extract"), [
      { state: "failed", code: "scanned", retryable: true, message: "3 页都是扫描页" },
    ]);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toEqual({
      contract: 1,
      job_id: "job_1",
      code: "scanned",
      retryable: false,
      message: "3 页都是扫描页",
    });
    expectClean();
  });

  test.each<[string, any]>([
    ["错误码不认识", { state: "failed", code: "oops", message: "" }],
    ["完成却没有产物", { state: "done", engine_version: engineVersion }],
    ["状态不认识", { state: "waiting" }],
  ])("容器的结果不合契约（%s）：报 internal", async (_, state) => {
    world.give(makeJob("extract"), [state]);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "internal", retryable: true });
  });

  test("说明过长时截到 500 字", async () => {
    world.give(makeJob("probe"), [
      { state: "failed", code: "internal", message: "页".repeat(600) },
    ]);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.message).toHaveLength(500);
  });

  test("超时：到点报 timeout，收掉容器", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 }, [
      { state: "running", done: 0, total: 3 },
    ]);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "timeout", retryable: true });
    expect(world.final.at).toBe(startAt + 60_000);
    expect(world.slot().container.requests).toContain("DELETE /jobs/job_1");
    expectClean();
  });

  test("超时：先停掉容器里的作业，再发失败回调", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 }, [
      { state: "running", done: 0, total: 3 },
    ]);
    const { container } = world.slot();
    let running: unknown = "没有发失败回调";
    world.intercept = (key) => {
      if (key.endsWith("/failed")) running = container.body;
    };
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("timeout");
    // 结果回调可能要重试几分钟，作业进程不能等到 clean 才停
    expect(running).toBeUndefined();
    expectClean();
  });

  test("开始执行前的进度回调拖过了时限：不再交给容器，报 timeout", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 });
    world.intercept = (key) => {
      if (key.endsWith("/progress") && world.callbacks.at(-1)!.body.stage === "process") {
        vi.setSystemTime(startAt + 61_000);
      }
    };
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "timeout", retryable: true });
    expect(world.slot().container.requests).not.toContain("POST /jobs/job_1");
    expectClean();
  });

  test("查询回来时已过时限：容器说做完了也报 timeout", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 });
    const { container } = world.slot();
    container.intercept = (key) => {
      if (key === "GET /jobs/job_1" && container.body) vi.setSystemTime(startAt + 61_000);
    };
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "timeout", retryable: true });
    expectClean();
  });

  test("查询响应头及时到达但读完结果已过期，不能报完成", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 });
    await world.deliver();
    await world.slot().until("poll");
    world.slot().container.intercept = (key) => {
      if (key !== "GET /jobs/job_1") return;
      const response = Response.json(containerDone("probe"));
      const read = response.json.bind(response);
      response.json = async () => {
        vi.setSystemTime(startAt + 60_000);
        return read();
      };
      return response;
    };
    await world.slot().finish();
    expect(world.final.body.code).toBe("timeout");
    expectClean();
  });

  test("最后一份产物传完时过期，不能报完成", async () => {
    world.give({ ...makeJob("extract"), timeout_ms: 60_000 });
    world.intercept = (key) => {
      if (key === "PUT /out/segments") vi.setSystemTime(startAt + 60_000);
    };
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("timeout");
    expectClean();
  });

  test.each(["download", "upload"])("%s 进度回调超时就不再开始下一步", async (stage) => {
    world.give({ ...makeJob("extract"), timeout_ms: 60_000 });
    world.intercept = (key) => {
      if (key.endsWith("/progress") && world.callbacks.at(-1)!.body.stage === stage) {
        vi.setSystemTime(startAt + 60_000);
      }
    };
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("timeout");
    if (stage === "download") expect(world.slot().container.starts).toHaveLength(0);
    expect(world.slot().container.requests).not.toContain("GET /jobs/job_1/output/segments");
    expectClean();
  });

  test("不足一分钟时进度请求和容器里的计时也受领取截止时间限制", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 });
    await world.deliver();
    await world.slot().until("execute");
    vi.setSystemTime(startAt + 59_000);
    const timeout = vi.spyOn(AbortSignal, "timeout");
    const { container } = world.slot();
    const port = container.getTcpPort(8080);
    vi.spyOn(container, "getTcpPort").mockReturnValue(port);
    const post = vi.spyOn(port, "fetch");
    await world.slot().tick();
    expect(timeout.mock.calls.every(([ms]) => ms <= 1_000)).toBe(true);
    const headers = new Headers(post.mock.calls[0]![1]?.headers);
    expect(headers.get("x-job-deadline-ms")).toBe(String(startAt + 60_000));
  });

  test("最后一次重试的查询被时限掐断：报 timeout，不报 internal", async () => {
    world.give({ ...makeJob("probe"), timeout_ms: 60_000 }, [{ state: "running" }]);
    const { container } = world.slot();
    let polls = 0;
    container.intercept = (key) => {
      if (key !== "GET /jobs/job_1" || !container.body) return;
      polls += 1;
      // 前五次连不上，第六次等到了作业时限才被掐断
      if (polls === 6) vi.setSystemTime(startAt + 61_000);
      fail();
    };
    await world.deliver();
    await world.slot().finish();
    expect(polls).toBe(6);
    expect(world.final.body).toMatchObject({ code: "timeout", retryable: true });
    expectClean();
  });

  test("容器中途退出：报 internal", async () => {
    world.give(makeJob("probe"), [{ state: "running" }]);
    await world.deliver();
    await world.slot().until("poll");
    world.slot().container.crash();
    await world.slot().finish();
    expect(world.final.body).toMatchObject({ code: "internal", retryable: true });
    expect(world.slot().container.starts).toHaveLength(1);
    expectClean();
  });

  test("容器一直不就绪：一分钟后报 internal", async () => {
    world.give(makeJob("probe"));
    world.slot().container.intercept = (key) => (key === "GET /health" ? fail() : undefined);
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("internal");
    expect(world.final.at).toBe(startAt + 60_000);
    expectClean();
  });

  test("容器启动不了：重试后报 internal", async () => {
    world.give(makeJob("probe"));
    world.slot().container.start = fail;
    await world.deliver();
    await world.slot().finish();
    expect(world.final.body.code).toBe("internal");
    expectClean();
  });

  test("容器服务重启后忘了作业：报 internal", async () => {
    world.give(makeJob("probe"), [{ state: "running" }]);
    await world.deliver();
    await world.slot().until("poll");
    world.slot().container.current = null;
    await world.slot().finish();
    expect(world.final.body.code).toBe("internal");
  });

  test("容器收不掉时不接新作业，收掉后才空出来", async () => {
    world.give(makeJob("probe"));
    await world.deliver();
    await world.slot().until("clean");
    const { container } = world.slot();
    const destroy = container.destroy.bind(container);
    container.destroy = async () => fail();
    for (let i = 0; i < 10; i++) await world.slot().tick();
    expect(await world.deliver(dispatch("job_2"))).toBe("retry");
    container.destroy = destroy;
    await world.slot().finish();
    expectClean();
  });
});

group("进度与取消", () => {
  test("处理中最多每 2 秒一次，页数不变时每 10 秒一次", async () => {
    const running = (done: number) => ({ state: "running", done, total: 60 });
    world.give(makeJob("extract"), [
      ...Array.from({ length: 5 }, (_, i) => running(i + 1)),
      ...Array.from({ length: 20 }, () => running(6)),
      containerDone("extract"),
    ]);
    await world.deliver();
    await world.slot().finish();
    const process = world.callbacks.filter((c) => c.body.stage === "process");
    const gaps = process.slice(1).map((c, i) => c.at - process[i]!.at);
    expect(Math.min(...gaps)).toBeGreaterThanOrEqual(2_000);
    expect(gaps.filter((gap) => gap === 10_000).length).toBeGreaterThanOrEqual(3);
    expect(process.at(-1)!.body).toMatchObject({ pages_done: 6, pages_total: 60 });
  });

  test.each(["download", "process", "upload"])(
    "%s 阶段的进度得到 409：中止、删文件、不再回调",
    async (stage) => {
      world.give(makeJob("extract"));
      world.intercept = (key) =>
        key.endsWith("/progress") && world.callbacks.at(-1)!.body.stage === stage
          ? new Response(null, { status: 409 })
          : undefined;
      await world.deliver();
      await world.slot().finish();
      expect(world.callbacks.at(-1)!.body.stage).toBe(stage);
      expect(new Set(world.events())).toEqual(new Set(["progress"]));
      expect(world.uploads).toEqual({});
      expectClean();
    },
  );

  test("进度送不到不重试，也不影响作业", async () => {
    world.give(makeJob("probe"));
    world.intercept = (key) => (key.endsWith("/progress") ? fail() : undefined);
    await world.deliver();
    await world.slot().finish();
    expect(world.events()).toEqual(["progress", "progress", "done"]);
  });
});

group("结果回调", () => {
  const results = () => world.callbacks.filter((c) => c.event !== "progress");
  const answer = (...statuses: (number | "断开")[]) => {
    world.intercept = (key) => {
      if (!key.endsWith("/done")) return;
      const status = statuses.shift() ?? 204;
      return status === "断开" ? fail() : new Response(null, { status });
    };
  };

  test("按 1、2、4、8、16 秒重试，每次重新签名", async () => {
    world.give(makeJob("probe"));
    answer(500, "断开", 502, 302, 503);
    await world.deliver();
    await world.slot().finish();
    const at = results().map((c) => c.at);
    expect(at.slice(1).map((t, i) => t - at[i]!)).toEqual([1_000, 2_000, 4_000, 8_000, 16_000]);
    expectClean();
  });

  test("五次重试都失败：记录后放弃，照样清理", async () => {
    world.give(makeJob("probe"));
    answer(...Array<number>(20).fill(500));
    await world.deliver();
    await world.slot().finish();
    expect(results()).toHaveLength(6);
    expect(world.logs.join()).toContain("report_abandoned");
    expectClean();
  });

  test.each<[number, string | undefined]>([
    [409, undefined],
    [401, "callback_unauthorized"],
  ])("%i：不重试", async (status, code) => {
    world.give(makeJob("probe"));
    answer(status);
    await world.deliver();
    await world.slot().finish();
    expect(results()).toHaveLength(1);
    if (code) expect(world.logs.join()).toContain(code);
    expectClean();
  });
});

group("重启后续做", () => {
  test("每一步之前都重启：只领一次、只启动一次容器、只报一次完成", async () => {
    world.give(makeJob("render"), [
      { state: "running", done: 1, total: 3 },
      containerDone("render"),
    ]);
    await world.deliver();
    await world.slot().finish(() => world.slot().restart());
    expect(world.claims).toEqual(["job_1"]);
    expect(world.slot().container.starts).toHaveLength(1);
    expect(world.final.event).toBe("done");
    expect(Object.keys(world.uploads)).toEqual(["mono", "dual", "layout"]);
    expectClean();
  });

  // 动作做完了、状态没存下来，是重启最坏的时机
  test.each(["boot", "download", "execute", "poll", "upload"])(
    "%s 做完但没存下来就被重置：后备闹钟再推一次，结果不变",
    async (step) => {
      world.give(makeJob("extract"));
      await world.deliver();
      await world.slot().until(step);
      world.slot().storage.failNextPut = true;
      await expect(world.slot().tick()).rejects.toThrow("对象被重置");
      expect(world.slot().storage.alarm).not.toBeNull();
      world.slot().restart();
      await world.slot().finish();
      expect(world.claims).toEqual(["job_1"]);
      expect(world.final.event).toBe("done");
      expectClean();
    },
  );

  test("闹钟丢了：下一条消息来询问时重新推起来", async () => {
    world.give(makeJob("probe"));
    await world.deliver();
    world.slot().storage.alarm = null;
    expect(await world.deliver(dispatch("job_2"))).toBe("retry");
    await world.slot().finish();
    expect(world.final.event).toBe("done");
  });
});
