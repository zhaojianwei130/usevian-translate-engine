import { createHash } from "node:crypto";

// Node 没有这两个 Workers 专有的流，按官方说明的行为补上，只供测试使用

class DigestStream extends WritableStream<Uint8Array> {
  readonly digest: Promise<ArrayBuffer>;

  constructor(algorithm: string) {
    const hash = createHash(algorithm.replace("-", "").toLowerCase());
    const { promise, resolve, reject } = Promise.withResolvers<ArrayBuffer>();
    super({
      write: (chunk) => void hash.update(chunk),
      close: () => resolve(new Uint8Array(hash.digest()).buffer),
      abort: (reason) => reject(reason),
    });
    this.digest = promise;
  }
}

class FixedLengthStream extends TransformStream<Uint8Array, Uint8Array> {
  constructor(expected: number) {
    let seen = 0;
    super({
      transform(chunk, controller) {
        seen += chunk.byteLength;
        if (seen > expected) throw new TypeError("写入超过定长");
        controller.enqueue(chunk);
      },
      flush() {
        if (seen !== expected) throw new TypeError("写入少于定长");
      },
    });
    lengths.set(this.readable, expected);
  }
}

/** 请求体的定长。真实运行时据此发出 Content-Length，用例据此断言没有用分块传输。 */
export const lengths = new WeakMap<object, number>();

Object.assign(crypto, { DigestStream });
Object.assign(globalThis, { FixedLengthStream });
