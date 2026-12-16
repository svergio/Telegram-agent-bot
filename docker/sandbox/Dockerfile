FROM python:3.11-slim-bookworm

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        cmake \
        curl \
        fd-find \
        g++ \
        gcc \
        git \
        gnupg \
        jq \
        make \
        nodejs \
        npm \
        ripgrep \
        sqlite3 \
        unzip \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /usr/share/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/* \
    && (command -v fdfind >/dev/null && ln -sf "$(command -v fdfind)" /usr/local/bin/fd || true)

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
    seaborn \
    httpx \
    aiohttp \
    scikit-learn \
    ruff \
    mypy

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
COPY entrypoint.sh /usr/local/bin/sandbox-entrypoint.sh
RUN chown sandbox:sandbox /home/sandbox/.serena/serena_config.yml \
    && chmod 755 /opt/serena_oneshot.py \
    && chmod 755 /usr/local/bin/sandbox-entrypoint.sh

WORKDIR /workspace

USER sandbox
ENV HOME=/home/sandbox \
    UV_CACHE_DIR=/opt/uv-cache \
    XDG_CACHE_HOME=/opt/uv-cache \
    PATH="/usr/local/bin:/home/sandbox/.local/bin:${PATH}" \
    SANDBOX_GIT_USER_NAME="CEC Code Agent" \
    SANDBOX_GIT_USER_EMAIL="369844411+CEC-AgentBot@users.noreply.github.com" \
    SANDBOX_GIT_COAUTHOR="Adamant Agent <369844411+CEC-AgentBot@users.noreply.github.com>"

ENTRYPOINT ["/usr/local/bin/sandbox-entrypoint.sh"]
CMD ["sleep", "infinity"]
