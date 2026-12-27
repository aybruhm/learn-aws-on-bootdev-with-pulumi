"""PatientPing: real AWS infrastructure built alongside the Boot.dev AWS course.

Each chapter of the course introduces a new AWS service; this program provisions the corresponding resources with Pulumi, chapter by chapter.

Architecture (by course chapter)
--------------------------------
Ch 1. Cloud Computing
    Core concepts only -- nothing provisioned.

Ch 2. Networking -- VPCs
    - VPC (10.0.0.0/22) in eu-north-1 with DNS hostnames enabled
    - 2 public subnets (eu-north-1a/b) and 2 private subnets (eu-north-1b/c)
    - Internet gateway
    - Public and private route tables with subnet associations

Ch 3. EC2 -- Elastic Compute Cloud
    - Security group: SSH from your IP, unrestricted egress
    - t3.micro Amazon Linux 2023 instance in a public subnet
    - SSH key pair (generated at ~/.ssh/patientping-key on first deploy)
    - Elastic IP for a stable public address
    - AMI snapshot and launch template of the web instance
    - Backup instance (patientping-web-v2) built from the launch template

Ch 4. RDS -- Relational Database Service
    - Private subnet group spanning the private subnets
    - RDS security group: Postgres (5432) from the EC2 security group only
    - Primary Postgres instance (patientping-db) in eu-north-1b
      (t3.micro, 20 GB encrypted gp2 storage, latest engine version)
    - Read replica (patientping-replica)

Ch 5. IAM -- Identity and Access Management
    - IAM user (patientping-admin-vinny)
    - Managed policy (patientping-ec2-readonly): ec2:Describe* on all
      resources
    - IAM group (patientping-ec2-readers) with the policy attached, and
      the user added to the group via a user-group membership
    - IAM role (patientping-ec2-readonly-role) trusted by the EC2 service,
      with the policy attached, exposed to EC2 through an instance profile
      on the web instance
    - SSM parameters:
      * /DATABASE_URL (SecureString): Postgres connection string built
        from the RDS endpoint, master password, and database name
      * /CMO_NAME (String): the CMO name from stack config
    - IAM policy (patientping-ssm-access) granting ssm:GetParameter /
      ssm:GetParameters on both parameters, attached to the EC2 role

Ch 6. CloudWatch
    - Dashboard (patientping-dashboard) charting the backup instance's CPU
    - IAM role and instance profile for the CloudWatch agent on the backup
      instance, with policies for logs, custom metrics, and SSM parameters
    - CPU alarm (patientping-cpu-alarm): average above 20% over 5 minutes
    - SNS topic (patientping-alerts) with an email subscription, notified on
      ALARM and OK

Ch 7. Route 53 -- DNS
    - Private hosted zone (domain_name from stack config, e.g.
      patientping.internal), resolvable only from within the VPC
    - A record: www.<domain_name> -> www_record_ip from stack config
    - CNAME record: blog.<domain_name> -> www.<domain_name>

Ch 8. S3 -- Simple Storage Service
    - Bucket auto-named by Pulumi (patientping-bucket-<suffix>); the name
      stays stable across deploys
    - Ownership controls (ObjectWriter) and a public access block that
      blocks all public access
    - Bucket ACL (private) and versioning disabled
    - favicon.ico object (image/x-icon): the old or new course favicon,
      downloaded to assets/ on first run. Both versions share one Pulumi
      resource, so switching them updates the object in place

Ch 9. CloudFront -- CDN
    - Origin access control (patientping-oac) signing requests to S3 with SigV4
    - Distribution in front of the bucket: GET/HEAD only, cached for 1 hour
      by default (max 1 day), geo-restricted to US, CA, GB and DE,
      PriceClass_200, default *.cloudfront.net certificate
    - Bucket policy (AllowCloudFrontServicePrincipalReadOnly): s3:GetObject
      for this distribution only, so the bucket isn't readable directly
    - Signed URLs: RSA key pair generated in keys/ on first run, CloudFront
      public key and key group trusted by the default cache behavior.
      Unsigned requests are refused; favicon_signed_url is valid for 45s
    - Cache invalidation of /favicon.ico after each upload, waiting until it
      completes (skipped during preview)
    - CNAME record: cdn.<domain_name> -> the distribution's domain, in the
      private hosted zone

Ch 10-11. ECS, Lambda
    Not yet implemented -- added as the course progresses.
"""

