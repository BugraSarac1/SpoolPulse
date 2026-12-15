# SpoolPulse — lightweight image for home servers (Raspberry Pi / NAS / Linux box)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    BAMBU_DATA_DIR=/app/data \
    HOST=0.0.0.0 \
    PORT=8000 \
    NO_BROWSER=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY run.py .

# The SQLite database, thumbnails and uploads live here: mount it as a volume
VOLUME ["/app/data"]
EXPOSE 8000

RUN useradd --create-home --uid 1000 bambu && mkdir -p /app/data && chown -R bambu /app
USER bambu

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

CMD ["python", "run.py"]
