import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { contractForm, send, type Env } from "../src/env.ts";
import { parseConfigFileTextToJson } from "typescript";

const path = `${import.meta.dirname}/../wrangler.jsonc`;
const { config } = parseConfigFileTextToJson(path, readFileSync(path, "utf8"));
const environments = [
  ["dev", "-dev", config],
  ["staging", "-staging", config.env.staging],
  ["production", "", config.env.production],
] as const;

afterEach(() => vi.unstubAllGlobals());

test.each(environments)("%s 的名字、队列和容器配置齐全", (name, suffix, env) => {
  const queue = `usevian-translate-engine${suffix}`;
  expect(env.name).toBe(`usevian-translate-engine${suffix}`);
  expect(env.vars).toMatchObject({ ENVIRONMENT: name, INSTANCE_TYPE: "standard-3" });
  expect(Number(env.vars.MAX_CONCURRENT)).toBeGreaterThan(0);
  expect(env.secrets.required).toEqual(["ENGINE_KEY"]);
  expect(env.vars).not.toHaveProperty("ENGINE_KEY");
  expect(env.queues.producers).toEqual([{ binding: "JOBS", queue }]);
  expect(env.queues.consumers[0]).toMatchObject({ queue, max_retries: 100 });
  // 绑定不会从顶层继承，每套都要自己写全
  for (const key of ["containers", "durable_objects", "migrations"]) {
    expect(env[key]).toEqual(config[key]);
  }
});

const env = (ENVIRONMENT: string, ALLOW_LOCAL_HTTP?: string) =>
  ({ ENVIRONMENT, ALLOW_LOCAL_HTTP }) as Env;

async function reaches(url: string, vars: Env): Promise<boolean> {
  const fetch = vi.fn(async () => new Response());
  vi.stubGlobal("fetch", fetch);
  await send(url, vars, {}).catch(() => {});
  return fetch.mock.calls.length > 0;
}

const local = ["http://127.0.0.1:8787/a", "http://localhost/a"];

test("开发环境打开开关后，只放行本机的 http", async () => {
  for (const url of local) expect(await reaches(url, env("dev", "true"))).toBe(true);
  for (const url of [
    "http://example.com/",
    "http://127.0.0.1.example.com/",
    "http://localhost@example.com/",
    "ftp://localhost/",
    "不是地址",
  ]) {
    expect(await reaches(url, env("dev", "true"))).toBe(false);
  }
});

test.each([env("dev"), env("staging", "true"), env("production", "true"), env("", "true")])(
  "没开开关，或在预发、生产开了：都只接受 https（%o）",
  async (vars) => {
    for (const url of local) expect(await reaches(url, vars)).toBe(false);
    expect(await reaches("https://example.com/", vars)).toBe(true);
    expect(contractForm({ url: local[0] }, vars)).toEqual({ url: local[0] });
  },
);

test("开发环境交给契约校验和容器的地址写成 https，别的不动", () => {
  const job = {
    a: local[0],
    b: { c: local[1] },
    d: "http://example.com/",
    e: "见 http://localhost/",
  };
  expect(contractForm(job, env("dev", "true"))).toEqual({
    a: "https://127.0.0.1:8787/a",
    b: { c: "https://localhost/a" },
    d: job.d,
    e: job.e,
  });
});
