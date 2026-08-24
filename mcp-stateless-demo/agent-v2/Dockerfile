FROM python:3.12-slim@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    STATIC_DIR=/app/ui

WORKDIR /app
COPY common/demo_common /app/demo_common
COPY common/constraints-v2.txt /tmp/constraints.txt
COPY ui /app/ui
COPY agent-v2/pyproject.toml /tmp/agent/pyproject.toml
COPY agent-v2/src /tmp/agent/src
RUN pip install --no-cache-dir --constraint /tmp/constraints.txt /tmp/agent

USER 65532:65532
EXPOSE 8080
CMD ["uvicorn", "stateless_demo_agent.api:app", "--host", "0.0.0.0", "--port", "8080"]
