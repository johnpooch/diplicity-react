# Base stage: Install dependencies and set up the app
FROM python:3.14-slim AS base

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

# Set the working directory
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    curl \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Install dependencies
COPY ./requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application code
COPY . /app/

# Expose the port the app runs on
EXPOSE 8000

# Development stage: Default user
FROM base AS development

# Use the default root user for development
USER root

RUN pip install --no-cache-dir -r requirements.txt -r dev_requirements.txt

EXPOSE 8000

# Production stage: Use gunicorn
FROM base AS production

# Install gunicorn
RUN pip install gunicorn

# Create a non-root user
RUN useradd -ms /bin/bash appuser

# Collect static files and set permissions
RUN DJANGO_SECRET_KEY=collectstatic-build-only python manage.py collectstatic --noinput && chown -R appuser:appuser /app

# Copy and set up entrypoint script
COPY --chmod=755 ./entrypoint.sh /entrypoint.sh

# Switch to non-root user
USER appuser

ARG GIT_SHA
ENV GIT_SHA=$GIT_SHA

ENTRYPOINT ["/entrypoint.sh"]
