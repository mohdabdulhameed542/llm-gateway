FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pyproject.toml README.md ./
COPY src/ src/
RUN pip install --no-cache-dir --no-deps . \
    && groupadd --system --gid 10001 gateway \
    && useradd --system --uid 10001 --gid 10001 --no-create-home gateway \
    && mkdir -p /app/data /config \
    && chown 10001:10001 /app/data

USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "-m", "llm_gateway"]
CMD ["--config", "/config/gateway.yaml", "--host", "0.0.0.0"]
