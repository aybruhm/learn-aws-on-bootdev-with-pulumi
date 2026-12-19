from dataclasses import dataclass
from typing import Any

import pulumi
import pulumi_aws as aws

from config import EnvConfig


@dataclass
class StorageOutputs:
    bucket: aws.s3.Bucket
    public_access_block: aws.s3.BucketPublicAccessBlock


def download_favicon_to_assets_dir(
    assets_path: str,
    download_url: str,
    favicon_name: str = "favicon",
):
    import os
    import subprocess

    os.makedirs(assets_path, exist_ok=True)
    favicon_name = favicon_name.removesuffix(".ico")
    if not os.path.exists(f"{assets_path}/{favicon_name}.ico"):
        subprocess.run(
            [
                "wget",
                "-O",
                f"{assets_path}/{favicon_name}.ico",
                download_url,
            ],
            check=True,
        )


def upload_favicon_to_s3_bucket(
    name: str,
    bucket: aws.s3.Bucket,
    tags: dict[str, Any],
    favicon_path: str = "assets/favicon.ico",
) -> aws.s3.BucketObjectv2:
    # ===== Upload favicon to s3 bucket
    # Keep one resource name for every favicon version: switching favicon_path
    # then updates the favicon.ico object in place instead of creating a new
    # object and deleting the old one (which would delete favicon.ico).
    return aws.s3.BucketObjectv2(
        f"{name}-favicon",
        bucket=bucket.id,
        key="favicon.ico",
        source=pulumi.FileAsset(favicon_path),
        content_type="image/x-icon",
        tags={**tags, "Name": f"{name}-favicon"},
    )


def make_storage(
    name: str,
    env: EnvConfig,
    tags: dict[str, Any],
) -> StorageOutputs:
    # ===== Create s3 bucket
    bucket = aws.s3.Bucket(
        f"{name}-bucket",
        region=env.region,
        tags={**tags, "Name": f"{name}-bucket"},
    )

    # ==== Create s3 bucket ownership
    bucket_ownership_controls = aws.s3.BucketOwnershipControls(
        f"{name}-bucket-ownership-controls",
        rule={
            "object_ownership": "ObjectWriter",
        },
        bucket=bucket.id,
    )
    bucket_public_access_block = aws.s3.BucketPublicAccessBlock(
        f"{name}-bucket-public-ab",
        bucket=bucket.id,
        block_public_acls=False,
        block_public_policy=False,
    )

    # ==== Create s3 bucket acl and versioning
    aws.s3.BucketAcl(
        f"{name}-bucket-acl",
        bucket=bucket.id,
        acl="public-read",
        opts=pulumi.ResourceOptions(
            depends_on=[
                bucket_ownership_controls,
                bucket_public_access_block,
            ]
        ),
    )
    aws.s3.BucketVersioning(
        f"{name}-bucket-versioning",
        versioning_configuration={
            "status": "Disabled",
        },
        bucket=bucket.id,
    )
    return StorageOutputs(
        bucket=bucket,
        public_access_block=bucket_public_access_block,
    )


def add_public_access_policy(
    name: str,
    bucket: aws.s3.Bucket,
    public_access_block: aws.s3.BucketPublicAccessBlock,
):
    # Construct IAM policy
    policy_document_version = (
        aws.iam.PolicyDocumentVersion.POLICY_DOCUMENT_VERSION_2012_10_17
    )
    policy_document = aws.iam.get_policy_document(
        version=policy_document_version,
        statements=[
            aws.iam.GetPolicyDocumentStatementArgs(
                sid="PublicReadAllObjects",
                effect="Allow",
                principals=[
                    aws.iam.GetPolicyDocumentStatementPrincipalArgs(
                        identifiers=["*"],
                        type="*",
                    )
                ],
                actions=["s3:GetObject"],
                resources=[pulumi.Output.concat(bucket.arn, "/*")],  # type: ignore
            )
        ],
    )

    # Add access policty to make s3 bucket public
    aws.s3.BucketPolicy(
        f"{name}-bucket-public-access",
        bucket=bucket.id,
        region=bucket.region,
        policy=policy_document.json,
        opts=pulumi.ResourceOptions(depends_on=[public_access_block]),
    )
