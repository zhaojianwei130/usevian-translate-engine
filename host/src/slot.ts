import { callback, type CallbackEvent } from "./callback.ts";
import { contractForm, log, send, tenantBase, type Env } from "./env.ts";
import { validate } from "./schema.ts";
import { relay, type FileSpec } from "./transfer.ts";

export interface Dispatch {
  contract: 1;
  tenant_id: string;
  job_id: string;
}

/** 队列消费者据此决定消息的去留 */
export type Outcome = "accepted" | "discard" | "busy" | "retry";

type RemoteFile = FileSpec & { url: string };
type OutputName = "segments" | "mono" | "dual" | "layout";

interface Job {
  tenant_id: string;
  job_id: string;
  kind: "probe" | "extract" | "render";
  input: RemoteFile;
  segments?: RemoteFile;
  translations?: RemoteFile;
  output_urls?: Partial<Record<OutputName, string>>;
  callback_url: string;
  callback_token: string;
  timeout_ms: number;
}

type Step = "boot" | "download" | "execute" | "poll" | "upload" | "report" | "clean";

/** 存进持久存储的全部进展。每走一步存一次，对象重启后从这里接着做。 */
interface State {
  tenant_id: string;
  job_id: string;
  token: string;
  /** 领到的作业不合契约时没有这一项，此时直接从 report 开始 */
  job?: Job;
  claimed_at: number;
  deadline: number;
  step: Step;
  /** 本步已经搬完几个文件 */
  index: number;
  /** 本步连续失败了几次 */
  attempts: number;
  boot_deadline?: number;
  pages: { done: number; total: number };
  progress_at: number;
  progress_pages: number;
  done?: DonePayload;
  report?: { event: CallbackEvent; payload: unknown };
}

interface DonePayload {
  contract: 1;
  job_id: string;
  kind: string;
  engine_version: string;
  duration_ms: number;
  probe?: unknown;
  outputs?: Partial<Record<OutputName, FileSpec>>;
}

interface ContainerState {
  state: "waiting" | "running" | "done" | "failed";
  done?: number;
  total?: number;
  engine_version?: string;
  outputs?: Partial<Record<OutputName, FileSpec>>;
  probe?: unknown;
  code?: string;
  message?: string;
}

const second = 1_000;
// 契约 9.3 给回调定的间隔，搬文件和访问容器也照用
const retryDelays = [1, 2, 4, 8, 16].map((s) => s * second);
const bootLimit = 60 * second;
const pollInterval = 2 * second;
// 页数没变也隔一阵报一次：系统只能借回调的 409 告诉我们作业已取消
const heartbeat = 10 * second;
const transferLimit = 300 * second;
// 契约规定的 timeout_ms 下限。容器用同一份 Schema 校验，给得更小会被当成不合法的作业
const minTimeout = 60 * second;
const maxJobBytes = 64 * 1024;

/**
 * 交给容器的作业不带签名地址和回调令牌：容器断网，用不到它们，解析的又是客户传来的文件。
 * 容器仍按契约校验整个作业，所以换成格式相同的占位值，而不是删掉。
 */
export function withoutSecrets(job: Job): Job {
  const url = "https://container.invalid/";
  return {
    ...job,
    input: { ...job.input, url },
    ...(job.segments && { segments: { ...job.segments, url } }),
    ...(job.translations && { translations: { ...job.translations, url } }),
    ...(job.output_urls && {
      output_urls: Object.fromEntries(Object.keys(job.output_urls).map((name) => [name, url])),
    }),
    callback_url: `${url}internal/engine/t/${job.tenant_id}`,
    callback_token: "0".repeat(64),
  };
}

/**
 * 一个对象管一个容器，同一时间只做一个作业。对象的名字是固定的几个，
 * 所以并发数就是对象的个数，不需要另外记名额。
 *
 * 队列消费有时限，长作业放在闹钟里推进：每次闹钟只走一步，存好状态再定下一次。
 */
export class EngineSlot {
  private readonly container: Container;
  private readonly storage: DurableObjectStorage;
  private readonly env: Env;
  private claiming = false;

