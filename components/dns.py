from dataclasses import dataclass
from typing import Any

import pulumi
import pulumi_aws as aws

from config import EnvConfig


@dataclass
class DnsHostedZoneOutputs:
    hosted_zone: aws.route53.Zone


@dataclass
class DnsZoneRecordOutputs:
    zone_a_record: aws.route53.Record
    zone_cname_record: aws.route53.Record


def make_hosted_zone(
    name: str,
    vpc: aws.ec2.Vpc,
    env: EnvConfig,
    tags: dict[str, Any],
) -> DnsHostedZoneOutputs:
    # ===== Create route53 zone
    hosted_zone = aws.route53.Zone(
        f"{name}-hosted-zone",
        name=env.domain_name,
        vpcs=[{"vpc_id": vpc.id, "vpc_region": vpc.region}],
        tags={**tags, "Name": f"{name}-hosted-zone"},
    )
    return DnsHostedZoneOutputs(hosted_zone=hosted_zone)


def make_hosted_zone_records(
    name: str,
    hosted_zone: aws.route53.Zone,
    env: EnvConfig,
    tags: dict[str, Any],
) -> DnsZoneRecordOutputs:
    # ===== Create route53 zone records
    # ----- A record
    zone_a_record = aws.route53.Record(
        f"{name}-hosted-zone-a-record",
        name=f"www.{env.domain_name}",
        ttl=15,
        zone_id=hosted_zone.id,
        type=aws.route53.RecordType.A,
        records=[env.www_record_ip],
    )

    # ----- CNAME record
    zone_cname_record = aws.route53.Record(
        f"{name}-hosted-zone-cname-record",
        name=f"blog.{env.domain_name}",
        ttl=15,
        zone_id=hosted_zone.id,
        type=aws.route53.RecordType.CNAME,
        records=[zone_a_record.name],
    )
    return DnsZoneRecordOutputs(
        zone_a_record=zone_a_record,
        zone_cname_record=zone_cname_record,
    )


def make_cloudfront_hosted_zone_record(
    distribution_domain: pulumi.Output[str],
    hosted_zone: aws.route53.Zone,
    env: EnvConfig,
    tags: dict[str, Any],
) -> aws.route53.Record:
    zone_cname_record = aws.route53.Record(
        "cdn-hosted-zone-cname-record",
        name=f"cdn.{env.domain_name}",
        ttl=15,
        zone_id=hosted_zone.id,
        type=aws.route53.RecordType.CNAME,
        records=[distribution_domain],
    )
    return zone_cname_record
