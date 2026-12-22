import dispatch from "../../schema/dispatch.schema.json" with { type: "json" };
import done from "../../schema/done.schema.json" with { type: "json" };
import failed from "../../schema/failed.schema.json" with { type: "json" };
import job from "../../schema/job.schema.json" with { type: "json" };
import progress from "../../schema/progress.schema.json" with { type: "json" };

// 只解释契约用到的关键字。通用校验库多半要在运行时生成代码，Workers 不允许。
// 遇到不认识的关键字直接报错，免得契约加了规则而这里悄悄放过。

export type Schema = boolean | { [keyword: string]: unknown };

const schemas = { dispatch, done, failed, job, progress };

/** 返回第一处不合的位置，全部符合时返回 undefined。只给位置不给值，值可能是地址或令牌。 */
export function validate(name: keyof typeof schemas, value: unknown): string | undefined {
  return check(schemas[name], value);
}

export function check(
  schema: Schema,
  value: unknown,
  root: Schema = schema,
  at = "$",
): string | undefined {
  if (typeof schema === "boolean") return schema ? undefined : at;
  for (const [keyword, rule] of Object.entries(schema)) {
    const bad = apply(keyword, rule, schema, value, root, at);
    if (bad) return bad;
  }
  return undefined;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasType(type: string, value: unknown): boolean {
  switch (type) {
    case "object":
      return isObject(value);
    case "array":
      return Array.isArray(value);
    case "integer":
      return Number.isInteger(value);
    case "null":
      return value === null;
    case "string":
    case "boolean":
    case "number":
      return typeof value === type;
    default:
      throw new Error(`不支持的类型 ${type}`);
  }
}

function apply(
  keyword: string,
  rule: any,
  schema: { [keyword: string]: any },
  value: unknown,
  root: Schema,
  at: string,
): string | undefined {
  const bad = (ok: boolean) => (ok ? undefined : at);
  const length = (test: (n: number) => boolean) =>
    // 按码点数，不按 UTF-16 单元数
    bad(typeof value !== "string" || test([...value].length));
  const size = (test: (n: number) => boolean) => bad(!Array.isArray(value) || test(value.length));
  const number = (test: (n: number) => boolean) => bad(typeof value !== "number" || test(value));

  switch (keyword) {
    case "$schema":
    case "$id":
    case "$defs":
    case "title":
    case "description":
    // then、else 跟着 if 一起处理
    case "then":
    case "else":
      return undefined;
    case "$ref": {
      const name = /^#\/\$defs\/(\w+)$/.exec(rule)?.[1];
      const target = name && (root as any).$defs?.[name];
      if (target === undefined) throw new Error(`找不到引用 ${rule}`);
      return check(target, value, root, at);
    }
    case "type":
      return bad([rule].flat().some((type: string) => hasType(type, value)));
    case "const":
      return bad(value === rule);
    case "enum":
      return bad(rule.includes(value));
    case "pattern":
      return bad(typeof value !== "string" || new RegExp(rule, "u").test(value));
    case "minLength":
      return length((n) => n >= rule);
    case "maxLength":
      return length((n) => n <= rule);
    case "minimum":
      return number((n) => n >= rule);
    case "maximum":
      return number((n) => n <= rule);
    case "exclusiveMinimum":
      return number((n) => n > rule);
    case "minItems":
      return size((n) => n >= rule);
    case "maxItems":
      return size((n) => n <= rule);
    case "uniqueItems":
      return bad(
        !rule ||
          !Array.isArray(value) ||
          new Set(value.map((item) => JSON.stringify(item))).size === value.length,
      );
    case "items":
      return Array.isArray(value)
        ? first(value, (item, i) => check(rule, item, root, `${at}/${i}`))
        : undefined;
    case "required":
      return isObject(value)
        ? first(rule as string[], (name) =>
            Object.hasOwn(value, name) ? undefined : `${at}/${name}`,
          )
        : undefined;
    case "properties":
      return isObject(value)
        ? first(Object.entries<Schema>(rule), ([name, part]) =>
            Object.hasOwn(value, name)
              ? check(part, value[name], root, `${at}/${name}`)
              : undefined,
          )
        : undefined;
    case "additionalProperties":
      // 多出来的字段名由对方随意写，不放进位置里
      return isObject(value)
        ? first(Object.keys(value), (name) =>
            Object.hasOwn(schema.properties ?? {}, name)
              ? undefined
              : check(rule, value[name], root, `${at}/*`),
          )
        : undefined;
    case "allOf":
      return first(rule as Schema[], (part) => check(part, value, root, at));
    case "anyOf":
      return bad((rule as Schema[]).some((part) => !check(part, value, root, at)));
    case "if": {
      const branch = check(rule, value, root, at) ? schema.else : schema.then;
      return branch === undefined ? undefined : check(branch, value, root, at);
    }
    default:
      throw new Error(`不支持的关键字 ${keyword}`);
  }
}

function first<T>(
  items: T[],
  test: (item: T, i: number) => string | undefined,
): string | undefined {
  for (const [i, item] of items.entries()) {
    const found = test(item, i);
    if (found) return found;
  }
  return undefined;
}