  constructor(ctx: DurableObjectState, env: Env) {
    if (!ctx.container) throw new Error("没有绑定容器");
    this.container = ctx.container;
    this.storage = ctx.storage;
    this.env = env;
    // 对象重启时容器可能还在跑，原来的监视已经失效
    if (this.container.running) this.watch();
  }

  async fetch(request: Request): Promise<Response> {
    const outcome = await this.offer(await request.json<Dispatch>());
    return Response.json({ outcome });
  }

  private async offer(message: Dispatch): Promise<Outcome> {
    // 领取期间对象可以处理别的请求，先占位再等待，免得两条消息同时领到这里
    if (this.claiming) return "busy";
    this.claiming = true;
    try {
      const current = await this.storage.get<State>("job");
      if (!current) return await this.claim(message);
      // 平台放弃重试闹钟后作业会停在原地，借下一次询问把它推起来
      if ((await this.storage.getAlarm()) === null) {
        await this.storage.setAlarm(Date.now() + 30 * second);
      }
      const same = current.tenant_id === message.tenant_id && current.job_id === message.job_id;
      return same ? "accepted" : "busy";
    } finally {
      this.claiming = false;
    }
  }

  private async claim({ tenant_id, job_id }: Dispatch): Promise<Outcome> {
    const note = (level: "info" | "error", code: string) =>
      log(level, { job_id, stage: "claim", code });
    if (!this.env.ENGINE_KEY) {
      note("error", "no_engine_key");
      return "retry";
    }
    let text: string;
    let claimed_at: number;
    try {
      const response = await send(
        `${tenantBase(this.env, tenant_id)}/jobs/${job_id}/claim`,
        this.env,
        {
          method: "POST",
          headers: { "x-engine-key": this.env.ENGINE_KEY },
          signal: AbortSignal.timeout(30 * second),
        },
      );
      claimed_at = Date.now();
      if (response.status !== 200) {
        await response.body?.cancel();
        if (response.status === 404 || response.status === 409) {
          note("info", "not_available");
          return "discard";
        }
        note("error", response.status === 401 ? "unauthorized" : "claim_failed");
        return "retry";
      }
      text = await response.text();
    } catch {
      note("error", "claim_unreachable");
      return "retry";
    }

    let job: Job | undefined;
    try {
      if (text.length <= maxJobBytes) job = JSON.parse(text) as Job;
    } catch {
      // 不是 JSON，按下面没有令牌处理
    }
    const token = job?.callback_token;
    if (typeof token !== "string" || !/^[0-9a-f]{64}$/.test(token)) {
      // 没有令牌就发不了回调。再领只会得到 409，由系统按超时兜底
      note("error", "job_unreadable");
      return "discard";
    }

    const state: State = {
      tenant_id,
      job_id,
      token,
      claimed_at,
      deadline: claimed_at,
      step: "boot",
      index: 0,
      attempts: 0,
      pages: { done: 0, total: 0 },
      progress_at: 0,
      progress_pages: 0,
    };
    const problem = this.inspect(job!, tenant_id, job_id);
    if (problem) {
      this.fail(state, "invalid_job", problem);
    } else {
      state.job = job;
      state.deadline = claimed_at + job!.timeout_ms;
    }
    // 两个写入之间不等待，由平台合成一次提交：不会出现有作业却没有闹钟
    await Promise.all([this.storage.put("job", state), this.storage.setAlarm(Date.now())]);
    note("info", "claimed");
    return "accepted";
  }

  private inspect(job: Job, tenant_id: string, job_id: string): string | undefined {
    const at = validate("job", contractForm(job, this.env));
    if (at) return `作业不合契约：${at}`;
    if (job.tenant_id !== tenant_id || job.job_id !== job_id) return "作业编号与派发消息不同";
    // 令牌只发给自己的系统，不能由作业指定别的去处
    if (job.callback_url !== tenantBase(this.env, tenant_id)) return "回调地址与系统的公网源不符";
    return undefined;
  }

