FROM python:3.11-slim

WORKDIR /app

ENV MALLOC_ARENA_MAX=2 \
    ARROW_DEFAULT_MEMORY_POOL=system

RUN apt-get update && apt-get install -y --no-install-recommends \
    libexpat1 \
    libgeos-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p static data/overlays && \
    mv index.html ui_workspace.js up_layer.js static/ && \
    mv gurgaon_* harera_* haryana_* harsac_* khasra_* master_plan_raster.png overlay_config.json up_wms_calibration.json data/ 2>/dev/null || true && \
    cp data/master_plan_raster.png data/overlay_config.json data/overlays/ 2>/dev/null || true && \
    curl -fL "https://github.com/himanshukathuriacivil-debug/hr-up-land-portal/releases/download/v1.0/gurgaon_khasras.parquet" \
    -o data/overlays/gurgaon_khasras.parquet

EXPOSE 7860
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-7860} --limit-concurrency 20"]
