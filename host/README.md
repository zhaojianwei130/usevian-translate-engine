# 引擎宿主 Worker

消费派发队列，向系统领取作业，把文件搬进、搬出断网的容器，再把进度和结果回调给系统。规则见 `../schema/CONTRACT.md`，容器接口见 `../engine/translate_engine/server.py` 顶部。

| 文件              | 内容                                       |
| ----------------- | ------------------------------------------ |
| `src/worker.ts`   | 队列消费：校验消息，找空闲容器，决定去留   |
| `src/slot.ts`     | Durable Object：领取作业，用闹钟一步步推进 |
| `src/transfer.ts` | 流式搬文件，核对字节数和摘要               |
| `src/callback.ts` | 签名和发送回调                             |
| `src/schema.ts`   | 只支持本契约所用关键字的 Schema 校验       |
| `src/env.ts`      | 配置、地址限制、日志                       |

## 怎么工作

固定有 `MAX_CONCURRENT` 个对象，名为 `slot-0`、`slot-1`……每个管一个容器，同一时间只做一个作业。队列消息逐个询问，都忙就退回队列，30 秒后再来。某个对象出错时跳过它问下一个，记 `slot_unreachable`。

接下消息的对象去领取作业，存好之后才确认消息，然后按下面的步骤走。每次闹钟只走一步，走完存一次，所以对象重启后接着做，不会再领一次：

```
boot 启动容器 → download 取输入 → execute 开始 → poll 查询 → upload 交产物 → report 回调 → clean 收容器
```

- 每一步失败按 1、2、4、8、16 秒重试。仍不行就报 `internal`；回调送不到则记录后放弃。
- 作业时限管到每个请求：访问容器的时限不超过剩下的时间，进度回调之后、确认完成之前都再查一次。容器取内部请求头 `x-job-deadline-ms`（领取时算出的截止时间，Unix 毫秒）与正文 `timeout_ms` 两者中较早的时限，避免剩余时间被契约下限拉长。
- 报失败之前先让容器停掉作业，不等回调送完才收。
- 作业存储里有签名地址和令牌，`clean` 之后全部清空。容器收不掉时一直重试，期间不接新作业。
- 平台最多重试一条消息 100 次。到第 90 次时换一条新消息重新排队，避免被丢弃。
- 日志只有 `job_id`、`stage`、`code`、`ms`、`count`。`unauthorized`、`callback_unauthorized`、`no_engine_key`、`*_abandoned` 应当设报警。

## 配置

| 名字               | 含义                                                                    |
| ------------------ | ----------------------------------------------------------------------- |
| `ENGINE_KEY`       | 密钥，领取作业用。`wrangler secret put` 写入，不进仓库                  |
| `SYSTEM_ORIGIN`    | 系统的公网源。仓库里是占位值。作业的 `callback_url` 与它不符时拒绝执行  |
| `MAX_CONCURRENT`   | 同时运行的容器数。调小时，正在做的作业会做完                            |
| `INSTANCE_TYPE`    | 容器规格                                                                |
| `ALLOW_LOCAL_HTTP` | `"true"` 时允许 `http://127.0.0.1` 和 `http://localhost`，只在 dev 有效 |

`wrangler.jsonc` 的顶层是 dev，预发和生产要写 `--env staging`、`--env production`。

## 本机联调

`pnpm dev` 用真正的宿主代码在本机跑作业，只把容器、存储和队列换成 docker、内存和一个 HTTP 端口。先在仓库根目录构建镜像 `usevian-translate-engine:dev`。

```sh
SYSTEM_ORIGIN=http://127.0.0.1:8797 pnpm dev
# 相当于队列里来了一条派发消息
curl -H 'content-type: application/json' -d '{"contract":1,"tenant_id":"…","job_id":"…"}' http://127.0.0.1:8799/
```

`ENGINE_KEY` 默认是 `local-dev-only`，`MAX_CONCURRENT` 默认 1。和正式环境有两点不同：本机要映射端口，容器没有断网；进程重启后进行中的作业不会接着做。只用可公开的样本。

## 检查

```sh
pnpm install --offline
pnpm typecheck
pnpm test
pnpm format:check
```

用例里的系统、容器和平台都是桩，时间由闹钟推进。
