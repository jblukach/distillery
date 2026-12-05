from aws_cdk import (
    CfnOutput,
    Stack,
    aws_iam as iam,
)
from constructs import Construct


class DistilleryStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        account = Stack.of(self).account
        provider = iam.OpenIdConnectProvider(
            self, 'github-provider',
            url='https://token.actions.githubusercontent.com',
            client_ids=['sts.amazonaws.com'],
        )
        github = iam.Role(
            self, 'github-actions',
            role_name='distillery-github-actions',
            assumed_by=iam.WebIdentityPrincipal(
                provider.open_id_connect_provider_arn,
            ).with_conditions({
                'StringLike': {
                    'token.actions.githubusercontent.com:sub': 'repo:jblukach@84751182/distillery@416547510:*',
                },
            }),
        )
        github.add_managed_policy(iam.ManagedPolicy.from_aws_managed_policy_name('ReadOnlyAccess'))
        github.add_to_policy(iam.PolicyStatement(
            actions=[
                'cloudformation:CreateChangeSet',
                'cloudformation:DeleteChangeSet',
                'cloudformation:DescribeChangeSet',
                'cloudformation:DescribeStacks',
                'cloudformation:ExecuteChangeSet',
                'cloudformation:CreateStack',
                'cloudformation:UpdateStack',
                'cloudformation:RollbackStack',
                'cloudformation:ContinueUpdateRollback',
                'cloudformation:DescribeStackEvents',
                'cloudformation:GetTemplate',
                'cloudformation:DeleteStack',
                'cloudformation:UpdateTerminationProtection',
                'cloudformation:GetTemplateSummary',
            ],
            resources=['*'],
        ))
        github.add_to_policy(iam.PolicyStatement(
            actions=[
                's3:GetObject*',
                's3:GetBucket*',
                's3:List*',
                's3:Abort*',
                's3:DeleteObject*',
                's3:PutObject*',
            ],
            resources=['*'],
        ))
        for region in ('us-east-1', 'us-east-2', 'us-west-2'):
            github.add_to_policy(iam.PolicyStatement(
                actions=[
                    'kms:Decrypt',
                    'kms:DescribeKey',
                    'kms:Encrypt',
                    'kms:ReEncrypt*',
                    'kms:GenerateDataKey*',
                ],
                resources=['*'],
                conditions={'StringEquals': {'kms:ViaService': f's3.{region}.amazonaws.com'}},
            ))
        github.add_to_policy(iam.PolicyStatement(
            actions=['iam:PassRole'],
            resources=[
                f'arn:{self.partition}:iam::{account}:role/cdk-lukach-cfn-exec-role-{account}-{region}'
                for region in ('us-east-1', 'us-east-2', 'us-west-2')
            ],
        ))
        github.add_to_policy(iam.PolicyStatement(
            actions=['sts:GetCallerIdentity'],
            resources=['*'],
        ))
        github.add_to_policy(iam.PolicyStatement(
            actions=['lambda:InvokeFunction'],
            resources=[f'arn:{self.partition}:lambda:us-east-2:{account}:function:distillerybuild'],
        ))
        github.add_to_policy(iam.PolicyStatement(
            actions=['ssm:PutParameter'],
            resources=[f'arn:{self.partition}:ssm:us-east-2:{account}:parameter/distillery/sync-token'],
        ))
        github.add_to_policy(iam.PolicyStatement(
            actions=['ssm:GetParameter', 'ssm:GetParameters'],
            resources=[
                f'arn:{self.partition}:ssm:{region}:{account}:parameter/cdk-bootstrap/lukach/version'
                for region in ('us-east-1', 'us-east-2', 'us-west-2')
            ],
        ))
        CfnOutput(self, 'GitHubActionsRoleArn', value=github.role_arn)
