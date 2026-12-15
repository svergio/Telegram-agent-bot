FROM python:3.11-slim-bookworm

USER root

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
        unzip \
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
    fpdf2 \
    duckdb \
    plotly \
    pytest \
    scipy \
    tabulate \
    seaborn

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

ENV UV_TOOL_BIN_DIR=/usr/local/bin \
    UV_TOOL_DIR=/opt/uv-tools \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_CACHE_DIR=/opt/uv-cache \
    XDG_CACHE_HOME=/opt/uv-cache \
    PATH="/usr/local/bin:${PATH}"

# Serena (Python 3.13 via uv) + language servers for offline sandbox (network_mode:none at runtime).
RUN mkdir -p /opt/uv-python /opt/uv-tools /opt/uv-cache \
    && uv python install 3.13 \
    && uv tool install -p 3.13 serena-agent \
    && uv tool install -p 3.13 pyright \
    && uvx -p 3.13 --from pyright==1.1.403 pyright-langserver --help >/dev/null \
    && serena --help >/dev/null \
    && chmod -R a+rX /opt/uv-python /opt/uv-tools /opt/uv-cache \
    && chmod -R a+rX /usr/local/bin/serena /usr/local/bin/serena-agent /usr/local/bin/pyright /usr/local/bin/uvx || true

RUN npm install -g typescript@5.9.3 typescript-language-server@4.3.4 \
    || npm install -g --unsafe-perm typescript typescript-language-server \
    || true

RUN useradd -m -u 1000 -s /bin/bash sandbox \
    && mkdir -p /home/sandbox/.serena \
    && chown -R sandbox:sandbox /home/sandbox \
    && chown -R root:root /opt/uv-tools /opt/uv-python /opt/uv-cache \
    && chmod -R a+rX /opt/uv-tools /opt/uv-python /opt/uv-cache \
    && chmod -R a+rwX /opt/uv-cache

COPY serena_config.yml /home/sandbox/.serena/serena_config.yml
COPY serena_oneshot.py /opt/serena_oneshot.py
RUN chown sandbox:sandbox /home/sandbox/.serena/serena_config.yml \
    && chmod 755 /opt/serena_oneshot.py

WORKDIR /workspace

USER sandbox
ENV HOME=/home/sandbox \
    UV_CACHE_DIR=/opt/uv-cache \
    XDG_CACHE_HOME=/opt/uv-cache \
    PATH="/usr/local/bin:/home/sandbox/.local/bin:${PATH}"

CMD ["sleep", "infinity"]
