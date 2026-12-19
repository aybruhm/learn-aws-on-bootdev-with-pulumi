from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pulumi_aws as aws

from config import EnvConfig

KEYS_DIR = Path(__file__).resolve().parent.parent / "keys"
CLOUDFRONT_PRIVATE_KEY_PATH = str(KEYS_DIR / "private_key.pem")
CLOUDFRONT_PUBLIC_KEY_PATH = str(KEYS_DIR / "public_key.pem")


@dataclass
class CDNOutputs:
    distribution: aws.cloudfront.Distribution
    s3_origin_access_control: aws.cloudfront.OriginAccessControl
    public_key: aws.cloudfront.PublicKey
    key_group: aws.cloudfront.KeyGroup


def _generate_cloudfront_signing_keys(
    private_key_path: str = CLOUDFRONT_PRIVATE_KEY_PATH,
    public_key_path: str = CLOUDFRONT_PUBLIC_KEY_PATH,
) -> str:
    import os
    import subprocess

    os.makedirs(
        os.path.dirname(private_key_path),
        exist_ok=True,
    )
    if not os.path.exists(private_key_path):
        subprocess.run(
            [
                "openssl",
                "genpkey",
                "-algorithm",
                "RSA",
                "-pkeyopt",
                "rsa_keygen_bits:2048",
                "-out",
                private_key_path,
            ],
            check=True,
            capture_output=True,
        )
        os.chmod(private_key_path, 0o600)

    # CloudFront expects the public key in PEM format
    if not os.path.exists(public_key_path):
        subprocess.run(
            [
                "openssl",
                "pkey",
                "-in",
                private_key_path,
                "-pubout",
                "-out",
                public_key_path,
            ],
            check=True,
            capture_output=True,
        )

    with open(public_key_path, mode="r") as file:
        return file.read()


def add_cloudfront_public_access_policy(
    name: str,
    bucket_origin: aws.s3.Bucket,
    bucket_cdn_distribution: aws.cloudfront.Distribution,
):
    origin_bucket_policy = aws.iam.get_policy_document_output(
        statements=[
            aws.iam.GetPolicyDocumentStatementArgs(
                sid="AllowCloudFrontServicePrincipalReadOnly",
                conditions=[
                    aws.iam.GetPolicyDocumentStatementConditionArgs(
                        test="StringEquals",
                        variable="AWS:SourceArn",
                        values=[bucket_cdn_distribution.arn],  # type: ignore
                    )
                ],
                effect="Allow",
                principals=[
                    aws.iam.GetPolicyDocumentStatementPrincipalArgs(
                        identifiers=["cloudfront.amazonaws.com"],
                        type="Service",
                    )
                ],
                actions=["s3:GetObject"],
                resources=[bucket_origin.arn.apply(lambda arn: f"{arn}/*")],  # type: ignore
            ),
        ],
    )
    aws.s3.BucketPolicy(
        f"{name}-s3-cloudfront-policy",
        bucket=bucket_origin.id,
        policy=origin_bucket_policy.json,
    )


