import { readdirSync, readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { sign } from "../src/callback.ts";
import { check, type Schema } from "../src/schema.ts";

const root = `${import.meta.dirname}/../../schema`;
const read = (path: string) => JSON.parse(readFileSync(`${root}/${path}`, "utf8"));
const names = readdirSync(`${root}/vectors/documents`).map((f) => f.replace(".json", ""));

test("向量覆盖八种 JSON", () => {
  expect(names).toHaveLength(8);
});

for (const name of names) {
  const schema: Schema = read(`${name}.schema.json`);
  const { valid, invalid } = read(`vectors/documents/${name}.json`);
  test.each<{ name: string; data: unknown }>(valid)(`${name} 合法：$name`, ({ data }) => {
    expect(check(schema, data)).toBeUndefined();
  });
  test.each<{ name: string; data: unknown }>(invalid)(`${name} 不合法：$name`, ({ data }) => {
    expect(check(schema, data)).toMatch(/^\$/);
  });
}

test("遇到不认识的关键字报错，不悄悄放过", () => {
  expect(() => check({ multipleOf: 2 }, 3)).toThrow("不支持的关键字");
});

const signatures = read("vectors/signatures.json");
const tokens = new Map<string, string>(
  signatures.tokens
    .filter((t: any) => t.tenant_id === "tn_example")
    .map((t: any) => [t.job_id, t.callback_token]),
);

test.each<any>(signatures.callbacks.filter((c: any) => c.verdict === "ok"))(
  "签名与向量一致：$name",
  async ({ job_id, timestamp, path, body, signature }) => {
    expect(await sign(tokens.get(job_id)!, timestamp, path, body)).toBe(signature);
  },
);
