# SPDX-FileCopyrightText: Copyright (c) 2018-2026 Almaz Ilaletdinov <a.ilaletdinov@yandex.ru>
# SPDX-License-Identifier: MIT

FROM python:3.15.3-slim as base
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

FROM base as uv
# renovate: datasource=github-releases depName=astral-sh/uv
COPY --from=ghcr.io/astral-sh/uv:0.12.2 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/app/.venv
COPY uv.lock pyproject.toml /app/
RUN uv sync --frozen --no-dev

FROM python:3.15.3-slim as runtime

# Copy only requirements to cache them in docker layer
WORKDIR /app
COPY --from=uv /app/.venv /app/.venv

# Creating folders, and files for a project:
COPY src /app
