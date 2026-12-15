# Otto's AWS, in Terraform

Everything production uses in AWS: the server (`otto-prod`), its security group and instance role,
the backup bucket and its IAM user, the budget, and the monitoring (CloudWatch logs, the agent,
alarms, a dashboard). The Cloudflare Tunnel, Tailscale, Vercel and the GitHub App are set up
outside AWS (docs/deploy.md).

| File | What |
|---|---|
| `compute.tf` | `otto-prod` (t3.small) and `otto-no-inbound` |
| `iam.tf` | the server's role: Session Manager, plus the CloudWatch agent's policy |
| `backups.tf` | the pg_dump bucket and the `otto-backup` user |
| `budget.tf` | `otto-monthly` |
| `monitoring.tf` | log group, error metric, agent (through SSM), 7 alarms → email, dashboard |
| `ci.tf` | GitHub OIDC and the read-only `otto-terraform-plan` role |
| `grafana_access.tf` | the read-only role Grafana Cloud assumes (`deploy/grafana`) |
| `imports.tf` | adopts what was made by hand on launch day |

Not here on purpose: `otto-sandbox-test`, the account's other budgets, and access keys (their
secrets would end up in the state).

## First run (once)

You need Terraform 1.10 or newer and an admin profile (not the root user's keys):
`export AWS_PROFILE=otto AWS_REGION=ap-south-1`.

1. The state bucket. Terraform can't make the bucket that holds its own state, so:

   ```bash
   aws s3api create-bucket --bucket taufi-otto-tfstate --region ap-south-1 \
     --create-bucket-configuration LocationConstraint=ap-south-1
   aws s3api put-bucket-versioning --bucket taufi-otto-tfstate \
     --versioning-configuration Status=Enabled
   aws s3api put-public-access-block --bucket taufi-otto-tfstate --public-access-block-configuration \
     BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
   ```

2. `budget_amount_usd` in `terraform.tfvars`: the amount `otto-monthly` already has
   (`aws budgets describe-budget --account-id 029006056484 --budget-name otto-monthly`).

3. Plan, and read it:

   ```bash
   cd deploy/terraform
   terraform init
   terraform plan -out=tfplan
   ```

   The 11 `import` lines adopt existing resources. Expect **no destroy and no replace**: the
   server and the bucket have `prevent_destroy`, so a plan that would replace either one fails
   rather than run. Expected changes:
   - tags added (`Project`, `ManagedBy`, `Repo`) to the imported resources
   - new: the CloudWatch policy on the role, the log group, metric filter, agent config and its two
     SSM associations, SNS topic and subscription, 7 alarms, the dashboard, the OIDC provider and
     the plan role

   Anything else in place (the budget's notifications, the bucket's encryption) means the console
   differed from this code: fix the code to match, unless the change is wanted.

4. `terraform apply tfplan`. It waits up to 10 minutes for the CloudWatch agent to install.

5. Confirm the subscription: AWS emails `hello@taufi.dev` once ("AWS Notification - Subscription
   Confirmation"). No alarm emails arrive until that link is clicked.

6. CI: set the repo **variable** `AWS_PLAN_ROLE_ARN` to `terraform output -raw github_plan_role_arn`.
   From then on, every pull request touching `deploy/terraform/` gets a plan in its job summary.

7. Only now switch the stack's logs to CloudWatch: add `-f docker-compose.cloudwatch.yml` after
   `-f docker-compose.prod.yml` in `deploy/aws/deploy.sh` and in the `otto.service` unit that
   `deploy/aws/bootstrap.sh` writes (re-run it on the server), then deploy. The containers need the
   role's new policy and the `/otto/prod` group to start, so never before the apply.

## Day to day

Change the `.tf` files in a pull request, read CI's plan, merge, then `terraform plan -out=tfplan`
and `terraform apply tfplan` from your machine. `terraform fmt -recursive` before committing.
