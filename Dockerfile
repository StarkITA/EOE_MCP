# EVE ESI MCP server
#
# Code lives in /app; everything that must persist (config.yaml, tokens.json,
# facilities.json, sde_cache/) lives in /data, which you mount as a volume.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EVE_CALLBACK_BIND_HOST=0.0.0.0 \
    FASTMCP_HOST=0.0.0.0

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY eve_esi ./eve_esi
COPY cli.py mcp_server.py ./
RUN pip install --no-cache-dir .

RUN useradd --create-home --uid 1000 eve \
    && mkdir -p /data && chown eve:eve /data
USER eve
WORKDIR /data
VOLUME ["/data"]

# 8182: SSO login callback (only during `eve-esi login`)
# 8000: SSE transport (only with `eve-mcp --transport sse`)
EXPOSE 8182 8000

# Default: MCP server over stdio. Run with `docker run -i`.
CMD ["eve-mcp"]
