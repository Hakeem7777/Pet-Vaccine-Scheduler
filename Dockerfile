# Unified Dockerfile for Vaccine Scheduler (Frontend + Backend)
# Builds React frontend and serves it via Django/WhiteNoise

# ============================================
# Stage 1: Build Frontend
# ============================================
FROM node:20-slim AS frontend-builder

WORKDIR /frontend

# Copy package files first for better caching
COPY vaccine-scheduler-frontend/package*.json ./

# Install dependencies
RUN npm ci --only=production=false

# Copy frontend source
COPY vaccine-scheduler-frontend/ ./

# Build the frontend with production API URL (relative path for same-origin)
ARG VITE_STAGING_GA4_ID
ENV VITE_STAGING_GA4_ID=${VITE_STAGING_GA4_ID}
ARG VITE_PAYPAL_CLIENT_ID
ARG VITE_CLOUDFLARE_ACCOUNT_ID
ARG VITE_CLOUDFLARE_B2C_VIDEO_ID
ARG VITE_CLOUDFLARE_B2B_VIDEO_ID
ARG VITE_SUPPORT_EMAIL
ARG VITE_SALES_EMAIL
ENV VITE_API_BASE_URL=/api
ENV VITE_SUPPORT_EMAIL=${VITE_SUPPORT_EMAIL:-support@petvaxcalendar.com}
ENV VITE_SALES_EMAIL=${VITE_SALES_EMAIL:-sales@petvaxcalendar.com}
ENV VITE_PAYPAL_CLIENT_ID=${VITE_PAYPAL_CLIENT_ID}
ENV VITE_CLOUDFLARE_ACCOUNT_ID=${VITE_CLOUDFLARE_ACCOUNT_ID}
ENV VITE_CLOUDFLARE_B2C_VIDEO_ID=${VITE_CLOUDFLARE_B2C_VIDEO_ID}
ENV VITE_CLOUDFLARE_B2B_VIDEO_ID=${VITE_CLOUDFLARE_B2B_VIDEO_ID}
RUN npm run build

# ============================================
# Stage 2: Production Backend + Frontend Static
# ============================================
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV DJANGO_SETTINGS_MODULE=config.settings.production

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY vaccine-scheduler/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install WhiteNoise for serving static files
RUN pip install --no-cache-dir whitenoise

# Copy backend project files
COPY vaccine-scheduler/ .

# Defense-in-depth: remove sensitive files that may have been copied
RUN rm -f .env .env.local && rm -rf .git .svn .hg

# Copy built frontend to staticfiles/frontend directory
COPY --from=frontend-builder /frontend/dist /app/frontend_build

# Create directories for data persistence
RUN mkdir -p /app/db /app/data /app/llm_context /app/staticfiles

# Create non-root user for security
RUN adduser --disabled-password --gecos '' appuser && \
    chown -R appuser:appuser /app

USER appuser

# Collect static files (Django admin, DRF, etc.)
RUN python manage.py collectstatic --noinput --clear 2>/dev/null || true

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD curl -f http://localhost:8000/api/health/ || curl -f http://localhost:8000/api/auth/login/ || exit 1

# Run migrations and start server
CMD python manage.py migrate --noinput && \
    (python manage.py load_vaccines || true) && \
    gunicorn --bind 0.0.0.0:${PORT:-8000} --workers ${GUNICORN_WORKERS:-2} --timeout ${GUNICORN_TIMEOUT:-120} --access-logfile - --access-logformat '%(m)s %(U)s %(s)s %(D)sus' --error-logfile - config.wsgi:application
