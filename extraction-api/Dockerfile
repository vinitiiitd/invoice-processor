FROM python:3.12-slim-bookworm AS dependencies

WORKDIR /build
COPY requirements.lock ./
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.lock

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app

WORKDIR /app
COPY requirements.lock ./
COPY --from=dependencies /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.lock && rm -rf /wheels

COPY models.py config.py confidence.py validate.py extract_pdf.py main.py llm_fallback.py source_evidence.py ./
COPY database.py duplicate_detect.py match_decide.py decision_service.py ./
COPY workflow_api.py dashboard_api.py ./
COPY runtime_secrets.py accuracy.py ./
COPY nvidia_fallback.py ./
COPY static ./static
COPY test_fixtures/vendor_allowlist.json test_fixtures/po_dataset.json test_fixtures/gr_dataset.json ./test_fixtures/
RUN mkdir -p /app/uploads && chown app:app /app/uploads
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
