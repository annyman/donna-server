FROM python:3.13-slim
# Every time Donna handles is local time, so it has to know the zone in TZ.
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .
# The web UI is looked for next to the calendar, where `donna-server web` puts it.
ENV DONNA_DB=/data/donna.db DONNA_SITE=/data/web XDG_CONFIG_HOME=/config PYTHONUNBUFFERED=1
RUN mkdir -p /data /config/donna && chown -R 1000:1000 /data /config
USER 1000:1000
VOLUME /data
HEALTHCHECK --interval=1m --timeout=15s --start-period=10s CMD ["donna-server", "status"]
CMD ["donna-server"]
