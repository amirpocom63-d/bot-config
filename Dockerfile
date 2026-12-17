# Production image. Contains NO secrets: .env is excluded by .dockerignore.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install dependencies first so the layer is cached between deploys.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 appuser

COPY . .
RUN chown -R appuser:appuser /app
USER appuser

# Long polling worker: exactly ONE replica (see railway.json).
CMD ["python", "-m", "bot.main"]
