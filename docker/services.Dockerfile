FROM python:3.13-slim AS base

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

COPY pyproject.toml ./
COPY src ./src

RUN pip install --upgrade pip && pip install .

# Runs the delayed-poller, reaper, and reconciler housekeeping loops together
# in one lightweight process. See src/mediaq/services/__main__.py.
EXPOSE 9200
CMD ["python", "-m", "mediaq.services"]