import os
from pathlib import Path

import pulumi

from components.backups import make_ec2_backup
from components.cdn import (
    create_signed_url,
    invalidate_favicon_cache,
    make_cdn,
)
from components.compute import make_ec2_compute
from components.data_plane import make_data_plane
from components.dns import (
    make_cloudfront_hosted_zone_record,
    make_hosted_zone,
    make_hosted_zone_records,
)
from components.iam import make_iam
from components.monitoring import (
    make_external_monitoring,
    make_internal_monitoring,
    make_monitoring_alarm,
)
from components.networking import make_networking
from components.secrets import attach_ssm_parameters_to_ec2, make_ssm_parameters
from components.snapshots import make_snapshots
from components.storage import (
    download_favicon_to_assets_dir,
    make_storage,
    upload_favicon_to_s3_bucket,
)
from config import load_env_config

# Constants
ROOT_DIR = Path(__file__).resolve().parent
ASSETS_DIR = ROOT_DIR / "assets"
APP_NAME = "patientping"
DEFAULT_TAGS = {
    "Name": APP_NAME,
    "ManagedBy": "Pulumi",
}
AVAILABILITY_ZONES = {
    "public": ["eu-north-1a", "eu-north-1b"],
    "private": ["eu-north-1b", "eu-north-1c"],
}
OLD_FAVICON_URL = "https://storage.googleapis.com/qvault-webapp-dynamic-assets/course_assets/patientping-favicon.ico"
NEW_FAVICON_URL = "https://storage.googleapis.com/qvault-webapp-dynamic-assets/course_assets/patientping-bw-favicon.ico"

# Initialize env config
env_config = load_env_config()

# Create Networking
networking_outputs = make_networking(
    name=APP_NAME,
    tags=DEFAULT_TAGS,
    availability_zones=AVAILABILITY_ZONES,
)

