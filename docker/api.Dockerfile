FROM python:3.13-slim AS base

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

COPY pyproject.toml ./
COPY src ./src

RUN pip install --upgrade pip && pip install .

EXPOSE 8000
CMD ["uvicorn", "mediaq.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
