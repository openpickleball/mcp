# Images are pinned by tag and digest. Dependabot updates the digests. Both
# Python stages use the same one, because the second runs the first's packages.

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-cache

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
# The container listens on every address of its own. Its port decides who can
# reach it.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0
# The server installs nothing, so the image has nothing to install with.
RUN /usr/local/bin/python3.13 -m pip uninstall --yes --root-user-action=ignore pip \
    && rm -r /usr/local/lib/python3.13/ensurepip
WORKDIR /app
# Owned by root, so the server's user cannot change its own code.
COPY --from=build /app/.venv .venv
COPY LICENSE ./
COPY open_mcp open_mcp
USER 10001:10001
EXPOSE 8080
CMD ["python", "-m", "open_mcp"]
