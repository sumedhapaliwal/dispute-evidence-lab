# Workbench and API. The default image has no model libraries and calls no external service.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

ENV PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1
RUN pip install --no-cache-dir uv==0.11.16
WORKDIR /app

# "--extra api" by default; add "--extra llm" to include the provider SDK.
ARG EXTRAS="--extra api"
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev $EXTRAS

COPY app ./app
COPY configs ./configs
COPY results ./results
COPY .streamlit ./.streamlit

RUN useradd --create-home --uid 10001 lab && mkdir /data && chown lab:lab /data
USER lab
ENV PATH="/app/.venv/bin:$PATH" \
    DISPUTE_LAB_DB=/data/workspace.db
VOLUME /data
EXPOSE 8002 8502
CMD ["dispute-lab", "serve", "--host", "0.0.0.0"]
