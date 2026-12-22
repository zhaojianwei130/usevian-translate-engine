# 模型和字体在构建时放进镜像，运行时不联网。构建前把资源放到 assets/cache/，见 README。

# BabelDOC 的排版逻辑在 Rust 模块里，改它只能从源码重编。源码取发布包，改动都在 patches/。
FROM rust:1.100.1-slim AS upstream
RUN apt-get update && apt-get install -y --no-install-recommends patch python3 python3-venv zlib1g-dev && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /maturin && /maturin/bin/pip install --no-cache-dir --only-binary :all: maturin==1.15.0
ADD --checksum=sha256:c60e167d9a67bc6a6c44dc9d2487f40e4e0a76126f1579edd63634ce51abb1d5 https://files.pythonhosted.org/packages/c8/f7/2f5985d792e5ff6539e35e6070874353f0359dc1e240a7869ea84c6e5c3b/babeldoc-0.8.2.tar.gz /tmp/babeldoc.tar.gz
COPY patches/ /patches/
RUN mkdir /src && tar -xzf /tmp/babeldoc.tar.gz -C /src --strip-components 1 && cd /src && for p in /patches/*.patch; do patch -p1 --fuzz=0 < "$p" || exit 1; done
# 每核约占 1 GB 内存，机器小就调低
ARG CARGO_JOBS=2
# 依赖的编译结果留在缓存里；自己的源码先更新时间，免得撤掉补丁后误用旧结果
RUN --mount=type=cache,target=/usr/local/cargo/registry --mount=type=cache,target=/src/rust/target \
    cd /src && find rust -name '*.rs' -not -path 'rust/target/*' -exec touch {} + && \
    CARGO_BUILD_JOBS=$CARGO_JOBS /maturin/bin/maturin build --release --locked --compatibility linux --out /dist

FROM python:3.12-slim AS builder
WORKDIR /app
RUN pip install --no-cache-dir uv==0.10.9
COPY requirements.lock ./
# 只装预编译包：现场编译既慢又难复现
RUN uv venv /venv && uv pip install --python /venv/bin/python --no-cache --compile-bytecode --only-binary :all: --require-hashes -r requirements.lock
COPY --from=upstream /dist/ /dist/
RUN uv pip install --python /venv/bin/python --no-cache --compile-bytecode --no-deps /dist/*.whl && uv pip check --python /venv/bin/python

FROM python:3.12-slim
WORKDIR /app
COPY --from=builder /venv /venv
COPY assets/manifest.json assets/verify.py ./assets/
# 先建用户，复制时就定好属主：事后 chown 会把几百 MB 再存一层
RUN useradd --create-home engine && mkdir /work && chown engine /work
COPY --chown=engine assets/cache/ /home/engine/.cache/babeldoc/
RUN python assets/verify.py /home/engine/.cache/babeldoc
COPY LICENSE NOTICE ./
COPY schema/ ./schema/
COPY engine/ ./engine/
# 每个作业都是新进程，没有字节码就要次次重新编译
RUN python -m compileall -q engine
USER engine
ENV HOME=/home/engine ENGINE_WORK=/work/jobs PYTHONPATH=/app/engine PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/venv/bin:$PATH
EXPOSE 8080
ENTRYPOINT ["python", "-m", "translate_engine.server"]
