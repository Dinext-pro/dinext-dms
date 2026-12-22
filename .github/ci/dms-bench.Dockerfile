FROM dms-ci-toolchain

USER root
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends jq ghostscript tesseract-ocr tesseract-ocr-rus libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*
USER frappe
