# Otto's Grafana

Grafana OSS, self-hosted in the compose stack (`deploy/compose/docker-compose.grafana.yml`), with
everything it shows defined in this folder:

| Path | What |
|---|---|
| `provisioning/datasources/cloudwatch.yml` | the CloudWatch data source, signed in with the server's instance role (no keys) |
| `provisioning/dashboards/otto.yml` | loads every JSON in `dashboards/` into an **Otto** folder |
| `dashboards/otto-prod.json` | the **Otto · production** dashboard |

The dashboard has 11 panels:

| Row | Panels |
|---|---|
| Now | CPU, memory, disk, CPU credits |
| Server | CPU and credits, memory and disk, network |
| App | error lines, worker jobs per hour and log volume by container (Logs Insights over `/otto/prod`) |
| Logs | the latest 50 error lines |

It refreshes every 5 minutes. Each refresh is a few CloudWatch API calls, which are billed past
the free tier's million a month, so keep it slow.

## Running it

It needs, from `deploy/terraform`: the role's `grafana-cloudwatch-read` policy and the instance's
metadata hop limit of 2 (Docker containers are one hop further from the metadata service than the
host). Then, on the server:

1. Add `GRAFANA_ADMIN_PASSWORD` to `deploy/compose/.env`. Grafana stores it the first time it
   starts; change it later in Grafana itself (or `grafana cli admin reset-admin-password`).
2. Start it:

   ```bash
   cd /opt/otto/deploy/compose
   docker compose -f docker-compose.prod.yml -f docker-compose.grafana.yml up -d grafana
   ```

3. Open `http://otto-prod:3000` from a device on your tailnet and sign in as `admin`.

Memory: its 192 MB limit takes the stack's limits to about 1.8 GB of the server's 2 GB. Limits are
ceilings, not reservations, and the server has 2 GB of swap, but watch the memory panel.

To run it with the rest of the stack, add `-f docker-compose.grafana.yml` to the compose commands
in `deploy/aws/deploy.sh` and in the `otto.service` unit `deploy/aws/bootstrap.sh` writes.

## Changing the dashboard

The files are the source of truth: the UI can't save over a provisioned dashboard. Edit a copy in
Grafana (**Save as**), then **Export → Export as JSON** (not "for sharing externally"), replace
`dashboards/otto-prod.json` with it, set its `uid` back to `otto-prod`, and deploy. Grafana picks
up the file within a minute.

Locally, without AWS, the same files load into any Grafana:

```bash
docker run --rm -p 3000:3000 \
  -v "$PWD/deploy/grafana/provisioning:/etc/grafana/provisioning:ro" \
  -v "$PWD/deploy/grafana/dashboards:/var/lib/grafana/dashboards:ro" \
  grafana/grafana:13.2.0
```

(The panels stay empty there: no AWS credentials.)
