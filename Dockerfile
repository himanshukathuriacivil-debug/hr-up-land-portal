FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libexpat1 \
    libgeos-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p data/overlays && \
    curl -fL "https://github.com/himanshukathuriacivil-debug/hr-up-land-portal/releases/download/v1.0/gurgaon_khasras.parquet" \
    -o data/overlays/gurgaon_khasras.parquet

EXPOSE 7860
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-7860}"]
