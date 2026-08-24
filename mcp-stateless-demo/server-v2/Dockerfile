FROM python:3.12-slim@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app
COPY common/demo_common /app/demo_common
COPY common/constraints-v2.txt /tmp/constraints.txt
COPY server-v2/pyproject.toml /tmp/server/pyproject.toml
COPY server-v2/src /tmp/server/src
RUN pip install --no-cache-dir --constraint /tmp/constraints.txt /tmp/server

USER 65532:65532
EXPOSE 8080
CMD ["uvicorn", "stateless_mcp_server.main:app", "--host", "0.0.0.0", "--port", "8080"]