def create_cache_invalidation(
    cdn_distribution_id: str,
    favicon_name: str,
) -> str:
    import subprocess

    favicon_name = favicon_name.removesuffix(".ico")

    process_result = subprocess.run(
        [
            "aws",
            "cloudfront",
            "create-invalidation",
            "--distribution-id",
            cdn_distribution_id,
            "--paths",
            f"/{favicon_name}.ico",
            "--query",
            "Invalidation.Id",
            "--output",
            "text",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return process_result.stdout.strip()


def wait_and_check_for_invalidation(
    cdn_distribution_id: str,
    invalidation_id: str,
):
    import subprocess

    process_result = subprocess.run(
        [
            "aws",
            "cloudfront",
            "wait",
            "invalidation-completed",
            "--distribution-id",
            cdn_distribution_id,
            "--id",
            invalidation_id,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return process_result.stdout.strip()


def invalidate_favicon_cache(cdn_distribution_id: str) -> str:
    invalidation_id = create_cache_invalidation(
        cdn_distribution_id=cdn_distribution_id,
        favicon_name="favicon",
    )
    wait_and_check_for_invalidation(
        cdn_distribution_id=cdn_distribution_id,
        invalidation_id=invalidation_id,
    )
    return invalidation_id


def create_signed_url(
    url: str,
    key_pair_id: str,
    private_key_path: str = CLOUDFRONT_PRIVATE_KEY_PATH,
    ttl: int = 15,  # seconds
) -> str:
    import subprocess
    from datetime import UTC, datetime, timedelta

    expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
    process_result = subprocess.run(
        [
            "aws",
            "cloudfront",
            "sign",
            "--url",
            url,
            "--key-pair-id",
            key_pair_id,
            "--private-key",
            f"file://{private_key_path}",
            "--date-less-than",
            expires_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return process_result.stdout.strip()


def make_cdn(
    name: str,
    bucket_origin: aws.s3.Bucket,
    env: EnvConfig,
    tags: dict[str, Any],
) -> CDNOutputs:
    s3_origin_access_control = aws.cloudfront.OriginAccessControl(
        f"{name}-oac",
        name=f"{name}-oac",
        origin_access_control_origin_type="s3",
        signing_behavior="always",
        signing_protocol="sigv4",
    )

    # ===== Create key group for signed urls
    public_key = aws.cloudfront.PublicKey(
        f"{name}-cloudfront-public-key",
        name=f"{name}-cloudfront-public-key",
        encoded_key=_generate_cloudfront_signing_keys(),
        comment="Public key for PatientPing signed urls",
    )
    key_group = aws.cloudfront.KeyGroup(
        f"{name}-cloudfront-key-group",
        name=f"{name}-cloudfront-key-group",
        items=[public_key.id],
        comment="Key group for PatientPing signed urls",
    )

    cdn_distribution = aws.cloudfront.Distribution(
        f"{name}-cloudfront-distribution",
        default_cache_behavior={
            "forwarded_values": {
                "cookies": {
                    "forward": "none",
                },
                "query_string": False,
            },
            "allowed_methods": [
                "GET",
                "HEAD",
            ],
            "cached_methods": [
                "GET",
                "HEAD",
            ],
            "target_origin_id": bucket_origin.id,
            # Only serve requests with a url signed by a key in this group
            "trusted_key_groups": [key_group.id],
            "viewer_protocol_policy": "allow-all",
            "min_ttl": 0,
            "default_ttl": 3600,
            "max_ttl": 86400,
        },
        origins=[
            {
                "domain_name": bucket_origin.bucket_regional_domain_name,
                "origin_access_control_id": s3_origin_access_control.id,
                "origin_id": bucket_origin.id,
            }
        ],
        restrictions=aws.cloudfront.DistributionRestrictionsArgs(
            geo_restriction=aws.cloudfront.DistributionRestrictionsGeoRestrictionArgs(
                restriction_type="whitelist",
                locations=[
                    "US",
                    "CA",
                    "GB",
                    "DE",
                ],
            )
        ),
        viewer_certificate=aws.cloudfront.DistributionViewerCertificateArgs(
            cloudfront_default_certificate=True
        ),
        enabled=True,
        is_ipv6_enabled=True,
        comment="Favicon distribution for PatientPing",
        # default_root_object="favicon.ico",
        price_class="PriceClass_200",
        tags={**tags},
    )

    # Add policy to grant public access to s3 through cloudfront
    add_cloudfront_public_access_policy(
        name=name,
        bucket_origin=bucket_origin,
        bucket_cdn_distribution=cdn_distribution,
    )
    return CDNOutputs(
        distribution=cdn_distribution,
        s3_origin_access_control=s3_origin_access_control,
        public_key=public_key,
        key_group=key_group,
    )
