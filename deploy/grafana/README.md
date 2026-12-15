# Otto's Grafana

A Grafana Cloud stack (free tier) showing `otto-prod` from CloudWatch: one data source, an `Otto`
folder, and the **Otto · production** dashboard, all in Terraform. Nothing runs on the server for
it: Grafana queries CloudWatch directly, through a read-only role it assumes
(`deploy/terraform/grafana_access.tf`), so no AWS keys are stored in Grafana.

The dashboard (`dashboards/otto-prod.json.tftpl`):

| Row | Panels |
|---|---|
| Now | CPU, memory, disk, CPU credits |
| Server | CPU and credits, memory and disk, network |
| App | error lines, worker jobs per hour (Logs Insights over `/otto/prod`), log volume by container |
| Logs | the latest 50 error lines |

It refreshes every 5 minutes: each refresh is a few CloudWatch API calls, which cost money past the
free tier's million a month, so keep it slow.

## Setting it up

1. **A stack.** Sign up at grafana.com (free), and note the stack's URL (`https://<name>.grafana.net`)
   and its ID: **Connections → Data sources → Add → CloudWatch → Authentication provider: Grafana
   Assume Role** shows it as the *External ID*, with Grafana's AWS account ID beside it. Don't save
   that data source: Terraform makes it.
2. **The role.** In `deploy/terraform/terraform.tfvars`, set `grafana_external_id` to the stack's
   ID (and `grafana_aws_account_id`, if the page shows a different account than the default), then
   `terraform apply` there.
3. **A token.** In Grafana: **Administration → Users and access → Service accounts → Add**, role
   Editor, then **Add service account token**. Keep it in your shell only:

   ```bash
   export GRAFANA_AUTH=glsa_...
   ```

4. **Apply.** Set `grafana_url` in `terraform.tfvars`, then:

   ```bash
   cd deploy/grafana
   terraform init
   terraform plan -out=tfplan && terraform apply tfplan
   terraform output dashboard_url
   ```

## Changing the dashboard

Edit it in Grafana, then **Share → Export → Export for sharing externally: off → Save to file**,
and copy the panels into `dashboards/otto-prod.json.tftpl`. Put the four `${...}` placeholders
back where the data source UID, instance ID and log group appear, and apply. The file is the
source of truth: an edit made only in the UI is overwritten on the next apply.
