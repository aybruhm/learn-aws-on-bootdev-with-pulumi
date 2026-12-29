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
| 8 | S3 — Storage | Bucket auto-named by Pulumi (ownership controls, all public access blocked, private ACL, versioning disabled), `favicon.ico` object |
| 9 | CloudFront — CDN | Distribution in front of the bucket with origin access control, bucket policy allowing only the distribution to read objects, signed URLs (public key + key group), cache invalidation, `cdn` CNAME record in the private hosted zone |
| 10 | ECS, ECR, ALB | ECR repository (`patientping-ecs`) with the `code/` image built and pushed by `awsx.ecr.Image`, ECS task + execution IAM roles and policies, CloudWatch log group (`/ecs/patientping-ecs`), ECS cluster, Fargate task definition and service, internet-facing ALB with target group and HTTP listener, ALB external/internal security groups with explicit egress rules, plus a local Docker build and HTTP smoke test of the container on apply |
| 11 | Lambda + API Gateway | Lambda function (`patientping-ip-function`, Python 3.14, handler `lambda_function.lambda_handler`) packaged from `code/lambda_function.py` via `AssetArchive`, IAM execution role with `AWSLambdaBasicExecutionRole`, API Gateway HTTP API (`patientping-ip-api`) with an `AWS_PROXY` integration, `$default` route and `$default` stage, and `lambda:InvokeFunction` permission |

## Prerequisites