  async alarm(): Promise<void> {
    const state = await this.storage.get<State>("job");
    if (!state) return;
    // 先留一个后备闹钟。这一步做到一半对象被重置时，作业仍会被再次推起来
    await this.storage.setAlarm(Date.now() + 30 * second);
    const before = state.step;
    let delay: number;
    try {
      delay = await this.advance(state);
      state.attempts = 0;
    } catch {
      // 异常里可能带地址或文件内容，不记录。请求是因为到了作业时限被掐断的，报超时而不是再重试
      const timedOut = state.step !== "report" && state.step !== "clean" && this.overdue(state);
      delay = timedOut ? this.fail(state, "timeout", "作业超过时限") : this.retry(state);
    }
    if (before === "clean" && state.attempts === 0) return this.release(state);
    if (state.step !== before) {
      log("info", { ...this.tag(state), code: "enter" });
    }
    if (state.step !== "report" && state.step !== "clean") {
      delay = Math.max(0, Math.min(delay, state.deadline - Date.now()));
    }
    await Promise.all([this.storage.put("job", state), this.storage.setAlarm(Date.now() + delay)]);
  }

  /** 走一步，返回多久后走下一步。抛错表示这一步没成，按间隔重试。 */
  private async advance(state: State): Promise<number> {
    if (state.step === "report") return this.report(state);
    if (state.step === "clean") return this.clean(state);

    const job = state.job!;
    const remaining = state.deadline - Date.now();
    if (remaining <= 0) return this.fail(state, "timeout", "作业超过时限");
    if (state.step === "boot") return this.boot(state);
    if (!this.container.running) return this.fail(state, "internal", "容器意外退出");

    const limit = AbortSignal.timeout(Math.min(remaining, transferLimit));
    const path = `/jobs/${job.job_id}`;
    switch (state.step) {
      case "download": {
        const inputs = [
          { name: "pdf", file: job.input },
          { name: "segments", file: job.segments },
          { name: "translations", file: job.translations },
        ].flatMap(({ name, file }) => (file ? [{ name, file }] : []));
        const { name, file } = inputs[state.index]!;
        const source = await send(file.url, this.env, { signal: limit });
        await relay(source, file, limit, (body) =>
          this.ask(`${path}/input/${name}`, { method: "PUT", body, signal: limit }),
        );
        return this.next(state, inputs.length, "execute");
      }
      case "execute": {
        if (await this.cancelled(state, "process")) return this.go(state, "clean");
        // 进度回调最多要等几秒，回来时可能已经过了时限，过了就不再开始
        if (this.overdue(state)) return this.fail(state, "timeout", "作业超过时限");
        const body = {
          ...withoutSecrets(job),
          timeout_ms: Math.max(minTimeout, Math.floor(state.deadline - Date.now())),
        };
        const response = await this.ask(path, {
          method: "POST",
          headers: {
            "content-type": "application/json",
            // 作业正文有一分钟的下限，容器的看门狗还需要真正的截止时间。
            "x-job-deadline-ms": String(state.deadline),
          },
          body: JSON.stringify(body),
          signal: this.within(state, 30 * second),
        });
        await response.body?.cancel();
        // 409：上次已经开始了，只是没来得及存下来
        if (response.status === 408 || this.overdue(state)) {
          return this.fail(state, "timeout", "作业超过时限");
        }
        if (response.status !== 202 && response.status !== 409) {
          return this.fail(state, "internal", `容器没有接受作业，状态 ${response.status}`);
        }
        return this.go(state, "poll");
      }
      case "poll":
        return this.poll(state, job, path);
      case "upload": {
        if (state.index === 0 && state.attempts === 0) {
          if (await this.cancelled(state, "upload")) return this.go(state, "clean");
          if (this.overdue(state)) return this.fail(state, "timeout", "作业超过时限");
        }
        const urls = Object.entries(job.output_urls ?? {}) as [OutputName, string][];
        const [name, url] = urls[state.index]!;
        const source = await this.ask(`${path}/output/${name}`, { signal: limit });
        const type = name === "mono" || name === "dual" ? "application/pdf" : "application/json";
        await relay(source, state.done!.outputs![name]!, limit, (body) =>
          send(url, this.env, {
            method: "PUT",
            headers: { "content-type": type },
            body,
            signal: limit,
          }),
        );
        if (this.overdue(state)) return this.fail(state, "timeout", "作业超过时限");
        const delay = this.next(state, urls.length, "report");
        if (state.index === 0) this.finish(state);
        return delay;
      }
    }
  }

