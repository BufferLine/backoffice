FROM python:3.12-slim

# Install WeasyPrint system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libpangocairo-1.0-0 \
    libcairo2 \
    libgdk-pixbuf-2.0-0 \
    libffi-dev \
    shared-mime-info \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies (pyproject.toml reads the version from app/version.py)
COPY pyproject.toml .
COPY app/version.py app/version.py
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

# Copy application code
COPY alembic/ ./alembic/
COPY alembic.ini .
COPY app/ ./app/

# The commit this image is built from, for GET /api/version and `acct version`:
#   BACKOFFICE_COMMIT=$(git rev-parse HEAD) docker compose ... build
ARG BACKOFFICE_COMMIT=""
ENV BACKOFFICE_COMMIT=$BACKOFFICE_COMMIT

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
