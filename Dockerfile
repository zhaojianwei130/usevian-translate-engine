# 模型和字体在构建时放进镜像，运行时不联网。构建前把资源放到 assets/cache/，见 README。
FROM python:3.12-slim AS builder
WORKDIR /app
RUN pip install --no-cache-dir uv==0.10.9
COPY requirements.lock ./
# 只装预编译包：现场编译既慢又难复现
RUN uv venv /venv && uv pip install --python /venv/bin/python --no-cache --compile-bytecode --only-binary :all: --require-hashes -r requirements.lock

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
