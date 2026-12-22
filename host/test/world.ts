import { createHash, createHmac } from "node:crypto";
import { vi } from "vitest";
import type { Env } from "../src/env.ts";
import { validate } from "../src/schema.ts";
import { EngineSlot } from "../src/slot.ts";
import worker from "../src/worker.ts";
import { lengths } from "./runtime.ts";

// 桩系统、桩容器和桩平台。时间只由闹钟推进，用例不需要真的等待。

export const origin = "https://translate.example.com";
export const engineKey = "example-engine-key";
export const token = "3bbfcb1eb53edfad17b36ba48c2d3b7db0f6d208d565f6469e087b48cf2d801a";
export const engineVersion = "0.1.0";
export const startAt = 1_767_225_600_000;
const base = `${origin}/internal/engine/t/tn_example`;

export const sha256 = (data: string | Uint8Array) =>
  createHash("sha256").update(data).digest("hex");
export const describe = (data: string) => ({
  bytes: Buffer.byteLength(data),
  sha256: sha256(data),
});

export const dispatch = (job_id = "job_1") => ({ contract: 1, tenant_id: "tn_example", job_id });

export const files: Record<string, string> = {
  "https://files.example.com/pdf?sig=SECRET-pdf": "%PDF 原文件",
  "https://files.example.com/segments?sig=SECRET-segments": '{"segments":"原文一段"}',
  "https://files.example.com/translations?sig=SECRET-translations": '{"items":"译文一段"}',
};
const [pdfUrl, segmentsUrl, translationsUrl] = Object.keys(files) as [string, string, string];
const remote = (url: string) => ({ url, ...describe(files[url]!) });
const outputUrl = (name: string) => `https://files.example.com/out/${name}?sig=SECRET-${name}`;
const parse = {
  engine_version: engineVersion,
  lang_in: "en",
  ocr_mode: "off",
  chunk_pages: 20,
  min_text_length: 1,
};

export function makeJob(kind: "probe" | "extract" | "render", job_id = "job_1"): any {
  const common = {
    contract: 1,
    job_id,
    tenant_id: "tn_example",
    kind,
    input: remote(pdfUrl),
    callback_url: base,
    callback_token: token,
    timeout_ms: 900_000,
  };
  if (kind === "probe") return common;
  if (kind === "extract") {
    return { ...common, parse, output_urls: { segments: outputUrl("segments") } };
  }
  return {
    ...common,
    parse,
    segments: remote(segmentsUrl),
    translations: remote(translationsUrl),
    render: {
      lang_out: "zh-CN",
      outputs: ["mono", "dual"],
      dual_mode: "side_by_side",
      translated_first: false,
      font_family: "auto",
    },
    output_urls: {
      mono: outputUrl("mono"),
      dual: outputUrl("dual"),
      layout: outputUrl("layout"),
    },
  };
}

const probe = {
  page_count: 3,
  encrypted: false,
  permissions: { modify: true, copy: true },
  scanned_pages: 0,
  char_count: 5120,
};

export const outputs: Record<string, string> = {
  segments: '{"segments":[]}',
  mono: "%PDF 译文",
  dual: "%PDF 双语",
  layout: '{"items":[]}',
};

export function containerDone(kind: string): any {
  const names =
    kind === "probe" ? [] : kind === "extract" ? ["segments"] : ["mono", "dual", "layout"];
  return {
    state: "done",
    engine_version: engineVersion,
    ...(kind === "probe"
      ? { probe }
      : { outputs: Object.fromEntries(names.map((name) => [name, describe(outputs[name]!)])) }),
    seconds: 1,
    peak_mb: 100,
  };
}

const json = (value: unknown, status = 200) => Response.json(value, { status });
const drain = async (body: unknown) =>
  Buffer.from(await new Response(body as ReadableStream).arrayBuffer()).toString();

/** 行为照 engine/translate_engine/server.py 顶部的说明 */
export class FakeContainer {
  running = false;
  images = { base: "image-ref" };
  starts: any[] = [];
  destroyed = 0;
  requests: string[] = [];
  inputs: Record<string, string> = {};
  current: string | null = null;
  body: any;
  /** 开始执行后，每次查询依次返回这些状态，最后一个一直保留 */
  states: any[] = [];
  /** 每个请求先问它，返回响应或抛错就不再走下面的正常行为 */
  intercept: (key: string) => Response | undefined | void = () => {};
  private exit = Promise.withResolvers<void>();