# Create IAM
iam_outputs = make_iam(
    name=APP_NAME,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create compute
public_subnet_a = min(
    networking_outputs.public_subnets,
    key=lambda subnet: subnet._name,
)
ec2_compute_outputs = make_ec2_compute(
    name=APP_NAME,
    vpc=networking_outputs.vpc,
    public_subnet=public_subnet_a,
    ec2_instance_profile=iam_outputs.ec2_instance_profile,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create snapshots
snapshot_outputs = make_snapshots(
    name=APP_NAME,
    ec2_instance=ec2_compute_outputs.ec2_instance,
    key_pair=ec2_compute_outputs.key_pair,
    public_subnet=public_subnet_a,
    public_security_group=ec2_compute_outputs.public_sg,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create internal monitoring resources and instance profile
internal_monitoring_outputs = make_internal_monitoring(
    name=APP_NAME,
    ec2_instance=ec2_compute_outputs.ec2_instance,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create backups
# -------- ec2
ec2_backup_outputs = make_ec2_backup(
    name=APP_NAME,
    ec2_instance=ec2_compute_outputs.ec2_instance,
    ec2_launch_template=snapshot_outputs.ec2_launch_template,
    ec2_eip=ec2_compute_outputs.elastic_ip,
    env=env_config,
    tags=DEFAULT_TAGS,
    ec2_instance_profile=internal_monitoring_outputs.ec2_monitoring_profile,
)

# Create data plane
eu_west_2c = AVAILABILITY_ZONES["private"][0]
data_plane_bundle = make_data_plane(
    name=APP_NAME,
    vpc=networking_outputs.vpc,
    availability_zone=eu_west_2c,
    ec2_public_sg=ec2_compute_outputs.public_sg,
    private_subnets=networking_outputs.private_subnets,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create ssm parameters
ssm_parameters_outputs = make_ssm_parameters(
    name=APP_NAME,
    data_plane_rds_instance=data_plane_bundle.rds_instance,
    env=env_config,
    tags=DEFAULT_TAGS,
)
attach_ssm_parameters_to_ec2(
    name=APP_NAME,
    ec2_role=iam_outputs.ec2_role,
    parameters=[
        ssm_parameters_outputs.cmo_name_ssmparameter.name,
        ssm_parameters_outputs.db_url_ssmparameter.name,
    ],
)

# Create monitoring (with cloudwatch)
external_monitoring_outputs = make_external_monitoring(
    name=APP_NAME,
    ec2_instance=ec2_backup_outputs.ec2_instance,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create monitoring alarms (with cloudwatch)
monitoring_alarm_outputs = make_monitoring_alarm(
    name=APP_NAME,
    ec2_instance=ec2_backup_outputs.ec2_instance,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create route53
# --- hosted zone
hosted_zone_outputs = make_hosted_zone(
    name=APP_NAME,
    vpc=networking_outputs.vpc,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# --- hosted zone record
hosted_zone_records_outputs = make_hosted_zone_records(
    name=APP_NAME,
    hosted_zone=hosted_zone_outputs.hosted_zone,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# Create storage (gp s3 bucket)
storage_outputs = make_storage(
    name=APP_NAME,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# --- Download old favicon to assets directory
download_favicon_to_assets_dir(
    assets_path=str(ASSETS_DIR),
    download_url=OLD_FAVICON_URL,
    favicon_name="favicon-old",
)

# --- Upload old favicon to s3 bucket
favicon_bucket = upload_favicon_to_s3_bucket(
    name=APP_NAME,
    bucket=storage_outputs.bucket,
    tags=DEFAULT_TAGS,
    favicon_path=os.path.join(ASSETS_DIR, "favicon-old.ico"),
)

# Create distributed cdn (cloudfront)
cdn_outputs = make_cdn(
    name=APP_NAME,
    bucket_origin=storage_outputs.bucket,
    env=env_config,
    tags=DEFAULT_TAGS,
)

# # --- Download new favicon to assets directory
# download_favicon_to_assets_dir(
#     assets_path=str(ASSETS_DIR),
#     download_url=NEW_FAVICON_URL,
#     favicon_name="favicon-new",
# )

# # --- Upload new favicon to s3 bucket
# favicon_bucket = upload_favicon_to_s3_bucket(
#     name=APP_NAME,
#     bucket=storage_outputs.bucket,
#     tags=DEFAULT_TAGS,
#     favicon_path=os.path.join(ASSETS_DIR, "favicon-new.ico"),
# )


# Inside .apply() the distribution ID is a plain str. Waiting on the favicon's
# etag as well makes the invalidation run only after the upload has finished.
# Skipped during `pulumi preview` so previews don't create invalidations.
signed_url = None
if not pulumi.runtime.is_dry_run():
    # Invalidate favicon distribution cache
    pulumi.Output.all(
        cdn_outputs.distribution.id,
        favicon_bucket.etag,
    ).apply(lambda args: invalidate_favicon_cache(args[0]))

    # Create cloudfront signed url for favicon
    signed_url = pulumi.Output.all(
        cdn_outputs.distribution.domain_name,
        favicon_bucket.key,
        cdn_outputs.public_key.id,
    ).apply(
        lambda args: create_signed_url(
            url=f"https://{args[0]}/{args[1]}",
            key_pair_id=args[2],
            ttl=45,
        )
    )

# Create cname record for distribution cdn
cloudfront_dns_record_output = make_cloudfront_hosted_zone_record(
    distribution_domain=cdn_outputs.distribution.domain_name,
    hosted_zone=hosted_zone_outputs.hosted_zone,
    env=env_config,
    tags=DEFAULT_TAGS,
)


# Export resources output
pulumi.export("vpc_id", networking_outputs.vpc.id)
pulumi.export(
    "vpc_subnets",
    {
        subnet._name: {
            "id": subnet.id,
            "availability_zone": subnet.availability_zone,
            "cidr_block": subnet.cidr_block,
        }
        for subnet in (
            networking_outputs.private_subnets + networking_outputs.public_subnets
        )
    },
)
pulumi.export("vpc_igw", networking_outputs.internet_gateway.id)
pulumi.export("vpc_public_rt", networking_outputs.public_rt.id)
pulumi.export("ec2_id", ec2_compute_outputs.ec2_instance.id)
pulumi.export("ec2_public_sg_id", ec2_compute_outputs.public_sg.id)
pulumi.export("ec2_keypair", ec2_compute_outputs.key_pair.key_name)
pulumi.export("ec2_eip_name", ec2_compute_outputs.elastic_ip._name)
pulumi.export("ec2_eip_public_ip", ec2_compute_outputs.elastic_ip.public_ip)
pulumi.export("ec2_ami_id", snapshot_outputs.ec2_ami.id)
pulumi.export(
    "ec2_launch_template_id",
    snapshot_outputs.ec2_launch_template.id,
)
pulumi.export(
    "ec2_backup_id",
    ec2_backup_outputs.ec2_instance.id,
)
pulumi.export(
    "rds_instance_endpoint",
    data_plane_bundle.rds_instance.endpoint,
)
pulumi.export(
    "rds_replica_instance_endpoint", data_plane_bundle.rds_replica_instance.endpoint
)
pulumi.export("iam_user_id", iam_outputs.user.id)
pulumi.export("iam_policy_id", iam_outputs.policy.id)
pulumi.export("iam_group_id", iam_outputs.group.id)
pulumi.export(
    "iam_user_group_membership",
    {
        "id": iam_outputs.user_group_membership.id,
        "groups": iam_outputs.user_group_membership.groups,
        "user": iam_outputs.user_group_membership.user,
    },
)
pulumi.export(
    "db_url_ssm_parameter_id",
    ssm_parameters_outputs.db_url_ssmparameter.id,
)
pulumi.export(
    "cmo_name_ssm_parameter_id",
    ssm_parameters_outputs.cmo_name_ssmparameter.id,
)
pulumi.export(
    "cw_dashboard_name",
    external_monitoring_outputs.cw_dashboard.dashboard_name,
)
pulumi.export(
    "ec2_monitoring_profile_name",
    internal_monitoring_outputs.ec2_monitoring_profile.name,
)
pulumi.export(
    "ec2_cloudwatch_monitoring_role_name",
    internal_monitoring_outputs.monitoring_role.name,
)
pulumi.export(
    "ec2_cloudwatch_logs_access_policy_name",
    internal_monitoring_outputs.logs_access_policy.name,
)
pulumi.export(
    "ec2_cloudwatch_ssm_access_policy_name",
    internal_monitoring_outputs.ssm_access_policy.name,
)
pulumi.export(
    "ec2_monitoring_alarm_name",
    monitoring_alarm_outputs.cw_alarm.name,
)
pulumi.export(
    "ec2_monitoring_alarm_sns_topic_name",
    monitoring_alarm_outputs.cw_sns_topic.name,
)
pulumi.export(
    "ec2_monitoring_alarm_sns_topic_subscription_endpoint",
    monitoring_alarm_outputs.cw_sns_subscription.endpoint,
)
pulumi.export(
    "dns_hosted_zone",
    {
        "id": hosted_zone_outputs.hosted_zone.id,
        "name": hosted_zone_outputs.hosted_zone.name,
    },
)
pulumi.export(
    "dns_hosted_zone_record",
    [
        {
            "record": "A",
            "config": {
                "id": hosted_zone_records_outputs.zone_a_record.id,
                "name": hosted_zone_records_outputs.zone_a_record.name,
                "type": hosted_zone_records_outputs.zone_a_record.type,
            },
        },
        {
            "record": "CNAME",
            "config": {
                "id": hosted_zone_records_outputs.zone_cname_record.id,
                "name": hosted_zone_records_outputs.zone_cname_record.name,
                "type": hosted_zone_records_outputs.zone_cname_record.type,
            },
        },
        {
            "record": "CNAME",
            "config": {
                "id": cloudfront_dns_record_output.id,
                "name": cloudfront_dns_record_output.name,
                "type": cloudfront_dns_record_output.type,
            },
        },
    ],
)
pulumi.export("s3_storage_id", storage_outputs.bucket.id)
pulumi.export("cdn_distribution_id", cdn_outputs.distribution.id)
pulumi.export(
    "cdn_favicon_url",
    pulumi.Output.concat(
        "https://", cdn_outputs.distribution.domain_name, "/", favicon_bucket.key
    ),
)
pulumi.export("favicon_signed_url", signed_url)
pulumi.export("cdn_public_key_id", cdn_outputs.public_key.id)