  private async boot(state: State): Promise<number> {
    if (state.boot_deadline === undefined) {
      if (await this.cancelled(state, "download")) return this.go(state, "clean");
      if (this.overdue(state)) return this.fail(state, "timeout", "作业超过时限");
      state.boot_deadline = Date.now() + bootLimit;
    }
    if (Date.now() >= state.boot_deadline) {
      return this.fail(state, "internal", "容器没有就绪");
    }
    if (!this.container.running) {
      this.container.start({
        image: this.container.images.base!,
        instance: this.env.INSTANCE_TYPE as "standard-3",
        enableInternet: false,
      });
      this.watch();
      return second;
    }
    try {
      const response = await this.ask("/health", { signal: this.within(state, 2 * second) });
      await response.body?.cancel();
      if (response.ok) return this.go(state, "download");
    } catch {
      // 冷启动时端口还没监听，属于正常情况，不算一次失败
    }
    return second;
  }

  private async poll(state: State, job: Job, path: string): Promise<number> {
    const response = await this.ask(path, { signal: this.within(state, 10 * second) });
    // 查询本身也要时间：回答到的时候过了时限，即使容器说做完了也按超时算
    if (this.overdue(state)) {
      await response.body?.cancel();
      return this.fail(state, "timeout", "作业超过时限");
    }
    if (response.status === 404) {
      await response.body?.cancel();
      return this.fail(state, "internal", "容器里没有这个作业");
    }
    const result = await response.json<ContainerState>();
    if (this.overdue(state)) return this.fail(state, "timeout", "作业超过时限");
    switch (result.state) {
      case "running": {
        state.pages = { done: result.done ?? 0, total: result.total ?? 0 };
        const since = Date.now() - state.progress_at;
        const changed = state.pages.done !== state.progress_pages;
        if (since >= (changed ? pollInterval : heartbeat)) {
          if (await this.cancelled(state, "process")) return this.go(state, "clean");
        }
        return pollInterval;
      }
      case "failed":
        return this.fail(state, result.code ?? "internal", result.message ?? "");
      case "done": {
        const names = Object.keys(job.output_urls ?? {}) as OutputName[];
        const done: DonePayload = {
          contract: 1,
          job_id: job.job_id,
          kind: job.kind,
          engine_version: result.engine_version ?? "",
          duration_ms: Date.now() - state.claimed_at,
        };
        if (result.probe !== undefined) done.probe = result.probe;
        if (names.length) {
          // 只报、只传作业要的产物
          done.outputs = Object.fromEntries(names.map((name) => [name, result.outputs?.[name]]));
        }
        const at = validate("done", done);
        if (at) return this.fail(state, "internal", `容器的结果不合契约：${at}`);
        state.done = done;
        // 最后一次查询看到的页数往往还差一点，交产物时不要报成没做完
        state.pages.done = state.pages.total;
        if (names.length) return this.go(state, "upload");
        this.finish(state);
        return this.go(state, "report");
      }
      default:
        return this.fail(state, "internal", "容器没有开始作业");
    }
  }

  private async report(state: State): Promise<number> {
    const { event, payload } = state.report!;
    // 失败时先停掉容器里的作业进程。结果回调连重试可能要几分钟，不能让它一直占着计算和磁盘
    if (event === "failed" && state.attempts === 0) await this.halt(state);
    const status = await callback(this.env, state, event, payload);
    if (status === 401) {
      log("error", { ...this.tag(state), code: "callback_unauthorized" });
    } else if (status !== 409 && (status < 200 || status > 299)) {
      throw new Error("回调没有送达");
    }
    return this.go(state, "clean");
  }