  start(options: unknown) {
    if (this.running) throw new Error("已经在运行");
    this.starts.push(options);
    this.running = true;
    this.exit = Promise.withResolvers<void>();
  }

  monitor() {
    return this.exit.promise;
  }

  crash() {
    this.running = false;
    this.reset();
    this.exit.reject(new Error("退出，附带原文一段"));
    this.exit.promise.catch(() => {});
  }

  async destroy() {
    this.running = false;
    this.destroyed += 1;
    this.reset();
    this.exit.resolve();
  }

  private reset() {
    this.current = null;
    this.body = undefined;
    this.inputs = {};
  }

  getTcpPort(port: number) {
    if (port !== 8080) throw new Error("端口不对");
    return { fetch: (url: string, init: RequestInit = {}) => this.handle(url, init) };
  }

  private async handle(url: string, init: RequestInit): Promise<Response> {
    if (!this.running) throw new Error("连不上容器");
    const path = new URL(url).pathname;
    const method = init.method ?? "GET";
    const key = `${method} ${path}`;
    this.requests.push(key);
    const early = this.intercept(key);
    if (early) return early;
    if (path === "/health") return json({ engine_version: engineVersion, job: this.current });

    const [, , id, area, name] = path.split("/") as [string, string, string, string?, string?];
    if (method === "PUT" && area === "input") {
      const length = lengths.get(init.body as object);
      if (length === undefined) return json({ error: "length_required" }, 411);
      if ((this.current !== null && this.current !== id) || this.body) {
        return json({ error: "busy" }, 409);
      }
      this.current = id;
      const data = await drain(init.body).catch(() => undefined);
      if (data === undefined) return json({ error: "truncated" }, 400);
      this.inputs[name!] = data;
      return json({ bytes: length });
    }
    if (method === "POST") {
      if (this.current !== id || this.body) return json({ error: "conflict" }, 409);
      this.body = JSON.parse(init.body as string);
      return json({ state: "running" }, 202);
    }
    if (this.current !== id) return json({ error: "not_found" }, 404);
    if (method === "DELETE") {
      this.reset();
      return json({});
    }
    if (area === "output") return new Response(outputs[name!]);
    if (!this.body) return json({ state: "waiting" });
    return json(this.states.length > 1 ? this.states.shift() : this.states[0]);
  }
}

class FakeStorage {
  data = new Map<string, unknown>();
  alarm: number | null = null;
  failNextPut = false;

  async get(key: string) {
    return structuredClone(this.data.get(key));
  }
  async put(key: string, value: unknown) {
    if (this.failNextPut) {
      this.failNextPut = false;
      throw new Error("对象被重置");
    }
    this.data.set(key, structuredClone(value));
  }
  async setAlarm(at: number) {
    this.alarm = at;
  }
  async getAlarm() {
    return this.alarm;
  }
  async deleteAlarm() {
    this.alarm = null;
  }
  async deleteAll() {
    this.data.clear();
  }
}

export class FakeSlot {
  storage = new FakeStorage();
  container = new FakeContainer();
  private object: EngineSlot;

  constructor(private readonly env: Env) {
    this.object = this.create();
  }

  private create() {
    return new EngineSlot(
      { storage: this.storage, container: this.container } as unknown as DurableObjectState,
      this.env,
    );
  }

  /** 内存里的一切都没了，只剩持久存储和仍在运行的容器 */
  restart() {
    this.object = this.create();
  }

  get step(): string | undefined {
    return (this.storage.data.get("job") as any)?.step;
  }

  fetch(url: string, init: RequestInit) {
    return this.object.fetch(new Request(url, init));
  }

  /** 把时间拨到闹钟并触发一次 */
  async tick(): Promise<boolean> {
    if (this.storage.alarm === null) return false;
    vi.setSystemTime(Math.max(Date.now(), this.storage.alarm));
    this.storage.alarm = null;
    await this.object.alarm();
    return true;
  }

  async finish(eachStep: () => void = () => {}) {
    for (let i = 0; i < 2_000; i++) {
      eachStep();
      if (!(await this.tick())) return;
    }
    throw new Error("作业一直没有结束");
  }

  async until(step: string) {
    for (let i = 0; i < 200 && this.step !== step; i++) await this.tick();
    if (this.step !== step) throw new Error(`没有走到 ${step}`);
  }
}

export interface Received {
  event: string;
  body: any;
  at: number;
}

