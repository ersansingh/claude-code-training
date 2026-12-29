# syntax=docker/dockerfile:1.7
# Image for merchandising-assistant: the web workload by default; the worker and the jobs run the
# same image with another command. Build from the repository root:
#   docker build -f apps/merchandising-assistant/Dockerfile -t merchandising-assistant:dev .
# Runtime contract: monorepo-conventions.md §6 (port 8000, /health, UID 10001, read-only root FS).
# The stand-ins package (stub model, stub identity, simulators) is not in the image (SC-36).
# It needs a uv.lock that lists this app: run `./gradlew uvLock` first.
# Implements: T-140, NFR-07, SC-17, SC-36

# Base images and the certificate bundle are pinned by digest. Update them deliberately: read the new
# digest from the registry (docker buildx imagetools inspect) and the bundle's sha256sum.
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS build
COPY --from=ghcr.io/astral-sh/uv:0.13@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Workspace metadata first, so dependency layers are cached until the lock changes.
COPY pyproject.toml uv.lock ./
COPY libs/ libs/
COPY apps/merchandising-assistant/ apps/merchandising-assistant/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package merchandising-assistant
# Image content check: the build fails if a stand-in reached the environment.
RUN /app/.venv/bin/python -c "import importlib.util as u, sys; sys.exit(u.find_spec('merchandising_assistant_standins') is not None)"

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS runtime
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
# Certificate authorities of Amazon RDS, for verify-full database TLS (PGSSLROOTCERT in the chart).
ADD --chmod=0444 --checksum=sha256:90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem /etc/ssl/rds/global-bundle.pem
WORKDIR /app
COPY --from=build --chown=10001:10001 /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001
EXPOSE 8000
# No HEALTHCHECK here: the same image runs the worker and jobs, which listen on nothing.
# Kubernetes and Compose define a probe per workload.
CMD ["python", "-m", "merchandising_assistant.server"]
