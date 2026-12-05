# Distillery

Distillery looks up IPv4 and IPv6 addresses in the [AWS IP ranges feed](https://ip-ranges.amazonaws.com/ip-ranges.json). It reports every matching AWS prefix, including overlapping services and regions. Other cloud and SaaS providers are not included.

## Lookup

The `cidr` Lambda supports HTTP API Gateway events, direct Lambda invocations, and MCP. The API Gateway route must be configured separately.

```bash
curl 'https://api.lukach.io/cidr?ip=8.8.8.8'
curl 'https://api.lukach.io/cidr/2600:1f18::1'
curl 'https://api.lukach.io/cidr?ip=8.8.8.8,1.1.1.1'
curl --request POST 'https://api.lukach.io/cidr' \
  --header 'content-type: application/json' \
  --data '{"ips":["8.8.8.8","2600:1f18::1"]}'
```

The `ip` query parameter may be repeated or comma-separated. A `GET /cidr` without an IP uses the request source IP. JSON bodies and direct events accept `ip` or `ips`. Results preserve input order; invalid addresses have individual errors and unmatched addresses have an empty `cidr` array.

```json
{
  "results": [
    {
      "ip": "192.0.2.1",
      "cidr": []
    }
  ],
  "requested_count": 1,
  "last_updated": "2026-01-01-00-00-00",
  "region": "us-east-1"
}
```

Each match has `prefix`, `region`, `service`, and `network_border_group`. `last_updated` is the feed's unmodified `createDate`; `region` at the top level is the Lambda's AWS region. Requests are limited to 300 addresses and 256 KiB bodies. Empty or oversized batches return `400`, oversized bodies return `413`, and insufficient execution time or a missing `cidr.duckdb` returns `503` for HTTP requests.

Direct invocation returns the payload without an HTTP envelope:

```python
import boto3
import json

client = boto3.client('lambda', region_name='us-east-1')
response = client.invoke(
    FunctionName='arn:aws:lambda:us-east-1:ACCOUNT_ID:function:cidr',
    Payload=json.dumps({'ips': ['8.8.8.8', '2600:1f18::1']}),
)
payload = json.load(response['Payload'])
```

The caller also needs an identity policy permitting `lambda:InvokeFunction`. The regional `/account/agent`, `/account/api`, and `/account/beta` SSM parameters define the accounts allowed to invoke `cidr`. API Gateway invocation is restricted to the API account and `cidr` routes.

MCP JSON-RPC supports `initialize`, `notifications/initialized`, `tools/list`, and `tools/call` with the `cidr_lookup` tool. Tool arguments accept `ip` or `ips`, and results include both text and `structuredContent`.

## Build and deployment

The `distillerybuild` Lambda runs `aws/aws.py` in `us-east-2` and downloads the AWS feed using Python's `urllib` on `cron(0 * * * ? *)` (hourly UTC). If its `syncToken` equals the last successfully deployed token, it does not build or update anything. Otherwise it builds a DuckDB database from `prefixes` (IPv4) and `ipv6_prefixes` (IPv6), packages it with `cidr.py`, and updates `cidr` in `us-east-1`, `us-east-2`, and `us-west-2`. It verifies each regional update before recording the token; failures are retried on the next run. The build is serialized to prevent overlapping updates.

The database contains a sorted `prefixes` table with packed binary start and end addresses and AWS attributes, and a `metadata` table containing `sync_token` and `last_updated`. Binary address comparisons support the full IPv6 range without integer overflow. The database is stored in the build bucket, the successfully deployed token is stored in the `/distillery/sync-token` SSM parameter in `us-east-2`, and regional buckets hold the deployment package.

Deploy initially with `cdk deploy --all` using the intended AWS account. `DistilleryStack` provisions the GitHub Actions OIDC provider and `distillery-github-actions` role, restricted to `jblukach/distillery`; set the repository's `ROLE` secret to its `GitHubActionsRoleArn` output. The workflow uses the `distillery` CodeBuild GitHub Actions runner, deploys the regional search and OIDC stacks, then deploys the builder stack in `us-east-2`. It sets `/distillery/sync-token` to the literal value `EMPTY` (Parameter Store does not accept an empty value), then synchronously invokes `distillerybuild` and checks for a successful deployment. The builder replaces `EMPTY` with the feed token only after all regional updates succeed. Pushes to `main`, manual workflow dispatches, and a monthly schedule at 02:00 UTC on the first day of the month trigger this process.

The regional `packages-use1-lukach-io`, `packages-use2-lukach-io`, and `packages-usw2-lukach-io` buckets must each contain the same `duckdb.zip` version for ARM64 Python 3.14, as in the OSINT project. The regional account parameters and CDK bootstrap qualifier `lukach` must already exist. After a manual CDK deployment, force the builder to deploy even if the feed token is unchanged:

```bash
aws lambda invoke \
  --function-name distillerybuild \
  --region us-east-2 \
  --cli-binary-format raw-in-base64-out \
  --payload '{"force":true}' \
  build-response.json
```

Add `--profile cidr` when running the command locally.

CDK initially deploys `cidr/cidr.py` without a database. When the search stack updates that asset, lookups cannot succeed until the builder deploys the bundled code and database. If the workflow fails before resetting the token, rerun it or invoke the builder with `force: true`; an hourly invocation may otherwise skip an unchanged feed.

This is a breaking rewrite. Existing SQLite data, old provider Lambdas and their stacks are not used; CDK does not automatically delete stacks removed from the app. Before deploying, remove or otherwise migrate old stacks that own the existing `cidr` functions. If the old `DistilleryStackUse2` still owns the GitHub OIDC provider, decommission or migrate it before deploying `DistilleryStack`, then update the workflow to use the new `GitHubActionsRoleArn` output. Review resources and preserve any data you need before deleting old stacks or buckets.

## Development

Install the CDK requirements plus `boto3` and `duckdb` for local tests, then run:

```bash
python -m unittest discover -s tests -v
```
