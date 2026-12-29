import ipaddress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pulumi
import pulumi_aws as aws
import pulumi_awsx as awsx

from components.iam import ECSIdentityOutputs, LambdaIdentityOutputs
from components.networking import AlbSecurityGroupOutputs, NetworkingOutputs
from config import EnvConfig


@dataclass
class EC2ComputeOutputs:
    ec2_instance: aws.ec2.Instance
    key_pair: aws.ec2.KeyPair
    elastic_ip: aws.ec2.Eip
    public_sg: aws.ec2.SecurityGroup


@dataclass
class ECRContainerOutputs:
    repository: aws.ecr.Repository
    image: awsx.ecr.Image


@dataclass
class ECSComputeOutputs:
    alb: aws.alb.LoadBalancer
    cluster: aws.ecs.Cluster
    task_defn: aws.ecs.TaskDefinition


@dataclass
class LambdaComputeOutputs:
    function: aws.lambda_.Function


def _generate_ssh_keys(
    key_name: str,
    path: str = "~/.ssh/patientping-key",
) -> str:
    import os
    import subprocess

    path = os.path.expanduser(path)

    # Idempotency: returns public key if path already exists
    if os.path.exists(f"{path}.pub"):
        try:
            with open(f"{path}.pub", mode="r") as file:
                return file.read()
        except OSError as exc:
            raise RuntimeError(
                f"Failed to read public key from {path}.pub: {exc}"
            ) from exc

    # Create new ssh key and return public key
    result = subprocess.run(
        [
            "ssh-keygen",
            "-t",
            "ed25519",
            "-C",
            key_name,
            "-f",
            path,
            "-N",
            "",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to generate SSH key for {key_name!r}: {result.stderr.strip()}"
        )

    try:
        with open(f"{path}.pub", mode="r") as file:
            return file.read()
    except OSError as exc:
        raise RuntimeError(f"Failed to read public key from {path}.pub: {exc}") from exc


def _build_image(
    code_path: str = ".",
    image_name: str = "patientping-ecs",
) -> None:
    import subprocess

    result = subprocess.run(
        [
            "docker",
            "buildx",
            "build",
            "--platform",
            "linux/amd64",
            "--tag",
            image_name,
            code_path,
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to build image {image_name!r} from {code_path!r}: "
            f"{result.stderr.strip()}"
        )


def _run_and_assert_container_works(
    container_name: str = "patientping-app",
    port_to_expose: int = 8000,
    image_name: str = "patientping-ecs",
    timeout_seconds: float = 15.0,
) -> None:
    import http.client
    import subprocess
    import time

    # Idempotency: a previous run may have left a container with this name
    subprocess.run(
        ["docker", "rm", "--force", container_name],
        capture_output=True,
        text=True,
        check=False,
    )

    # Run container in the background: app.py serves forever, so a foreground
    # `docker run` would hang the Pulumi update
    result = subprocess.run(
        [
            "docker",
            "run",
            "--detach",
            "--rm",
            "--name",
            container_name,
            "--publish",
            f"{port_to_expose}:{port_to_expose}",
            "--env",
            f"PORT={port_to_expose}",
            # Locally there is no region/credentials; skip the 2s IMDS probe
            "--env",
            "AWS_EC2_METADATA_DISABLED=true",
            image_name,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to start container {container_name!r} from {image_name!r}: "
            f"{result.stderr.strip()}"
        )

    url = f"http://127.0.0.1:{port_to_expose}/"
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    try:
        while time.monotonic() < deadline:
            # http.client talks straight to localhost, unlike urllib which
            # honors HTTP(S)_PROXY env vars
            connection = http.client.HTTPConnection(
                "127.0.0.1", port_to_expose, timeout=5
            )
            try:
                connection.request("GET", "/")
                response = connection.getresponse()
                body = response.read().decode("utf-8", errors="replace")
                if response.status == 200 and "Hello from the container" in body:
                    print(f"Container works: GET {url} -> {body!r}")
                    return
                last_error = RuntimeError(
                    f"unexpected response {response.status}: {body!r}"
                )
            except (OSError, http.client.HTTPException) as exc:
                # Connection refused while the HTTP server is still starting up
                last_error = exc
            finally:
                connection.close()
            time.sleep(0.25)

        logs = subprocess.run(
            ["docker", "logs", container_name],
            capture_output=True,
            text=True,
            check=False,
        )
        raise RuntimeError(
            f"Container {container_name!r} did not serve {url} within "
            f"{timeout_seconds}s: {last_error}\n"
            f"Container logs:\n{logs.stdout}{logs.stderr}"
        )
    finally:
        subprocess.run(
            ["docker", "rm", "--force", container_name],
            capture_output=True,
            text=True,
            check=False,
        )


def build_and_run_container_locally(
    code_path: str = ".",
    image_name: str = "patientping-ecs",
    container_name: str = "patientping-app",
    port_to_expose: int = 8000,
) -> None:
    _build_image(
        code_path=code_path,
        image_name=image_name,
    )
    _run_and_assert_container_works(
        container_name=container_name,
        port_to_expose=port_to_expose,
        image_name=image_name,
    )


def make_ec2_compute(
    name: str,
    vpc: aws.ec2.Vpc,
    public_subnet: aws.ec2.Subnet,
    ec2_instance_profile: aws.iam.InstanceProfile,
    env: EnvConfig,
    tags: dict[
        str,
        Any,
    ],
) -> EC2ComputeOutputs:
    # ===== Generate SSH Key
    ssh_pub_key = _generate_ssh_keys(key_name=f"{name}-key")

    if "/" in env.local_ip:
        local_ip_network = ipaddress.ip_network(env.local_ip, strict=True)
    else:
        local_ip_network = ipaddress.ip_network(
            f"{env.local_ip}/{'128' if ':' in env.local_ip else '32'}",
            strict=True,
        )
    cidr_kwargs = (
        {"cidr_ipv6": str(local_ip_network)}
        if local_ip_network.version == 6
        else {"cidr_ipv4": str(local_ip_network)}
    )

    # ===== Import SSH Key into EC2
    key_name = f"{name}-key"
    kp = aws.ec2.KeyPair(
        key_name,
        key_name=key_name,
        public_key=ssh_pub_key,
        tags={**tags, "Name": key_name},
    )

    # ===== Create Security Group
    public_sg = aws.ec2.SecurityGroup(
        f"{name}-public-sg",
        name=f"{name}-public-sg",
        description="Allow public access to EC2",
        vpc_id=vpc.id,
        tags={**tags, "Name": f"{name}-public-sg"},
    )
    aws.vpc.SecurityGroupIngressRule(
        f"{name}-public-sg-ssh-ingress",
        description="Allow SSH from developer computer",
        from_port=22,
        to_port=22,
        ip_protocol="tcp",
        security_group_id=public_sg.id,
        tags={
            **tags,
            "Name": f"{name}-public-sg-ssh-ingress-rule",
        },
        **cidr_kwargs,  # type: ignore
    )
    aws.vpc.SecurityGroupIngressRule(
        f"{name}-public-sg-http-ingress",
        description="Allow web traffic for PatientPing site",
        from_port=8080,
        to_port=8080,
        ip_protocol="tcp",
        cidr_ipv4="0.0.0.0/0",
        security_group_id=public_sg.id,
        tags={
            **tags,
            "Name": f"{name}-public-sg-http-ingress-rule",
        },
    )
    aws.vpc.SecurityGroupEgressRule(
        f"{name}-public-sg-egress",
        description="Allow all outbound traffic",
        ip_protocol="-1",  # this allows all protocol (tcp, udp, etc),
        cidr_ipv4="0.0.0.0/0",
        security_group_id=public_sg.id,
        tags={
            **tags,
            "Name": f"{name}-public-sg-egress-rule",
        },
    )

    # ===== Create EC2 Instance
    ec2_instance = aws.ec2.Instance(
        f"{name}-web",
        ami="ami-002a966128d15711b",  # amazon-eks-node-al2023-x86_64-standard-1.30-v20260107 AMI
        instance_type=aws.ec2.InstanceType.T3_MICRO,
        key_name=kp.key_name,
        associate_public_ip_address=False,
        subnet_id=public_subnet.id,
        iam_instance_profile=ec2_instance_profile.name,
        security_groups=[public_sg.id],
        tags={**tags, "Name": f"{name}-web"},
        opts=pulumi.ResourceOptions(
            depends_on=[vpc],
            ignore_changes=["associate_public_ip_address"],
        ),
    )

    # ===== Create Elastic IP
    eip = aws.ec2.Eip(
        f"{name}-web-eip",
        instance=ec2_instance.id,
        domain="vpc",
        tags={**tags, "Name": f"{name}-web-eip"},
    )
    aws.ec2.EipAssociation(
        f"{name}-web-eip-association",
        allocation_id=eip.id,
        instance_id=ec2_instance.id,
    )

    return EC2ComputeOutputs(
        key_pair=kp,
        ec2_instance=ec2_instance,
        elastic_ip=eip,
        public_sg=public_sg,
    )


def make_ecr_repository(
    name: str,
    code_path: str,
    tags: dict[str, Any],
) -> ECRContainerOutputs:
    # ===== Create repository
    repo = aws.ecr.Repository(
        f"{name}-ecs",
        name=f"{name}-ecs",
        image_tag_mutability="MUTABLE",
        force_delete=True,
        tags={**tags, "Name": f"{name}-ecs"},
    )

    # Build and push image from ./code
    image = awsx.ecr.Image(
        f"{name}-image",
        repository_url=repo.repository_url,
        context=code_path,
        image_tag="latest",
        platform="linux/amd64",
    )

    return ECRContainerOutputs(
        repository=repo,
        image=image,
    )


def make_ecs_compute(
    name: str,
    networking: NetworkingOutputs,
    alb_sg_outputs: AlbSecurityGroupOutputs,
    ecr_image: awsx.ecr.Image,
    ecs_identity_outputs: ECSIdentityOutputs,
    ecs_log_group: aws.cloudwatch.LogGroup,
    env: EnvConfig,
    tags: dict[str, Any],
) -> ECSComputeOutputs:
    # ===== Create cluster
    cluster = aws.ecs.Cluster(
        f"{name}-ecs-cluster",
        name=f"{name}-ecs-cluster",
        settings=[
            aws.ecs.ClusterSettingArgs(
                name="containerInsights",
                value="enabled",
            )
        ],
        tags={**tags, "Name": f"{name}-ecs-cluster"},
    )

    # ===== Create task definition
    container_definitions = pulumi.Output.json_dumps(
        [
            {
                "image": ecr_image.image_uri,
                "name": f"{name}-app",
                "essential": True,
                "portMappings": [
                    {
                        "containerPort": 8000,
                        "protocol": "tcp",
                    }
                ],
                "logConfiguration": {
                    "logDriver": "awslogs",
                    "options": {
                        "awslogs-group": ecs_log_group.name,
                        "awslogs-region": env.region,
                        "awslogs-stream-prefix": "ecs",
                    },
                },
            }
        ]
    )
    task_definition = aws.ecs.TaskDefinition(
        f"{name}-ecs-task-defn",
        family=f"{name}",
        cpu="256",
        memory="512",
        network_mode="awsvpc",
        requires_compatibilities=["FARGATE"],
        execution_role_arn=ecs_identity_outputs.execution_role.arn,
        task_role_arn=ecs_identity_outputs.task_role.arn,
        container_definitions=container_definitions,
        tags={**tags, "Name": f"{name}-ecs-task-defn"},
        opts=pulumi.ResourceOptions(
            depends_on=[
                ecs_identity_outputs.execution_role,
                ecs_identity_outputs.task_role,
                ecs_log_group,
            ],
        ),
    )

    # ===== Attach task role policy
    task_role_policy_attachment = aws.iam.RolePolicyAttachment(
        f"{name}-ecs-task-role-policy-attachment",
        policy_arn=ecs_identity_outputs.task_role_policy.arn,
        role=ecs_identity_outputs.task_role.name,
    )

    # ===== Attach execution role policy
    execution_role_policy_attachment = aws.iam.RolePolicyAttachment(
        f"{name}-ecs-execution-role-policy-attachment",
        policy_arn=ecs_identity_outputs.execution_role_policy.arn,
        role=ecs_identity_outputs.execution_role.name,
    )

    # ===== Create alb target group
    alb_target_group = aws.alb.TargetGroup(
        f"{name}-alb-tg",
        name=f"{name}-alb-tg",
        port=8000,
        protocol="HTTP",
        target_type="ip",
        vpc_id=networking.vpc.id,
        health_check=aws.alb.TargetGroupHealthCheckArgs(
            enabled=True,
            healthy_threshold=3,
            path="/",
            timeout=5,
            interval=25,
        ),
        tags={**tags, "Name": f"{name}-alb-tg"},
    )

    # ===== Create application load balancer
    alb = aws.alb.LoadBalancer(
        f"{name}-alb",
        name=f"{name}-alb",
        load_balancer_type=aws.alb.LoadBalancerType.APPLICATION,
        ip_address_type=aws.alb.IpAddressType.IPV4,
        security_groups=[alb_sg_outputs.alb_external_sg.id],
        subnets=[subnet.id for subnet in networking.public_subnets],
        tags={**tags, "Name": f"{name}-alb"},
    )
    aws.alb.Listener(
        f"{name}-alb-http-listener",
        load_balancer_arn=alb.arn,
        port=80,
        protocol="HTTP",
        default_actions=[
            aws.alb.ListenerDefaultActionArgs(
                type="forward",
                forward=aws.alb.ListenerDefaultActionForwardArgs(
                    target_groups=[
                        aws.alb.ListenerDefaultActionForwardTargetGroupArgs(
                            arn=alb_target_group.arn,
                        )
                    ],
                ),
            )
        ],
    )

    # ===== Create ecs service
    aws.ecs.Service(
        f"{name}-service",
        name=f"{name}-service",
        cluster=cluster.id,
        task_definition=task_definition.arn,
        desired_count=1,
        load_balancers=[
            aws.ecs.ServiceLoadBalancerArgs(
                container_name=f"{name}-app",
                container_port=8000,
                target_group_arn=alb_target_group.arn,
            )
        ],
        capacity_provider_strategies=[
            aws.ecs.ServiceCapacityProviderStrategyArgs(
                capacity_provider="FARGATE",
                base=1,
                weight=100,
            )
        ],
        force_new_deployment=True,
        network_configuration=aws.ecs.ServiceNetworkConfigurationArgs(
            subnets=[subnet.id for subnet in networking.public_subnets],
            assign_public_ip=True,
            security_groups=[alb_sg_outputs.alb_internal_sg.id],
        ),
        tags={**tags, "Name": f"{name}-ecs-service"},
        opts=pulumi.ResourceOptions(
            depends_on=[
                task_role_policy_attachment,
                execution_role_policy_attachment,
            ],
        ),
    )
    return ECSComputeOutputs(
        alb=alb,
        cluster=cluster,
        task_defn=task_definition,
    )


def make_lambda_function_compute(
    name: str,
    lambda_identity_outputs: LambdaIdentityOutputs,
    env: EnvConfig,
    tags: dict[str, Any],
    path_to_handler_code: str = "code/lambda_function.py",
) -> LambdaComputeOutputs:
    # ===== Create lambda function
    function_name = f"{name}-ip-function"
    function = aws.lambda_.Function(
        function_name,
        name=function_name,
        description="Function to let you know what your IP address is.",
        region=env.region,
        memory_size=215,
        role=lambda_identity_outputs.role.arn,
        runtime=aws.lambda_.Runtime.PYTHON3D14,
        handler="lambda_function.lambda_handler",
        code=pulumi.AssetArchive(
            {
                Path(path_to_handler_code).name: pulumi.FileAsset(path_to_handler_code),
            }
        ),
        tags={**tags, "Name": function_name},
    )
    return LambdaComputeOutputs(function=function)
