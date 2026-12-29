# Azubi-Werkbank container image (see deploy/KUBERNETES.md).
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE cli.py ./
COPY app ./app
COPY locales ./locales
RUN pip install --no-cache-dir . \
    && useradd --uid 10001 --no-create-home werkbank

ENV WERKBANK_CONFIG=/etc/werkbank/config.yaml \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8000
CMD ["werkbank", "serve"]