  private async clean(state: State): Promise<number> {
    if (this.container.running) {
      // 销毁实例会连同磁盘一起丢掉，先删一次是为了销毁不成时也不留文件
      await this.halt(state);
      await this.container.destroy();
    }
    return 0;
  }

  /** 让容器停止作业并删掉文件。没回答也不要紧：后面还会销毁整个容器。 */
  private async halt(state: State): Promise<void> {
    if (!this.container.running) return;
    await this.ask(`/jobs/${state.job_id}`, {
      method: "DELETE",
      signal: AbortSignal.timeout(10 * second),
    })
      .then((response) => response.body?.cancel())
      .catch(() => {});
  }

  private overdue(state: State): boolean {
    return Date.now() >= state.deadline;
  }

  /** 访问容器的时限：不超过 limit，也不超过作业剩下的时间。 */
  private within(state: State, limit: number): AbortSignal {
    return AbortSignal.timeout(Math.max(1, Math.min(limit, state.deadline - Date.now())));
  }

  /** 容器收完了才清空状态，清空之后这个对象才会接下一个作业。 */
  private async release(state: State): Promise<void> {
    await Promise.all([this.storage.deleteAlarm(), this.storage.deleteAll()]);
    log("info", { ...this.tag(state), code: "released" });
  }

  private retry(state: State): number {
    const delay = retryDelays[state.attempts++];
    if (delay !== undefined) return delay;
    const code = `${state.step}_abandoned`;
    log("error", { ...this.tag(state), code });
    if (state.step === "report") return this.go(state, "clean");
    // 容器收不掉就一直试，不能带着上一个客户的文件接新作业
    if (state.step === "clean") return retryDelays.at(-1)!;
    return this.fail(state, "internal", `${state.step} 多次重试后仍失败`);
  }

  private go(state: State, step: Step): number {
    state.step = step;
    state.index = 0;
    state.attempts = 0;
    return 0;
  }

  private next(state: State, count: number, step: Step): number {
    state.index += 1;
    return state.index < count ? 0 : this.go(state, step);
  }

  private finish(state: State): void {
    state.report = {
      event: "done",
      payload: { ...state.done!, duration_ms: Date.now() - state.claimed_at },
    };
  }

  private fail(state: State, code: string, message: string): number {
    const payload = (code: string, message: string) => ({
      contract: 1,
      job_id: state.job_id,
      code,
      retryable: code === "timeout" || code === "internal",
      message: [...message].slice(0, 500).join(""),
    });
    let body = payload(code, message);
    if (validate("failed", body)) body = payload("internal", "容器给的错误不合契约");
    state.report = { event: "failed", payload: body };
    log("error", { ...this.tag(state), code: body.code });
    return this.go(state, "report");
  }

  /** 发一次进度，返回作业是否已取消。没送到不重试，也不影响作业。 */
  private async cancelled(
    state: State,
    stage: "download" | "process" | "upload",
  ): Promise<boolean> {
    state.progress_at = Date.now();
    state.progress_pages = state.pages.done;
    let status: number;
    try {
      status = await callback(
        this.env,
        state,
        "progress",
        {
          contract: 1,
          job_id: state.job_id,
          stage,
          pages_done: state.pages.done,
          pages_total: state.pages.total,
        },
        state.deadline,
      );
    } catch {
      return false;
    }
    if (status === 401) log("error", { ...this.tag(state), code: "callback_unauthorized" });
    if (status === 409) log("info", { ...this.tag(state), code: "cancelled" });
    return status === 409;
  }

  private ask(path: string, init: RequestInit): Promise<Response> {
    return this.container.getTcpPort(8080).fetch(`http://container${path}`, init);
  }

  // 平台靠它更新 running；退出的原因可能带有文件内容，不记录
  private watch(): void {
    this.container.monitor().catch(() => {});
  }

  private tag(state: State) {
    return { job_id: state.job_id, stage: state.step, ms: Date.now() - state.claimed_at };
  }
}
