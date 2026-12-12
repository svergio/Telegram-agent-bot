# Example self-build Jupyter Lab for analytics + jupyter-mcp-tools.
# Not a published product image — customize as needed.
FROM quay.io/jupyter/scipy-notebook:latest

USER root
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
  && mkdir -p /home/jovyan/.ipython/profile_default/startup \
  && chown -R ${NB_UID}:${NB_GID} /home/jovyan/.ipython

COPY --chown=${NB_UID}:${NB_GID} ipython_startup/00-duckdb.py \
  /home/jovyan/.ipython/profile_default/startup/00-duckdb.py

USER ${NB_UID}
WORKDIR /home/jovyan/work

ENV JUPYTER_ENABLE_LAB=yes \
    DUCKDB_PATH=/home/jovyan/work/analytics.duckdb

EXPOSE 8888
