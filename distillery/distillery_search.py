from aws_cdk import (
    Duration,
    RemovalPolicy,
    Stack,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_ssm as ssm,
)
from constructs import Construct


class DistillerySearch(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        location = {'us-east-1': 'use1', 'us-east-2': 'use2', 'us-west-2': 'usw2'}[self.region]
        s3.Bucket(
            self, 'staged', bucket_name=f'distillery-cidr-{location}-lukach-io',
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL, enforce_ssl=True,
            removal_policy=RemovalPolicy.RETAIN,
        )
        packages = s3.Bucket.from_bucket_name(self, 'packages', f'packages-{location}-lukach-io')
        duckdb = lambda_.LayerVersion(
            self, 'duckdb', code=lambda_.Code.from_bucket(packages, 'duckdb.zip'),
            compatible_architectures=[lambda_.Architecture.ARM_64],
            compatible_runtimes=[lambda_.Runtime.PYTHON_3_14],
        )
        function = lambda_.Function(
            self, 'cidr', function_name='cidr',
            runtime=lambda_.Runtime.PYTHON_3_14, architecture=lambda_.Architecture.ARM_64,
            code=lambda_.Code.from_asset('cidr', exclude=['*', '!cidr.py']), handler='cidr.handler',
            layers=[duckdb], timeout=Duration.seconds(30), memory_size=512,
            reserved_concurrent_executions=10,
        )
        for name in ('agent', 'beta'):
            account = ssm.StringParameter.value_for_string_parameter(self, f'/account/{name}')
            function.grant_invoke(iam.AccountPrincipal(account))
        api = ssm.StringParameter.value_for_string_parameter(self, '/account/api')
        function.grant_invoke(iam.AccountPrincipal(api))
        function.add_permission(
            'ApiGateway', principal=iam.ServicePrincipal('apigateway.amazonaws.com'),
            action='lambda:InvokeFunction', source_account=api,
            source_arn=f'arn:{self.partition}:execute-api:{self.region}:{api}:*/*/*/cidr*',
        )
        logs.LogGroup(self, 'logs', log_group_name='/aws/lambda/cidr',
                      retention=logs.RetentionDays.ONE_WEEK, removal_policy=RemovalPolicy.DESTROY)
