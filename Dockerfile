# EVE ESI MCP server
#
# Code lives in /app; everything that must persist (config.yaml, tokens.json,
# facilities.json, sde_cache/) lives in /data, which you mount as a volume.
#
# By default the server speaks MCP Streamable HTTP on port 8000 at /mcp, meant
# to sit behind a reverse proxy. Set EVE_MCP_AUTH_TOKEN (or, if the proxy does
# authentication, EVE_MCP_ALLOW_NO_AUTH=1). For stdio, run `eve-mcp --transport stdio`.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EVE_MCP_TRANSPORT=streamable-http \
    EVE_MCP_HOST=0.0.0.0 \
    EVE_MCP_PORT=8000 \
    EVE_CALLBACK_BIND_HOST=0.0.0.0 \
    EVE_DASHBOARD_HOST=0.0.0.0 \
    EVE_DASHBOARD_PORT=8001

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY eve_esi ./eve_esi
COPY dashboard ./dashboard
COPY cli.py mcp_server.py ./
RUN pip install --no-cache-dir .

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh && mkdir -p /data

# The entrypoint starts as root only to fix /data ownership, then runs the
# server as PUID:PGID (default 1000:1000).
ENV PUID=1000 PGID=1000 HOME=/data
WORKDIR /data
VOLUME ["/data"]

# 8000: MCP over HTTP (plus /health and the SSO callback)
# 8001: web dashboard (`eve-dashboard`, see docker-compose.yml)
# 8182: only for `eve-esi login` with a local callback server
EXPOSE 8000 8001 8182

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"EVE_MCP_PORT\",\"8000\")}/health', timeout=4)" || exit 1

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["eve-mcp"]
