from aws_cdk import (
    Duration,
    RemovalPolicy,
    Size,
    Stack,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3_deployment as deployment,
)
from constructs import Construct


class DistilleryBuild(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        account = Stack.of(self).account
        staged = s3.Bucket(
            self, 'staged',
            bucket_name='distillery-build-lukach-io',
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=RemovalPolicy.RETAIN,
        )
        deployment.BucketDeployment(
            self, 'DeployFunctionFile',
            sources=[deployment.Source.asset('cidr', exclude=['*', '!cidr.py'])],
            destination_bucket=staged,
            prune=False,
        )

        packages = s3.Bucket.from_bucket_name(self, 'packages', 'packages-use2-lukach-io')
        duckdb = lambda_.LayerVersion(
            self, 'duckdb', code=lambda_.Code.from_bucket(packages, 'duckdb.zip'),
            compatible_architectures=[lambda_.Architecture.ARM_64],
            compatible_runtimes=[lambda_.Runtime.PYTHON_3_14],
        )
        role = iam.Role(self, 'role', assumed_by=iam.ServicePrincipal('lambda.amazonaws.com'))
        role.add_managed_policy(iam.ManagedPolicy.from_aws_managed_policy_name(
            'service-role/AWSLambdaBasicExecutionRole'))
        role.add_to_policy(iam.PolicyStatement(
            actions=['s3:GetObject', 's3:PutObject'],
            resources=[staged.arn_for_objects('*')] + [
                f'arn:{self.partition}:s3:::distillery-cidr-{location}-lukach-io/*'
                for location in ('use1', 'use2', 'usw2')
            ],
        ))
        role.add_to_policy(iam.PolicyStatement(actions=['s3:ListBucket'],
                                                resources=[staged.bucket_arn]))
        role.add_to_policy(iam.PolicyStatement(
            actions=['lambda:UpdateFunctionCode', 'lambda:GetFunction', 'lambda:GetFunctionConfiguration'],
            resources=[
                f'arn:{self.partition}:lambda:{region}:{account}:function:cidr'
                for region in ('us-east-1', 'us-east-2', 'us-west-2')
            ],
        ))
        role.add_to_policy(iam.PolicyStatement(
            actions=['ssm:GetParameter', 'ssm:PutParameter'],
            resources=[f'arn:{self.partition}:ssm:{self.region}:{account}:parameter/distillery/sync-token'],
        ))

        build = lambda_.Function(
            self, 'build', function_name='distillerybuild',
            runtime=lambda_.Runtime.PYTHON_3_14, architecture=lambda_.Architecture.ARM_64,
            code=lambda_.Code.from_asset('aws'), handler='aws.handler',
            layers=[duckdb], role=role, timeout=Duration.minutes(15), memory_size=2048,
            ephemeral_storage_size=Size.gibibytes(1), reserved_concurrent_executions=1,
            environment={
                'S3_STAGED': staged.bucket_name,
                'S3_USE1': 'distillery-cidr-use1-lukach-io',
                'S3_USE2': 'distillery-cidr-use2-lukach-io',
                'S3_USW2': 'distillery-cidr-usw2-lukach-io',
            },
        )
        logs.LogGroup(self, 'logs', log_group_name='/aws/lambda/' + build.function_name,
                      retention=logs.RetentionDays.ONE_WEEK, removal_policy=RemovalPolicy.DESTROY)
        rule = events.Rule(self, 'hourly', schedule=events.Schedule.cron(
            minute='0', hour='*', month='*', week_day='*', year='*'))
        rule.add_target(targets.LambdaFunction(build))
