# Unused by the live deploy, which runs python:3.12-slim as root, bind-mounts /app,
# and loads the environment through a wrapper on the host.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY dls-presence/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && mkdir -p /data \
    && chown 1000:1000 /data
COPY dls-presence/*.py ./
COPY dls-brain/dls/ ./dls/
COPY dls-brain/dls2rt/ ./dls2rt/
USER 1000:1000
CMD ["python", "dls_presence.py"]
