FROM python:3.11-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        curl \
        g++ \
        gcc \
        git \
        jq \
        nodejs \
        npm \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    requests \
    beautifulsoup4 \
    pandas \
    matplotlib \
    numpy \
    pydantic \
    openpyxl \
    python-docx \
    pypdf \
    reportlab \
    fpdf2

RUN useradd -m -u 1000 -s /bin/bash sandbox

WORKDIR /workspace

USER sandbox

CMD ["sleep", "infinity"]
