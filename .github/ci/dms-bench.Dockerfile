FROM node:22-bookworm AS node
FROM ubuntu:24.04

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/ /usr/local/lib/node_modules/
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && apt-get update -qq \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
       ca-certificates curl file git build-essential pkg-config python3.12 python3.12-venv python3.12-dev \
       jq mariadb-client libmariadb-dev libmariadb-dev-compat libxml2-dev libxslt1-dev libffi-dev \
       libjpeg-dev zlib1g-dev redis-tools ghostscript tesseract-ocr tesseract-ocr-rus libreoffice-writer \
       xvfb libgtk-3-0t64 libnss3 libgbm1 libasound2t64 xauth fonts-liberation fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && python3.12 -m venv /opt/dms-tools \
    && /opt/dms-tools/bin/python -m pip install --no-cache-dir frappe-bench==5.31.0 \
    && npm install --global yarn@1.22.22 \
    && npm cache clean --force \
    && useradd -u 1001 -m -s /bin/bash frappe \
    && git config --system --add safe.directory /source

ENV PATH=/opt/dms-tools/bin:$PATH CI=true DINEXT_DEPLOY_ENABLED=false DINEXT_NOTIFICATIONS_ENABLED=false \
    DINEXT_DOCS_AGENT_ENABLED=0 DINEXT_WIKI_PUBLISH_ENABLED=0 PYTHONUNBUFFERED=1 \
    YARN_CACHE_FOLDER=/tmp/ci-package-downloads/yarn PIP_CACHE_DIR=/tmp/ci-package-downloads/pip \
    UV_CACHE_DIR=/tmp/ci-package-downloads/uv npm_config_cache=/tmp/ci-package-downloads/npm
USER frappe
WORKDIR /home/frappe
