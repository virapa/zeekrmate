# syntax=docker/dockerfile:1
FROM grafana/grafana:11.4.0

COPY --chown=root:root provisioning /etc/grafana/provisioning
COPY --chown=root:root dashboards /dashboards

USER 472

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD wget -q --spider http://127.0.0.1:3000/api/health || exit 1
