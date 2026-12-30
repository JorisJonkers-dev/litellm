# LiteLLM with the estate's model routes built in, so no deployment mounts configuration, and
# the catalogue sync (catalog/sync.py), which the scheduled catalog Process runs from this
# same image. Digest of 1.114.2 read from ghcr.io on 2026-12-29; Renovate bumps tag and digest.
# 1.109 is the first line with LiteLLM's own opencode_go provider (BerriAI/litellm#48140), which
# config.yaml's OpenCode Go route needs: 1.108.x does not have it.
# The tag names the LiteLLM version, and the shared image build stamps it as the image's
# org.opencontainers.image.version label, which the images lock records. A floating tag such as
# main-stable names no version, so the lock refuses the image.
# LiteLLM ships one image since 1.111 (BerriAI/litellm#43332), and litellm-non_root ends at 1.110.4. The one image runs
# as its own user (65532), which owns its app and migration paths, and HOME is /app.
# Not 1.110.x: it loads prometheus_client before it sets PROMETHEUS_MULTIPROC_DIR, so the metrics port stays empty.
FROM ghcr.io/berriai/litellm:1.116.0@sha256:3da50b8ad7c69c7188b1da1bde3c42f0b60d87abdf4d931a374e916dfc041c31

COPY config/config.yaml /app/config.yaml
# The config's `include` resolves next to it, so the generated deployments land in /app too.
COPY config/models.generated.yaml /app/models.generated.yaml
# The telemetry callback config.yaml's `callbacks` names (module.instance, next to the config).
COPY config/tier_telemetry.py /app/tier_telemetry.py
# The route audit config.yaml's `callbacks` names: counts a plan account reached by a key not marked for it.
COPY config/route_audit.py /app/route_audit.py
# The account spending caps config.yaml's `callbacks` names (read from catalog/routing.json, copied below).
COPY config/account_budget.py /app/account_budget.py
# The free-route limits config.yaml's `callbacks` names (read from catalog/routing.json `free_limits`).
COPY config/free_limits.py /app/free_limits.py
COPY catalog/sync.py catalog/overview.py catalog/routing.json /app/catalog/

# Numeric, so the images lock can record the uid and gid. The process's writablePaths
# (/tmp and /app/.cache, which is HOME's cache) are the only places it writes at runtime.
USER 65532:65532

# Metrics are served by their own process on 4001 (no virtual-key auth, so the Service for it
# is reachable only by the monitoring stack, which the scrape declaration admits).
CMD ["--config", "/app/config.yaml", "--port", "4000", "--host", "0.0.0.0", "--prometheus_metrics_port", "4001"]
