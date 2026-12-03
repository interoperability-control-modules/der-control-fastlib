# grid-signals container.
#
# Builds on derhost-base:local (docker/server/Dockerfile, --target base):
# Python and the installed derhost package, no docker group. Copies only the
# agent's three package directories from its own checkout (the named build
# context agent_src, see build.sh), so the checkout's own `config` and
# `config_example` files never enter the image; the only config is the
# key-free config.example.json below. The Electricity Maps key is never baked
# in: it arrives as a compose secret file (see docker-compose.yml).
# volttron is never installed: it would switch the agent's import guard to a
# path fastlib's compatibility shim does not cover.

FROM derhost-base:local

USER root

WORKDIR /agent

COPY requirements.txt ./requirements.txt
RUN /app/.venv/bin/pip install -r requirements.txt \
    && rm requirements.txt \
    && chmod -R a+rX /app/.venv

COPY --from=agent_src --chown=root:root grid_signals_agent ./grid_signals_agent
COPY --from=agent_src --chown=root:root price_signal ./price_signal
COPY --from=agent_src --chown=root:root co2_signal ./co2_signal
COPY --chown=root:root config.example.json ./config.json
RUN chmod -R a+rX /agent

ARG AGENT_REVISION=unknown
LABEL org.opencontainers.image.revision=${AGENT_REVISION}

USER derhost

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python3", "-c", "import sys; sys.exit(0 if b'start-legacy.py' in open('/proc/1/cmdline','rb').read() else 1)"]

CMD ["python3", "/app/start-legacy.py", "--agent-dir", "/agent", "--module", "grid_signals_agent.agent", "--config", "config.json", "--identity", "der.grid_signals", "--debug"]
