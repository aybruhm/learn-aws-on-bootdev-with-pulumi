from dataclasses import dataclass
from typing import Any

import pulumi
import pulumi_aws as aws


@dataclass
class NetworkingOutputs:
    vpc: aws.ec2.Vpc
    private_subnets: list[aws.ec2.Subnet]
    public_subnets: list[aws.ec2.Subnet]
    internet_gateway: aws.ec2.InternetGateway
    public_rt: aws.ec2.RouteTable


@dataclass
class AlbSecurityGroupOutputs:
    alb_internal_sg: aws.ec2.SecurityGroup
    alb_external_sg: aws.ec2.SecurityGroup


@dataclass
class ApiGatewayOutputs:
    api: aws.apigatewayv2.Api


def make_networking(
    name: str,
    availability_zones: dict[str, list[str]],
    tags: dict[str, Any],
) -> NetworkingOutputs:
    # ===== Create vpc
    vpc = aws.ec2.Vpc(
        name,
        tags=tags,
        cidr_block="10.0.0.0/22",
        enable_dns_hostnames=True,  # required for route53 (dns)
    )

    # ===== Create subnets
    cidr_index = 0
    subnets: list[aws.ec2.Subnet] = []
    for zone_name, zones in availability_zones.items():
        for index, availability_zone in enumerate(zones, start=1):
            subnet_name = f"{name}-{zone_name}-{index}"
            subnet = aws.ec2.Subnet(
                subnet_name,
                availability_zone=availability_zone,
                cidr_block=f"10.0.{cidr_index}.0/24",
                vpc_id=vpc.id,
                tags={**tags, "Name": f"{name}-{zone_name}-{index}"},
            )
            subnets.append(subnet)
            cidr_index += 1

    # ===== Create internet gateway
    igw = aws.ec2.InternetGateway(
        f"{name}-igw",
        vpc_id=vpc.id,
        tags={**tags, "Name": f"{name}-igw"},
    )

    # ===== Create route table
    # ----- Public
    public_rt = aws.ec2.RouteTable(
        f"{name}-public-rtb",
        vpc_id=vpc.id,
        routes=[
            aws.ec2.RouteTableRouteArgs(
                cidr_block="0.0.0.0/0",
                gateway_id=igw.id,
            )
        ],
        tags={**tags, "Name": f"{name}-public-rtb"},
    )

    # ----- Public
    private_rt = aws.ec2.RouteTable(
        f"{name}-private-rtb",
        vpc_id=vpc.id,
        tags={**tags, "Name": f"{name}-private-rtb"},
    )

    # ===== Create route table association for public subnets
    public_subnets = [subnet for subnet in subnets if "public" in subnet._name]
    for index, subnet in enumerate(public_subnets):
        aws.ec2.RouteTableAssociation(
            f"{name}-rtb-association-public-{index + 1}",
            subnet_id=subnet.id,
            route_table_id=public_rt.id,
        )

    # ===== Create route table association for private subnets
    private_subnets = [subnet for subnet in subnets if "private" in subnet._name]
    for index, subnet in enumerate(private_subnets):
        aws.ec2.RouteTableAssociation(
            f"{name}-rtb-association-private-{index + 1}",
            subnet_id=subnet.id,
            route_table_id=private_rt.id,
        )

    return NetworkingOutputs(
        vpc=vpc,
        public_subnets=public_subnets,
        private_subnets=private_subnets,
        internet_gateway=igw,
        public_rt=public_rt,
    )


def make_alb_security_groups(
    name: str,
    vpc: aws.ec2.Vpc,
    tags: dict[str, Any],
) -> AlbSecurityGroupOutputs:
    # Create external security group
    external_sg = aws.ec2.SecurityGroup(
        f"{name}-external-sg",
        name=f"{name}-external-sg",
        vpc_id=vpc.id,
        description="Allow HTTP traffic from internet to the load balancer",
        tags={**tags, "Name": f"{name}-external-sg"},
    )
    aws.ec2.SecurityGroupRule(
        f"{name}-external-sg-rule",
        type="ingress",
        from_port=80,
        to_port=80,
        cidr_blocks=["0.0.0.0/0"],
        ipv6_cidr_blocks=["::/0"],
        security_group_id=external_sg.id,
        protocol="tcp",
    )

    # Create internal security group
    internal_sg = aws.ec2.SecurityGroup(
        f"{name}-internal-sg",
        name=f"{name}-internal-sg",
        vpc_id=vpc.id,
        description="Allow traffic from the load balancer to ECS tasks",
        tags={**tags, "Name": f"{name}-internal-sg"},
    )
    aws.ec2.SecurityGroupRule(
        f"{name}-internal-sg-rule",
        type="ingress",
        protocol="-1",
        from_port=0,
        to_port=0,
        security_group_id=internal_sg.id,
        source_security_group_id=external_sg.id,
    )

    # Egress rule for ALB -> ECS tasks (target group port)
    aws.ec2.SecurityGroupRule(
        f"{name}-external-sg-egress-rule",
        type="egress",
        from_port=8000,
        to_port=8000,
        protocol="tcp",
        security_group_id=external_sg.id,
        source_security_group_id=internal_sg.id,
    )
    # Egress rule for ECS tasks -> ECR API/registry + S3 layers, CloudWatch Logs, SSM, DNS
    aws.ec2.SecurityGroupRule(
        f"{name}-internal-sg-egress-rule",
        type="egress",
        protocol="-1",
        from_port=0,
        to_port=0,
        cidr_blocks=["0.0.0.0/0"],
        security_group_id=internal_sg.id,
    )
    return AlbSecurityGroupOutputs(
        alb_internal_sg=internal_sg,
        alb_external_sg=external_sg,
    )


def make_api_gateway(
    name: str,
    lambda_function: aws.lambda_.Function,
    tags: dict[str, Any],
) -> ApiGatewayOutputs:
    # ===== Create API gateway
    api = aws.apigatewayv2.Api(
        f"{name}-ip-api",
        name=f"{name}-ip-api",
        protocol_type="HTTP",
        tags={**tags, "Name": f"{name}-ip-api"},
    )

    # ===== Create API Integration for gateway
    integration = aws.apigatewayv2.Integration(
        f"{name}-ip-api-integration",
        api_id=api.id,
        integration_type="AWS_PROXY",
        description="Handle API request to Lambda",
        integration_method="POST",
        integration_uri=lambda_function.arn,
        payload_format_version="2.0",
    )

    # ===== Allow API Gateway to invoke the Lambda function
    aws.lambda_.Permission(
        f"{name}-ip-api-lambda-permission",
        action="lambda:InvokeFunction",
        function=lambda_function.name,
        principal="apigateway.amazonaws.com",
        source_arn=pulumi.Output.concat(api.execution_arn, "/*/*"),
    )

    # ===== Create API route for gateway
    route = aws.apigatewayv2.Route(
        f"{name}-ip-api-route",
        api_id=api.id,
        route_key="$default",
        target=pulumi.Output.concat("integrations/", integration.id),
    )

    # ===== Create API stage for gateway
    aws.apigatewayv2.Stage(
        f"{name}-ip-api-stage",
        api_id=api.id,
        name="$default",
        auto_deploy=True,
        tags={**tags, "Name": f"{name}-ip-api-stage"},
        opts=pulumi.ResourceOptions(depends_on=[route]),
    )
    return ApiGatewayOutputs(api=api)
