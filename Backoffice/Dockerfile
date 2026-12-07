# Pinned by digest, not just tag: GitHub-hosted runners are ephemeral (no local Docker
# layer cache persists between workflow runs), so the *only* cross-run cache is the ACR
# `:buildcache` registry cache. If the mutable "3.11-slim" tag silently repoints to a new
# digest between builds, every layer after this FROM misses cache — even on the "fast path"
# where requirements.txt/Dockerfile didn't change — because BuildKit's cache key chains from
# the base image. Pinning makes the base image byte-identical across builds until bumped here.
# Refresh periodically for security patches:
#   docker pull python:3.11-slim && docker inspect --format='{{index .RepoDigests 0}}' python:3.11-slim
# digest as of 2026-08-21:

# OPS-6 / SEC-16: the default image has NO sshd and runs as an unprivileged user.
# Break-glass SSH (Azure Portal / `az webapp ssh`, which logs in as root) needs a different build:
#   docker build --build-arg ENABLE_SSH_SERVER=true ...
# See docs/runbooks/operations/container-ssh-access.md.
ARG ENABLE_SSH_SERVER=false

FROM python:3.11-slim@sha256:9c900dea9e8fb7e16277c179b555cc72d29a352dbc33cff48ad5a0412fd5bfc7 AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# System dependencies for building Python packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libpq-dev curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy and install Python dependencies
COPY requirements.txt ./
# Install without cache to save space, and use --no-cache-dir
# Install CPU-only PyTorch first to avoid downloading 4-5GB of CUDA libraries
# (Azure App Service doesn't have GPU support, so CUDA is never used)
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && \
    pip install --no-cache-dir -r requirements.txt

# Quarto CLI for the P&B Progress report build (OPS-7). Baked into the image instead of being
# downloaded as root at every container start. Own stage so curl/ca-certificates never reach the
# runtime image.
FROM python:3.11-slim@sha256:9c900dea9e8fb7e16277c179b555cc72d29a352dbc33cff48ad5a0412fd5bfc7 AS quarto
ARG QUARTO_VERSION=1.6.42
# sha256 of quarto-${QUARTO_VERSION}-linux-amd64.deb (from the release's quarto-${QUARTO_VERSION}-checksums.txt).
# NEEDS-USER: fill in (or pass --build-arg QUARTO_SHA256=...; the deploy workflow reads the
# QUARTO_SHA256 repository variable). When empty the build only warns; when set a mismatch fails the build.
ARG QUARTO_SHA256=""
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    curl -fsSL -o /tmp/quarto.deb \
      "https://github.com/quarto-dev/quarto-cli/releases/download/v${QUARTO_VERSION}/quarto-${QUARTO_VERSION}-linux-amd64.deb"; \
    if [ -n "${QUARTO_SHA256}" ]; then \
      echo "${QUARTO_SHA256}  /tmp/quarto.deb" | sha256sum -c -; \
    else \
      echo "WARNING: QUARTO_SHA256 is not set - the Quarto .deb was NOT checksum-verified" >&2; \
    fi; \
    dpkg-deb -x /tmp/quarto.deb /tmp/extract; \
    mkdir -p /opt/quarto; \
    cp -a /tmp/extract/opt/quarto/. /opt/quarto/; \
    rm -rf /tmp/quarto.deb /tmp/extract

# Final stage - minimal runtime image
# Same pinned digest as the builder stage above (see comment there) — keep them in sync.
FROM python:3.11-slim@sha256:9c900dea9e8fb7e16277c179b555cc72d29a352dbc33cff48ad5a0412fd5bfc7 AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FLASK_CONFIG=production \
    FLASK_APP="run:app" \
    HOME=/app \
    XDG_CACHE_HOME=/tmp/.cache \
    MPLCONFIGDIR=/tmp/matplotlib \
    PATH="/opt/quarto/bin:${PATH}" \
    PB_QUARTO_EXE=/opt/quarto/bin/quarto

