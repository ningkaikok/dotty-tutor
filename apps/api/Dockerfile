FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_PROJECT_ENVIRONMENT=/app/apps/api/.venv \
    PATH="/app/apps/api/.venv/bin:$PATH"

WORKDIR /app/apps/api

# poppler 提供 PDF 页面预览，Cairo 提供受限 SVG 栅格化，FFmpeg 输出动画视频，
# Noto CJK 固定中文字体回退；uv 提供与 CI/本地一致的精确锁安装。
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils ffmpeg libcairo2 fonts-noto-cjk fonts-dejavu-core \
    && test -s /usr/share/doc/ffmpeg/copyright \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.12.5

COPY apps/api/pyproject.toml apps/api/uv.lock ./
RUN uv sync --frozen --no-dev

RUN groupadd --system dotty \
    && useradd --system --gid dotty --home-dir /app --shell /usr/sbin/nologin dotty \
    && mkdir -p /data/uploads \
    && chown -R dotty:dotty /app /data

COPY --chown=dotty:dotty apps/api /app/apps/api
COPY --chown=dotty:dotty scripts/seed_demo_bundle.py /app/scripts/seed_demo_bundle.py
COPY --chown=dotty:dotty examples/demo-pack/manifest.json /app/examples/demo-pack/manifest.json

USER dotty

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/api/health', timeout=3)" || exit 1

# This image contains the API only. Run Ollama, MinerU and Qwen3-TTS as
# separate services and configure their URLs/commands through the environment.
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "1"]
EXPOSE 8010
