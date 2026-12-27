FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[hosted]"
# The public demo is the same image with HANDOFF_APP=handoff.demo:create_demo.
ENV PORT=8080 HANDOFF_APP=handoff.server:create_server
RUN useradd --system --no-create-home handoff
USER handoff
CMD ["sh", "-c", "exec uvicorn --factory ${HANDOFF_APP} --host 0.0.0.0 --port ${PORT}"]
