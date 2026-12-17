# syntax=docker/dockerfile:1
FROM grafana/grafana:11.4.0

COPY --chown=root:root provisioning /etc/grafana/provisioning
COPY --chown=root:root dashboards /dashboards

USER 472
