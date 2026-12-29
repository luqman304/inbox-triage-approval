FROM python:3.11-slim AS model
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
# The search model becomes part of the image, so the service starts without downloading anything.
RUN pip install --no-cache-dir -e '.[build]' && python -m triage.light /model

FROM python:3.11-slim AS app
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -e . && useradd --create-home app
COPY --from=model /model /model
ENV SEARCH_MODEL_FOLDER=/model
COPY config ./config
COPY scripts ./scripts
RUN mkdir -p data && chown app data
USER app
EXPOSE 8000
# One process on purpose: the background worker runs inside it.
CMD ["uvicorn", "triage.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

# The public demo: python -m demo.live. Not for clients.
FROM app AS demo
COPY sandbox ./sandbox
COPY tests/emails.json ./tests/emails.json
COPY demo ./demo
USER root
RUN python -m compileall -q src sandbox demo && mkdir ready && chown app ready
USER app
# What a slow server would have to compute at every start.
RUN python -m demo.known
ENV PORT=10000
EXPOSE 10000
CMD ["python", "-m", "demo.live"]
