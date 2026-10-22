# Amy-WorkspAIce Hub: one small container that installs and runs the suite's apps.
# It needs the Docker socket (-v /var/run/docker.sock:/var/run/docker.sock) to manage them.

# ---- frontend build ----
FROM node:22-alpine AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run build

# ---- hub ----
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AMY_DATA_DIR=/data AMY_STATIC_DIR=/app/static
WORKDIR /app
COPY backend/ /app/backend/
RUN pip install --no-cache-dir /app/backend
COPY --from=frontend /src/dist /app/static
# Runs as root: talking to the Docker socket needs it (the socket's group differs per host).
EXPOSE 8480
LABEL net.unraid.docker.icon="https://raw.githubusercontent.com/Amy-WorkspAIce/brand/main/logos/amy-workspaice-app-icon-512.png" \n      net.unraid.docker.webui="http://[IP]:[PORT:8480]/"
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8480/health')"
CMD ["python", "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8480", "--no-access-log"]
