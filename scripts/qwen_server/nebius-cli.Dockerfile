# The Nebius CLI (built for Ubuntu and macOS only) for this Windows PC. nebius_server.py runs it with the repo's
# _local/nebius folder (gitignored: profile, keys) mounted as /root/.nebius, where the CLI keeps its config.
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
RUN curl -sSL https://artifacts.nebius.cloud/cli/install.sh | bash \
    && mv /root/.nebius/bin/nebius /usr/local/bin/nebius && rm -rf /root/.nebius \
    && nebius version
ENTRYPOINT ["nebius"]
