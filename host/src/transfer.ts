export interface FileSpec {
  bytes: number;
  sha256: string;
}

// 默认的读法每次只给 4 KiB 左右，50 MiB 要往返一万多次；自带缓冲区一次能取满
const readSize = 256 * 1024;

export function hex(bytes: ArrayBuffer): string {
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * 边读边写边算摘要，内存里只留当前一小块。字节数、摘要不符或 deliver 失败都抛错。
 * 定长流让运行时发出 Content-Length：签名上传地址和容器都不接受分块传输。
 */
export async function relay(
  source: Response,
  file: FileSpec,
  signal: AbortSignal,
  deliver: (body: ReadableStream) => Promise<Response>,
): Promise<void> {
  if (source.status !== 200 || !source.body) {
    await source.body?.cancel();
    throw new Error("读取失败");
  }
  const reader = source.body.getReader({ mode: "byob" });
  const fixed = new FixedLengthStream(file.bytes);
  const writer = fixed.writable.getWriter();
  const digest = new crypto.DigestStream("SHA-256");
  const hash = digest.getWriter();

  const pump = async () => {
    let bytes = 0;
    while (true) {
      const { done, value } = await reader.read(new Uint8Array(readSize));
      if (done) break;
      bytes += value.byteLength;
      if (bytes > file.bytes) throw new Error("字节数不符");
      await Promise.all([hash.write(value), writer.write(value)]);
    }
    if (bytes !== file.bytes) throw new Error("字节数不符");
    await hash.close();
    if (hex(await digest.digest) !== file.sha256) throw new Error("摘要不符");
    // 摘要对了才结束请求体，尽量不让接收方把坏文件当成完整的
    await writer.close();
  };
  const push = async () => {
    const response = await deliver(fixed.readable);
    await response.body?.cancel();
    if (!response.ok) throw new Error("写入失败");
  };
  // 一头断开后，另一头可能永远等下去，所以时限要能直接结束等待
  const aborted = new Promise<never>((_, reject) => {
    const stop = () => reject(new Error("传输超时"));
    if (signal.aborted) stop();
    else signal.addEventListener("abort", stop, { once: true });
  });

  try {
    await Promise.race([Promise.all([pump(), push()]), aborted]);
  } catch (error) {
    // 三头都要放开，否则对端会一直等剩下的字节
    digest.digest.catch(() => {});
    for (const end of [reader.cancel(), writer.abort(error), hash.abort(error)]) {
      end.catch(() => {});
    }
    throw error;
  }
}