export class World {
  env: Env;
  slots: FakeSlot[] = [];
  jobs = new Map<string, any>();
  claims: string[] = [];
  uploads: Record<string, { data: string; type: string }> = {};
  callbacks: Received[] = [];
  resent: unknown[] = [];
  logs: string[] = [];
  problems: string[] = [];
  /** 每个出网请求先问它，返回响应或抛错就不再走下面的正常行为 */
  intercept: (key: string) => Response | undefined | void = () => {};

  constructor(vars: Partial<Env> = {}) {
    this.env = {
      ENGINE_KEY: engineKey,
      ENVIRONMENT: "production",
      SYSTEM_ORIGIN: origin,
      MAX_CONCURRENT: "1",
      INSTANCE_TYPE: "standard-3",
      SLOTS: {
        idFromName: (name: string) => name,
        get: (name: string) => this.slot(Number(name.replace("slot-", ""))),
      },
      JOBS: { send: async (body: unknown) => void this.resent.push(body) },
      ...vars,
    } as unknown as Env;
    vi.useFakeTimers({ toFake: ["Date"], now: startAt });
    vi.stubGlobal("fetch", (url: string, init: RequestInit) => this.handle(url, init));
    for (const level of ["info", "error"] as const) {
      vi.spyOn(console, level).mockImplementation((...args) => {
        this.logs.push(args.map(String).join(" "));
      });
    }
  }

  slot(i = 0): FakeSlot {
    return (this.slots[i] ??= new FakeSlot(this.env));
  }

  /** 准备一个作业：系统可以领到，容器会依次给出这些状态 */
  give(job: any, states: any[] = [containerDone(job.kind)], slot = 0) {
    this.jobs.set(job.job_id, job);
    this.slot(slot).container.states = states;
    return job;
  }

  async deliver(body: unknown = dispatch(), attempts = 1): Promise<"ack" | "retry"> {
    let result: "ack" | "retry" | undefined;
    const message = {
      body,
      attempts,
      ack: () => (result = "ack"),
      retry: () => (result = "retry"),
    };
    await worker.queue({ messages: [message] } as unknown as MessageBatch, this.env);
    if (!result) throw new Error("消息没有得到处理");
    return result;
  }

  events() {
    return this.callbacks.map((c) => c.event);
  }

  get final(): Received {
    const found = this.callbacks.filter((c) => c.event !== "progress");
    if (found.length !== 1) throw new Error(`结果回调有 ${found.length} 个`);
    return found[0]!;
  }

  private async handle(url: string, init: RequestInit): Promise<Response> {
    const { pathname } = new URL(url);
    const method = init.method ?? "GET";
    if (init.redirect !== "manual") this.problems.push("请求会跟随重定向");
    const event = /\/(progress|done|failed)$/.exec(pathname)?.[1];
    // 先核对再拦截：被拒收的回调也必须是对的
    if (event) this.verify(event, pathname, init);
    const early = this.intercept(`${method} ${pathname}`);
    if (early) return early;
    if (event) return new Response(null, { status: 204 });

    const claim = /\/jobs\/([^/]+)\/claim$/.exec(pathname)?.[1];
    if (claim) {
      if (new Headers(init.headers).get("x-engine-key") !== engineKey) {
        return new Response(null, { status: 401 });
      }
      this.claims.push(claim);
      const job = this.jobs.get(claim);
      this.jobs.delete(claim);
      return job ? json(job) : new Response(null, { status: 409 });
    }
    if (method === "PUT") {
      if (lengths.get(init.body as object) === undefined)
        return new Response(null, { status: 411 });
      const data = await drain(init.body).catch(() => undefined);
      if (data === undefined) return new Response(null, { status: 400 });
      const type = new Headers(init.headers).get("content-type")!;
      this.uploads[pathname.split("/").at(-1)!] = { data, type };
      return new Response(null, { status: 200 });
    }
    return files[url] ? new Response(files[url]) : new Response(null, { status: 404 });
  }

  private verify(event: string, path: string, init: RequestInit) {
    const text = init.body as string;
    const headers = new Headers(init.headers);
    const timestamp = headers.get("x-translate-timestamp")!;
    const expected = createHmac("sha256", token)
      .update(`${timestamp}.${path}.${text}`)
      .digest("hex");
    if (headers.get("x-translate-signature") !== expected) this.problems.push("签名不对");
    if (timestamp !== String(Date.now())) this.problems.push("时间戳不是当前时间");
    if (headers.get("content-type") !== "application/json") this.problems.push("类型不对");
    const body = JSON.parse(text);
    const at = validate(event as "done", body);
    if (at) this.problems.push(`${event} 不合 Schema：${at}`);
    this.callbacks.push({ event, body, at: Date.now() });
  }
}