# Only runtime dependencies (no build tools, no download clients, no ssh)
# Include WeasyPrint system dependencies: Cairo, Pango, GDK-PixBuf, and related libraries
# Also include fonts for proper PDF text rendering
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    libcairo2 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf-2.0-0 \
    libffi8 \
    shared-mime-info \
    fonts-dejavu-core \
    fonts-liberation \
    fontconfig \
    && rm -rf /var/lib/apt/lists/*

# Unprivileged runtime user (fixed uid/gid so volume ownership is predictable).
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
RUN chown app:app /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY --from=quarto /opt/quarto /opt/quarto

# Copy application code
COPY --chown=app:app . /app

# Extract translatable strings from source and compile .mo so the image carries
# a complete messages.pot plus a working baseline catalog. At boot the entrypoint
# rebuilds the catalogs from translation_string; these baked files are what the
# app falls back to if that rebuild cannot run.
USER app
RUN python scripts/i18n/extract_update_translations.py --compile
USER root

# Ensure static files are properly accessible
RUN mkdir -p /app/app/static && \
    chmod -R 755 /app/app/static

# Linux has no system Tajawal/Open Sans/Montserrat. Register the bundled TTFs
# with fontconfig so WeasyPrint can resolve them if @font-face is missed
# (Windows desktops often have Tajawal installed, which hid that gap locally).
RUN mkdir -p /usr/local/share/fonts/upr-visuals && \
    cp /app/app/static/fonts/Tajawal-Regular.ttf \
       /app/app/static/fonts/Tajawal-Bold.ttf \
       /app/app/static/fonts/OpenSans-Regular.ttf \
       /app/app/static/fonts/OpenSans-Bold.ttf \
       /usr/local/share/fonts/upr-visuals/ && \
    cp /app/plugins/upr/fonts/Montserrat-Regular.ttf \
       /app/plugins/upr/fonts/Montserrat-Bold.ttf \
       /usr/local/share/fonts/upr-visuals/ && \
    fc-cache -f

# Writable runtime directories for the unprivileged user: persistent uploads and the Flask
# instance folder (logs, plugin state).
RUN mkdir -p /data/uploads /app/instance && \
    chown -R app:app /data/uploads /app/instance && \
    chmod 755 /data/uploads

# Entrypoint script (runs migrations at container startup, not at build time).
# SSH is opt-in twice: the SSH build variant (ENABLE_SSH_SERVER=true) AND ENABLE_SSH=true at runtime.
# No root password and no host keys are baked into the image; docker/start-ssh.sh creates them when
# sshd is enabled. See docs/runbooks/operations/container-ssh-access.md.
COPY --chown=app:app entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# ---------------------------------------------------------------------------
# Variant selected by --build-arg ENABLE_SSH_SERVER (default false).
# ---------------------------------------------------------------------------
# Default: no sshd, runs as the unprivileged `app` user.
FROM runtime-base AS final-false
USER app

# SSH variant: root (sshd + Azure's SSH proxy require it) with openssh-server installed.
FROM runtime-base AS final-true
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server \
    && mkdir -p /run/sshd \
    && rm -f /etc/ssh/ssh_host_* \
    && rm -rf /var/lib/apt/lists/*
COPY sshd_config /etc/ssh/sshd_config
COPY docker/azure-ssh-profile.sh /etc/profile.d/azure-ssh.sh
RUN chmod +x /etc/profile.d/azure-ssh.sh \
    && printf '%s\n' \
       '# Azure App Service SSH defaults (fallback when shell is not a login shell)' \
       '[ -f /etc/profile.d/azure-ssh.sh ] && . /etc/profile.d/azure-ssh.sh' \
       >> /root/.bashrc
USER root
EXPOSE 2222

FROM final-${ENABLE_SSH_SERVER} AS final

ARG ASSET_VERSION=""
ARG GIT_SHA=""
ARG RELEASE_VERSION=""
# Latest GitHub release tag at build time (deploy workflow); admin UI / update check only.
ARG LATEST_RELEASE_TAG=""

EXPOSE 5000

# Liveness only (no DB): App Service ignores HEALTHCHECK and uses its own probe, but docker /
# compose / local runs get a real signal. start-period covers entrypoint migrations (~45s+).
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=3 \
    CMD ["python", "-c", "import os,sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:%s/health/live' % os.environ.get('PORT','5000'), timeout=4).status == 200 else 1)"]

# Set version identifiers last so they don't invalidate cached layers above.
# APP_VERSION = semver from GitHub releases/latest (CI). RELEASE_VERSION = image tag stream (e.g. v1.7).
ENV ASSET_VERSION=${ASSET_VERSION} \
    GIT_SHA=${GIT_SHA} \
    RELEASE_VERSION=${RELEASE_VERSION} \
    APP_VERSION=${LATEST_RELEASE_TAG}

# Always run our entrypoint first (so migrations happen even if Azure overrides the command)
ENTRYPOINT ["/app/entrypoint.sh"]