- An AWS account (free tier covers most of the course).
- AWS credentials available to Pulumi (AWS CLI profile or environment variables).
- [Pulumi CLI](https://www.pulumi.com/docs/install/) installed and logged in.
- Python 3.14+ and [uv](https://docs.astral.sh/uv/) — the project manages dependencies with uv.
- [Docker](https://docs.docker.com/get-docker/) with the `buildx` plugin, running locally — chapter 10 builds and smoke-tests `code/` locally during `pulumi up`, and `awsx.ecr.Image` builds and pushes the `linux/amd64` image to ECR.
- `wget` — used to download the course favicons into `assets/` on the first
  `pulumi preview` or `pulumi up`.
- `openssl` — used to generate the CloudFront signing keys in `keys/` on the
  first `pulumi preview` or `pulumi up`.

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

    Pulumi downloads the course favicons to `assets/` (if they aren't already
    there) and uploads the active one to the bucket as `favicon.ico`. The
    bucket blocks all public access and its policy only lets the CloudFront
    distribution read objects, so direct S3 requests are refused, including
    listing the bucket:

    ```bash
    BUCKET="$(pulumi stack output s3_storage_id)"
    REGION="$(pulumi config get aws:region)"
    curl -I "https://$BUCKET.s3.$REGION.amazonaws.com/favicon.ico"  # 403
    curl -I "https://$BUCKET.s3.$REGION.amazonaws.com/"             # 403
    ```

    The favicon is served through CloudFront instead (step 11).

11. Serve the favicon through CloudFront (chapter 9):

    The distribution only accepts **signed URLs**. Unsigned requests to
    `cdn_favicon_url` return `403`:

    ```bash
    curl -I "$(pulumi stack output cdn_favicon_url)"  # 403
    ```

    On the first run, Pulumi generates an RSA key pair in `keys/`
    (`private_key.pem` and `public_key.pem`, git-ignored) and registers the
    public key with CloudFront in a key group. Every `pulumi up` exports a
    fresh `favicon_signed_url`, valid for 45 seconds:

    ```bash
    pulumi up
    curl -I "$(pulumi stack output favicon_signed_url)"  # 200, image/x-icon
    ```

    To sign a URL yourself, with any expiry, use the private key and the
    CloudFront public key ID:

    ```bash
    aws cloudfront sign \
      --url "$(pulumi stack output cdn_favicon_url)" \
      --key-pair-id "$(pulumi stack output cdn_public_key_id)" \
      --private-key file://keys/private_key.pem \
      --date-less-than "$(date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%SZ)"
    ```

    **Caching and invalidation.** CloudFront caches the favicon for up to an
    hour (`default_ttl` 3600). Request the same signed URL twice and the
    second response shows `x-cache: Hit from cloudfront`. To watch the cache
    in action:

    1. Deploy with the old favicon block in `__main__.py`, then run the
       validation script. It signs a URL, requests it twice, prints the
       `etag` and `x-cache` headers, and checks that the second request is a
       cache hit:

       ```bash
       uv run python -m utils.validations
       ```
    2. Comment out the old favicon block, uncomment the new one, and run
       `pulumi up`. S3 now holds the new favicon.
    3. Every `pulumi up` also invalidates `/favicon.ico` after the upload
       finishes and waits for the invalidation to complete, so the next
       request is a `Miss` that fetches the new favicon (new `etag`).

    The `cdn.patientping.internal` CNAME in the private hosted zone points at
    the distribution's domain, so it only resolves from inside the VPC.

12. Confirm the ECS deployment with ALB works (chapter 10). `pulumi up`
    builds `code/` for `linux/amd64`, pushes the image to the
    `patientping-ecs` ECR repository, and updates the ECS service behind the
    ALB. During the update phase of `pulumi up` (skipped in preview), Pulumi
    also builds the image locally, runs a detached container on port 8000,
    checks that `GET /` returns `Hello from the container!`, and removes the
    container.

    Confirm the ECS deployment with ALB works by checking that you get
    "Hello from the container! From Dr. Strangelove." when you navigate to the
    ALB DNS name:

    ```bash
    ALB_DNS="$(pulumi stack output alb_dns_name)"
    curl "http://$ALB_DNS"
    # Hello from the container! From Dr. Strangelove.
    ```

    If the request returns a `503`, the task is still starting or failing
    health checks. Check the service and the `/ecs/patientping-ecs` CloudWatch
    log group (7-day retention):

    ```bash
    CLUSTER="$(pulumi stack output ecs_cluster_name)"
    aws ecs describe-services --cluster "$CLUSTER" --service patientping-service \
      --query 'services[0].{desired:desiredCount,running:runningCount,events:events[0:3]}'
    aws logs tail /ecs/patientping-ecs --follow
    ```

    The container reads `/CMO_NAME` from SSM with the task role; the execution
    role lets Fargate pull the image from ECR and write logs. The tasks run in
    the public subnets with public IPs so they can reach ECR, CloudWatch Logs,
    and SSM through the internet gateway without a NAT gateway. The ALB listens
    on port 80 and forwards to the target group on port 8000.

13. Confirm the Lambda function and API Gateway work (chapter 11).

    Pulumi packages `code/lambda_function.py` into the Lambda deployment
    package with `AssetArchive`, creates the `patientping-ip-function`
    function (Python 3.14, handler `lambda_function.lambda_handler`),
    attaches `AWSLambdaBasicExecutionRole` to its execution role, and adds
    the `patientping-ip-api` HTTP API with an `AWS_PROXY` integration,
    `$default` route, and `$default` stage.

    Confirm the API Gateway works with Lambda by opening the
    `api_gateway_url` from the `lambda_function` stack output in a browser.
    It should say "Your IP address is: <ip address>":

    ```bash
    pulumi stack output lambda_function
    # {
    #   "api_gateway_url": "https://<api-id>.execute-api.eu-north-1.amazonaws.com",
    #   "arn": "arn:aws:lambda:eu-north-1:<account>:function:patientping-ip-function",
    #   "id": "patientping-ip-function"
    # }
    ```

    The handler extracts the client IP from the API Gateway proxy event
    (`requestContext.http.sourceIp` with payload format 2.0, falling back to
    `requestContext.identity.sourceIp` or `X-Forwarded-For`), logs it to
    `/aws/lambda/patientping-ip-function` in CloudWatch Logs, and returns it
    as plain text.

14. Tear everything down when you're done:

    ```bash
    pulumi destroy
    ```

## Project layout

```
├── __main__.py        # Entry point: wires the chapters together, exports outputs
├── config.py          # Stack configuration (env name, secrets)
├── components/
│   ├── networking.py  # Ch 2: VPC, subnets, internet gateway, route tables
│   │                  # Ch 10: ALB external/internal security groups
│   │                  # Ch 11: API Gateway HTTP API, Lambda integration, route, stage
│   ├── compute.py     # Ch 3: EC2 instance, key pair, Elastic IP, security group
│   │                  # Ch 10: ECR repository/image, ECS cluster/task/service, ALB
│   │                  # Ch 11: Lambda IP function packaged from code/lambda_function.py
│   ├── snapshots.py   # Ch 3: AMI and launch template of the web instance
│   ├── backups.py     # Ch 3: backup instance built from the launch template
│   ├── data_plane.py  # Ch 4: RDS Postgres primary + read replica
│   ├── iam.py         # Ch 5: IAM user, group, policies, EC2 role + instance profile
│   │                  # Ch 10: ECS task and execution roles and policies
│   │                  # Ch 11: Lambda execution role + basic execution policy
│   ├── secrets.py     # Ch 5: SSM parameters + EC2 SSM access policy
│   ├── monitoring.py  # Ch 6: CloudWatch dashboard, role, profile, and policies
│   │                  # Ch 10: ECS CloudWatch log group
│   ├── dns.py         # Ch 7: Route 53 private hosted zone, A and CNAME records
│   │                  # Ch 9: cdn CNAME record for the CloudFront distribution
│   ├── storage.py     # Ch 8: S3 bucket, favicon download and upload
│   └── cdn.py         # Ch 9: CloudFront distribution, signed URLs, invalidations
├── code/
│   ├── Dockerfile         # Ch 10: python:slim image with boto3, runs app.py
│   ├── app.py             # Ch 10: HTTP server on :8000, reads /CMO_NAME from SSM
│   └── lambda_function.py # Ch 11: API Gateway proxy handler returning caller IP
├── utils/
│   └── validations.py # Ch 9: checks that CloudFront serves the favicon from cache
├── assets/            # Downloaded favicons (git-ignored, created on first run)
├── keys/              # CloudFront signing keys (git-ignored, created on first run)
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
- `s3_storage_id` (the bucket name)
- `cdn_distribution_id`, `cdn_public_key_id`, `cdn_favicon_url`, `favicon_signed_url`
- `ecr_repository_url`, `ecr_repository_image`
- `ecs_cluster_name`, `ecs_task_defn_arn`, `alb_dns_name`
- `lambda_function` (`id`, `arn`, `api_gateway_url`)

Inspect them with `pulumi stack output`.

## A note on cost

RDS (even t3.micro) and Elastic IPs are **not** free tier. The Elastic IP
also bills while the instance is stopped. The Route 53 hosted zone has a
small monthly charge too, and S3 bills (a tiny amount) for storage and
requests. CloudFront traffic for a single favicon stays within the free
tier, and the first 1,000 invalidation paths each month are free. Chapter 10
adds charges that are not free tier either: the Application Load Balancer
bills hourly plus load balancer capacity units, Fargate tasks bill per
vCPU/memory-hour, and ECR plus CloudWatch Logs add small storage and ingestion
charges. Chapter 11's Lambda function and API Gateway HTTP API add small
per-request charges beyond their free tiers. If you're not actively working
through a chapter, run `pulumi destroy` to avoid surprise charges.
