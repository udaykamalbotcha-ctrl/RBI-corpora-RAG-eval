FROM python:3.11-slim

WORKDIR /app

# System libraries needed by common scientific/ML packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Upgrade pip first and install dependencies cleanly in one step
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip setuptools wheel \
    && pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --upgrade google-genai \
    && pip install --no-cache-dir --force-reinstall pydantic pydantic-core

# Copy application code, static frontend, and corpus/eval data
COPY src/ ./src/
COPY web/ ./web/
COPY golden_set/ ./golden_set/
COPY eval/ ./eval/
COPY data/ ./data/

# Pre-warm the cross-encoder & embedding models during build (optional, speeds first boot)
ENV HF_HOME=/app/.cache/huggingface \
    TOKENIZERS_PARALLELISM=false \
    PORT=7860

EXPOSE 7860

CMD ["sh", "-c", "uvicorn src.api:app --host 0.0.0.0 --port ${PORT:-7860}"]
