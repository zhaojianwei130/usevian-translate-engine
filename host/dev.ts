// 本机联调：跑真正的宿主代码（src/），只把平台提供的容器、存储和队列换成本机的 docker、内存和一个 HTTP 端口。
// 用法见 README。只监听 127.0.0.1，不用于部署。
import "./test/runtime.ts";
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { createServer } from "node:http";
import process from "node:process";
import type { Env } from "./src/env.ts";
import { EngineSlot } from "./src/slot.ts";
import worker from "./src/worker.ts";
import { lengths } from "./test/runtime.ts";

const image = process.env.ENGINE_IMAGE ?? "usevian-translate-engine:dev";
const port = Number(process.env.ENGINE_DEV_PORT ?? 8799);
const slots = Number(process.env.MAX_CONCURRENT ?? 1);

// Node 的 fetch 对流一律用分块传输，而容器和上传地址都要 Content-Length，所以先收完再发。
// 大文件会占内存，本机联调可以接受。
const nodeFetch = globalThis.fetch;
async function fetchFixed(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const body = init.body;
  if (!(body instanceof ReadableStream) || !lengths.has(body)) return nodeFetch(input, init);
  return nodeFetch(input, { ...init, body: await new Response(body).arrayBuffer() });
}
globalThis.fetch = fetchFixed;

const started = new Set<string>();

/** 一个对象对应一个容器。端口固定，方便出问题时直接访问。 */
class LocalContainer {
  images = { base: image };
  private child: ChildProcess | undefined;
  private exit = Promise.resolve();
  private readonly name: string;
  private readonly port: number;

  constructor(index: number) {
    this.name = `usevian-translate-engine-dev-${port}-${index}`;
    this.port = port + 1 + index;
  }

  get running(): boolean {
    return this.child !== undefined;
  }

  start(): void {
    // 上次联调被强行结束时会留下同名容器
    spawnSync("docker", ["rm", "-f", this.name], { stdio: "ignore" });
    started.add(this.name);
    // 正式环境断网。本机要映射端口，断不了；作业里的地址和令牌仍由宿主换成占位值
    const publish = `127.0.0.1:${this.port}:8080`;
    const child = spawn("docker", ["run", "--rm", "--name", this.name, "-p", publish, image], {
      stdio: ["ignore", "inherit", "inherit"],
    });
    this.child = child;
    this.exit = new Promise((resolve) => {
      const done = () => {
        if (this.child === child) this.child = undefined;
        resolve();
      };
      child.once("close", done);
      child.once("error", done);
    });
  }

  monitor(): Promise<void> {
    return this.exit;
  }

  async destroy(): Promise<void> {
    spawnSync("docker", ["rm", "-f", this.name], { stdio: "ignore" });
    started.delete(this.name);
    await this.exit;
  }

  getTcpPort() {
    return {
      fetch: (url: string, init?: RequestInit) =>
        fetchFixed(url.replace("http://container", `http://127.0.0.1:${this.port}`), init),
    };
  }
}

/** 持久存储和闹钟。和平台一样：同一对象的闹钟不会重叠，处理期间再设的闹钟等处理完才生效。 */
class LocalStorage {
  run: () => Promise<void> = async () => {};
  private readonly values = new Map<string, unknown>();
  private alarm: number | null = null;
  private timer: NodeJS.Timeout | undefined;
  private busy = false;

  async get(key: string) {
    return structuredClone(this.values.get(key));
  }
  async put(key: string, value: unknown) {
    this.values.set(key, structuredClone(value));
  }
  async deleteAll() {
    this.values.clear();
  }
  async getAlarm() {
    return this.alarm;
  }
  async setAlarm(at: number) {
    this.alarm = at;
    this.arm();
  }
  async deleteAlarm() {
    this.alarm = null;
    this.arm();
  }

  private arm(): void {
    clearTimeout(this.timer);
    if (this.busy || this.alarm === null) return;
    this.timer = setTimeout(() => void this.fire(), Math.max(0, this.alarm - Date.now()));
  }

  private async fire(): Promise<void> {
    this.alarm = null;
    this.busy = true;
    try {
      await this.run();
    } catch {
      console.error("闹钟处理失败");
      this.alarm ??= Date.now() + 5_000;
    } finally {
      this.busy = false;
      this.arm();
    }
  }
}

const objects = new Map<string, EngineSlot>();
const env = {
  ENGINE_KEY: process.env.ENGINE_KEY ?? "local-dev-only",
  ENVIRONMENT: "dev",
  SYSTEM_ORIGIN: process.env.SYSTEM_ORIGIN ?? "http://127.0.0.1:8797",
  ALLOW_LOCAL_HTTP: "true",
  MAX_CONCURRENT: String(slots),
  INSTANCE_TYPE: "standard-3",
  SLOTS: {
    idFromName: (name: string) => name,
    get: (name: string) => ({
      fetch: (url: string, init: RequestInit) => {
        let object = objects.get(name);
        if (!object) {
          const storage = new LocalStorage();
          const container = new LocalContainer(objects.size);
          object = new EngineSlot({ container, storage } as unknown as DurableObjectState, env);
          storage.run = () => object!.alarm();
          objects.set(name, object);
        }
        return object.fetch(new Request(url, init));
      },
    }),
  },
  JOBS: { send: async (body: unknown) => void deliver(body, 1) },
} as unknown as Env;

/** 队列：没被确认的消息过一阵再送一次 */
async function deliver(body: unknown, attempts: number): Promise<void> {
  const message = {
    body,
    attempts,
    ack() {},
    retry({ delaySeconds }: { delaySeconds: number }) {
      setTimeout(() => void deliver(body, attempts + 1), delaySeconds * 1000);
    },
  };
  await worker.queue({ messages: [message] } as unknown as MessageBatch, env);
}

const server = createServer((request, response) => {
  const chunks: Buffer[] = [];
  request.on("data", (chunk: Buffer) => chunks.push(chunk));
  request.on("end", () => {
    // 浏览器页面也能向本机端口发请求；要求 JSON 类型，跨站的就过不了预检
    if (request.method !== "POST" || request.headers["content-type"] !== "application/json") {
      return response.writeHead(405).end();
    }
    try {
      void deliver(JSON.parse(Buffer.concat(chunks).toString()), 1);
      response.writeHead(202).end();
    } catch {
      response.writeHead(400).end();
    }
  });
});

function stop(): void {
  for (const name of started) spawnSync("docker", ["rm", "-f", name], { stdio: "ignore" });
  process.exit(0);
}
process.once("SIGINT", stop);
process.once("SIGTERM", stop);
server.listen(port, "127.0.0.1", () => {
  console.log(
    `引擎宿主（本机联调）http://127.0.0.1:${port}/  系统 ${env.SYSTEM_ORIGIN}  镜像 ${image}`,
  );
});
