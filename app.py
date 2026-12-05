#!/usr/bin/env python3
import os

os.environ.setdefault('JSII_RUNTIME_PACKAGE_CACHE_ROOT', os.path.expanduser('~/.jsii-package-cache'))

import aws_cdk as cdk

from distillery.distillery_build import DistilleryBuild
from distillery.distillery_search import DistillerySearch
from distillery.distillery_stack import DistilleryStack

app = cdk.App()
search_stacks = []
for suffix, region in (('Use1', 'us-east-1'), ('Use2', 'us-east-2'), ('Usw2', 'us-west-2')):
    search_stacks.append(DistillerySearch(
        app, 'DistillerySearch' + suffix,
        env=cdk.Environment(account=os.getenv('CDK_DEFAULT_ACCOUNT'), region=region),
        synthesizer=cdk.DefaultStackSynthesizer(qualifier='lukach')
    ))

build = DistilleryBuild(
    app, 'DistilleryBuild',
    env=cdk.Environment(account=os.getenv('CDK_DEFAULT_ACCOUNT'), region='us-east-2'),
    synthesizer=cdk.DefaultStackSynthesizer(qualifier='lukach')
)
DistilleryStack(
    app, 'DistilleryStack',
    env=cdk.Environment(account=os.getenv('CDK_DEFAULT_ACCOUNT'), region='us-east-2'),
    synthesizer=cdk.DefaultStackSynthesizer(qualifier='lukach')
)
for stack in search_stacks:
    build.add_stack_dependency(stack)

cdk.Tags.of(app).add('Alias', 'distillery')
cdk.Tags.of(app).add('GitHub', 'https://github.com/jblukach/distillery')
cdk.Tags.of(app).add('Org', 'lukach.io')
app.synth()
