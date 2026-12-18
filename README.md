# PatientPing — the Boot.dev AWS course, rebuilt with Pulumi

Real AWS infrastructure, provisioned chapter by chapter while retaking the Boot.dev AWS course with [Pulumi](https://www.pulumi.com/) as the infrastructure-as-code tool instead of the AWS console (ClickOps).

## Why this project exists

I originally completed the Boot.dev AWS course in April 2026. This repository is a second pass through the same material with one twist: every resource is defined in Python and deployed with Pulumi. The goal is to revisit the AWS
services themselves while making use of Pulumi IaC.

## Architecture, chapter by chapter

| Chapter | Topic | Resources |
|---|---|---|
| 1 | Cloud Computing | Concepts only — nothing provisioned |
| 2 | Networking — VPCs | VPC (`10.0.0.0/22`), 4 subnets, internet gateway, route tables |
| 3 | EC2 | t3.micro AL2023 instance, key pair, Elastic IP, security group, AMI, launch template, backup instance |
| 4 | RDS | Postgres primary + read replica, private subnet group, security group |
| 5 | IAM + SSM | IAM user, group + membership, EC2 read-only policy, EC2 role + instance profile, `/DATABASE_URL` + `/CMO_NAME` SSM parameters, SSM access policy |
| 6 | CloudWatch | Dashboard, EC2 monitoring role/profile, logs, custom memory/swap metrics, and SNS CPU alarm |
| 7 | Route 53 — DNS | Private hosted zone (`patientping.internal`) attached to the VPC, `www` A record, `blog` CNAME record |
| 8 | S3 — Storage | Public-read bucket auto-named by Pulumi (ownership controls, public access block, ACL, versioning disabled), bucket policy for public `s3:GetObject`, `favicon.ico` object |
| 9–11 | CloudFront, ECS, Lambda | Planned — added as the course progresses |

## Prerequisites

- An AWS account (free tier covers most of the course).
- AWS credentials available to Pulumi (AWS CLI profile or environment variables).
- [Pulumi CLI](https://www.pulumi.com/docs/install/) installed and logged in.
- Python 3.12+ and [uv](https://docs.astral.sh/uv/) — the project manages dependencies with uv.
- `wget` — used to download the course favicon into `assets/` on the first
  `pulumi preview` or `pulumi up`.

## Getting started

1. Install dependencies:

   ```bash
   uv sync
   ```

2. Configure the stack:

   ```bash
   pulumi config set --secret local_ip "$(curl -s ifconfig.me)"
   pulumi config set --secret rds_master_password "your-strong-password"
   pulumi config set --secret alert_email "you@example.com"
   pulumi config set cmo_name "Dr. Strangelove"
   pulumi config set domain_name "patientping.internal"
   pulumi config set www_record_ip "10.0.10.50"
   ```

   - `local_ip` — your public IPv4 address, whitelisted for SSH in the EC2
     security group. Use `curl -4` explicitly because VPNs and dual-stack networks may otherwise return an IPv6 address. Re-run whenever your IP changes.
   - `rds_master_password` — the Postgres master password for RDS.
   - `alert_email` — the email address subscribed to CPU alarm notifications.
     AWS sends a confirmation email before the subscription becomes active.
   - `cmo_name` — the CMO name, stored in the `/CMO_NAME` SSM parameter.
   - `domain_name` — the domain of the private Route 53 hosted zone.
   - `www_record_ip` — the test IP address the `www` A record points to.

3. Preview and deploy:

   ```bash
   pulumi preview
   pulumi up
   ```

4. Connect to the web instance (the SSH key is generated on the first deploy):

   ```bash
   ssh -i ~/.ssh/patientping-key ec2-user@$(pulumi stack output ec2_eip_public_ip)
   ```

5. Deploy the web application server. Run these commands **on the instance**:

   ```bash
   # Install dependencies
   sudo dnf upgrade
   sudo dnf install git nano -y
   curl -LsSf https://astral.sh/uv/install.sh | sh

   # Clone the repo and run the server
   cd ~
   git clone https://github.com/bootdotdev/patientping-web.git
   cd patientping-web

   uv run patientping.py
   ```

   The application normally loads `DATABASE_URL` and `CMO_NAME` from SSM,
   using the AWS region configured by its runtime. The EC2 instance role grants
   access to both parameters.

   Set the region in `patientping.py` to the value of `aws:region` in
   `Pulumi.dev.yaml` (or run `pulumi config get aws:region`) before starting
   the application. If it is left at `us-east-1`, SSM returns
   `invalid parameters: ['/CMO_NAME', '/DATABASE_URL']` because the parameters
   do not exist in that region. The application falls back to `.env` only after
   this SSM lookup fails. If no `.env` file exists yet, that fallback is
   expected and can be ignored; it is not the original parameter error.

   The `.env` file is an optional local fallback for development, not a required
   replacement for SSM. To inspect the stored values on the instance:

   ```bash
   aws ssm get-parameter --name /DATABASE_URL --with-decryption \
     --query Parameter.Value --output text
   aws ssm get-parameter --name /CMO_NAME \
     --query Parameter.Value --output text
   ```

   Add `.env` only when intentionally testing the fallback:

   ```bash
   nano .env
   ```

   ```dotenv
   DATABASE_URL="<database-connection-string>"
   CMO_NAME="<name>"
   ```

   The `.env` fallback is optional. When SSM is configured correctly, no
   `.env` file is required.

6. Connect to the database **from the instance** — the RDS security group
   only accepts connections from the EC2 security group:

   ```bash
   psql -h <endpoint-host> -U postgres -d patientping
   ```

   Get the host from `pulumi stack output rds_instance_endpoint`.

7. Set up the CloudWatch Agent (chapter 6) on the EC2 instance. These
   commands run **on the instance**; use the SSH command from step 4 if needed.

   ```bash
   sudo dnf upgrade -y
   sudo dnf install amazon-cloudwatch-agent -y
   sudo nano /opt/aws/amazon-cloudwatch-agent/etc/patientping-monitoring.json
   ```

   Add this JSON configuration:

   ```json
   {
     "agent": {
       "metrics_collection_interval": 60,
       "run_as_user": "root"
     },
     "logs": {
       "logs_collected": {
         "files": {
           "collect_list": [
             {
               "file_path": "/var/log/patientping.log",
               "log_group_name": "patientping-monitoring",
               "log_stream_name": "{instance_id}"
             }
           ]
         }
       }
     },
     "metrics": {
       "append_dimensions": {
         "AutoScalingGroupName": "${aws:AutoScalingGroupName}",
         "ImageId": "${aws:ImageId}",
         "InstanceId": "${aws:InstanceId}",
         "InstanceType": "${aws:InstanceType}"
       },
       "metrics_collected": {
         "mem": { "measurement": ["mem_used_percent"] },
         "swap": { "measurement": ["swap_used_percent"] }
       }
     }
   }
   ```

   Start the agent with the saved configuration:

   ```bash
   sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
     -a fetch-config -m ec2 -s \
     -c file:/opt/aws/amazon-cloudwatch-agent/etc/patientping-monitoring.json

   sudo systemctl status amazon-cloudwatch-agent --no-pager
   sudo systemctl is-enabled amazon-cloudwatch-agent
   ```

   The instance profile provides the agent with permissions for logs,
   custom metrics, EC2 metadata, and SSM parameters. See
   `components/monitoring.py` for the IAM role and policy configuration.

   If PatientPing is still running, press `Ctrl+C` in its original SSH
   session to stop it. Start it again and write its output to the log file
   collected by the agent:

   ```bash
   cd ~/patientping-web
   PYTHONUNBUFFERED=1 uv run patientping.py 2>&1 |
     sudo tee -a /var/log/patientping.log
   ```

   Verify the setup in the AWS Console:

   - **CloudWatch → Logs → Log groups → `patientping-monitoring`**:
     open the stream named with the instance ID to see application logs.
   - **CloudWatch → Metrics → All metrics → CWAgent**:
     verify `mem_used_percent` and `swap_used_percent`.

   `DB init failed` messages are expected while RDS is stopped or deleted.

8. Confirm the CloudWatch alarm email subscription:

   AWS sends a confirmation email to `alert_email`. Open the message and confirm
   the `patientping-alerts` SNS subscription before relying on alarm
   notifications.

   The `patientping-cpu-alarm` alerts when the EC2 backup instance averages
   more than 20% CPU over a 5-minute period. The alarm publishes notifications
   to the SNS topic for both ALARM and OK states.

9. Verify the DNS records (chapter 7):

    The `patientping.internal` hosted zone is private, so its records resolve
    only from inside the VPC. If you have `dig` locally, this lookup should
    return nothing:

    ```bash
    dig www.patientping.internal +short
    ```

    Now connect to the web instance and run the lookups **on the instance**:

    ```bash
    # From your machine (same SSH command as step 4)
    make connect_to_ec2

    # On the instance
    sudo dnf install bind-utils -y
    dig www.patientping.internal +short
    dig blog.patientping.internal +short
    ```

    `www` returns `10.0.10.50`. `blog` is a CNAME, so it returns
    `www.patientping.internal.` followed by the same IP. The IP is only a test
    value (`www_record_ip`); no server is listening there.

10. Check the favicon in S3 (chapter 8):

    Pulumi downloads the course favicon to `assets/favicon.ico` (if it isn't
    already there) and uploads it to the bucket as `favicon.ico`. The bucket
    policy allows anyone to read objects, so the URL works without
    credentials:

    ```bash
    curl -I "$(pulumi stack output favicon_url)"
    ```

    A `200 OK` with `Content-Type: image/x-icon` confirms the upload. You can
    also open the URL in a browser.

11. Tear everything down when you're done:

    ```bash
    pulumi destroy
    ```

## Project layout

```
├── __main__.py        # Entry point: wires the chapters together, exports outputs
├── config.py          # Stack configuration (env name, secrets)
├── components/
│   ├── networking.py  # Ch 2: VPC, subnets, internet gateway, route tables
│   ├── compute.py     # Ch 3: EC2 instance, key pair, Elastic IP, security group
│   ├── snapshots.py   # Ch 3: AMI and launch template of the web instance
│   ├── backups.py     # Ch 3: backup instance built from the launch template
│   ├── data_plane.py  # Ch 4: RDS Postgres primary + read replica
│   ├── iam.py         # Ch 5: IAM user, group, policies, EC2 role + instance profile
│   ├── secrets.py     # Ch 5: SSM parameters + EC2 SSM access policy
│   ├── monitoring.py  # Ch 6: CloudWatch dashboard, role, profile, and policies
│   ├── dns.py         # Ch 7: Route 53 private hosted zone, A and CNAME records
│   └── storage.py     # Ch 8: S3 bucket, public access, favicon upload
├── assets/            # Downloaded favicon (git-ignored, created on first run)
├── Pulumi.yaml        # Project metadata
└── Pulumi.dev.yaml    # Stack config (region, secrets)
```

## Configuration

| Key | Type | Purpose |
|---|---|---|
| `aws:region` | string | Deployment region — `eu-north-1` |
| `local_ip` | string | Your public IPv4 address, allowed for SSH ingress |
| `rds_master_password` | secret | Postgres master password for RDS; baked into the `/DATABASE_URL` SSM parameter |
| `alert_email` | secret | Email address subscribed to CloudWatch alarm notifications |
| `cmo_name` | string | CMO name stored in the `/CMO_NAME` SSM parameter |
| `domain_name` | string | Domain name of the private Route 53 hosted zone |
| `www_record_ip` | string | Test IP address the `www` A record points to |

## Stack outputs

- `vpc_id`, `vpc_subnets`, `vpc_igw`, `vpc_public_rt`
- `ec2_id`, `ec2_public_sg_id`, `ec2_keypair`, `ec2_eip_public_ip`
- `ec2_ami_id`, `ec2_launch_template_id`, `ec2_backup_id`
- `rds_instance_endpoint`, `rds_replica_instance_endpoint`
- `iam_user_id`, `iam_policy_id`, `iam_group_id`, `iam_user_group_membership`
- `db_url_ssm_parameter_id`, `cmo_name_ssm_parameter_id`
- `cw_dashboard_name`
- `ec2_monitoring_profile_name`
- `ec2_cloudwatch_monitoring_role_name`
- `ec2_cloudwatch_logs_access_policy_name`
- `ec2_cloudwatch_ssm_access_policy_name`
- `ec2_monitoring_alarm_name`
- `ec2_monitoring_alarm_sns_topic_name`
- `ec2_monitoring_alarm_sns_topic_subscription_endpoint`
- `dns_hosted_zone`, `dns_hosted_zone_record`
- `s3_storage_id` (the bucket name), `favicon_url`

Inspect them with `pulumi stack output`.

## A note on cost

RDS (even t3.micro) and Elastic IPs are **not** free tier. The Elastic IP
also bills while the instance is stopped. The Route 53 hosted zone has a
small monthly charge too, and S3 bills (a tiny amount) for storage and
requests. If you're not actively working
through a chapter, run `pulumi destroy` to avoid surprise charges.
