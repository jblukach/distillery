import base64
import csv
import hashlib
import ipaddress
import json
import os
import tempfile
import zipfile
from urllib.request import Request, urlopen

import boto3
import duckdb
from botocore.exceptions import ClientError


URL = 'https://ip-ranges.amazonaws.com/ip-ranges.json'
SSM_SYNC_TOKEN = '/distillery/sync-token'
REGIONS = (
    ('us-east-1', 'S3_USE1'),
    ('us-east-2', 'S3_USE2'),
    ('us-west-2', 'S3_USW2'),
)


def build_database(feed, directory):
    rows_path = os.path.join(directory, 'prefixes.csv')
    db_path = os.path.join(directory, 'cidr.duckdb')
    count = 0
    with open(rows_path, 'w', newline='', encoding='utf-8') as output:
        writer = csv.writer(output)
        for key, prefix_key, version in (
            ('prefixes', 'ip_prefix', 4), ('ipv6_prefixes', 'ipv6_prefix', 6)
        ):
            for entry in feed[key]:
                network = ipaddress.ip_network(entry[prefix_key], strict=True)
                if network.version != version:
                    raise ValueError(f'Unexpected address family: {network}')
                writer.writerow((
                    version, network.network_address.packed.hex(), network.broadcast_address.packed.hex(),
                    str(network), entry['region'], entry['service'], entry['network_border_group']
                ))
                count += 1
    if not count:
        raise ValueError('AWS IP range feed contains no prefixes')

    with duckdb.connect(db_path) as db:
        db.execute("""
            CREATE TABLE prefixes AS
            SELECT family, unhex(first_ip) AS first_ip, unhex(last_ip) AS last_ip,
                   cidr, region, service, network_border_group
            FROM read_csv(?, header=false, columns={
                'family': 'UTINYINT', 'first_ip': 'VARCHAR', 'last_ip': 'VARCHAR',
                'cidr': 'VARCHAR', 'region': 'VARCHAR', 'service': 'VARCHAR',
                'network_border_group': 'VARCHAR'
            })
            ORDER BY family, first_ip, last_ip, cidr, region, service, network_border_group
        """, [rows_path])
        db.execute('CREATE TABLE metadata AS SELECT ?::VARCHAR AS sync_token, ?::VARCHAR AS last_updated',
                   [feed['syncToken'], feed['createDate']])
        db.execute('CHECKPOINT')
    return db_path


def handler(event, context):
    s3 = boto3.client('s3')
    ssm = boto3.client('ssm')
    staged = os.environ['S3_STAGED']
    request = Request(URL, headers={'User-Agent': 'Distillery (https://github.com/jblukach/distillery)'})
    with urlopen(request, timeout=60) as response:
        feed = json.load(response)
    token = feed['syncToken']
    if not isinstance(token, str) or not token or not isinstance(feed['createDate'], str) or not feed['createDate']:
        raise ValueError('Invalid AWS IP range metadata')
    try:
        state = ssm.get_parameter(Name=SSM_SYNC_TOKEN)['Parameter']['Value']
    except ClientError as error:
        if error.response['Error']['Code'] != 'ParameterNotFound':
            raise
        state = None
    force = isinstance(event, dict) and event.get('force') is True
    if state == token and not force:
        print(f'AWS syncToken {token} unchanged; skipping build and deployment')
        return {'updated': False, 'syncToken': token}

    with tempfile.TemporaryDirectory(prefix='distillery-') as directory:
        db_path = build_database(feed, directory)
        source_path = os.path.join(directory, 'cidr.py')
        package_path = os.path.join(directory, 'cidr.zip')
        s3.download_file(staged, 'cidr.py', source_path)
        with zipfile.ZipFile(package_path, 'w', compression=zipfile.ZIP_DEFLATED) as package:
            package.write(source_path, 'cidr.py')
            package.write(db_path, 'cidr.duckdb')
        with open(package_path, 'rb') as package:
            digest = base64.b64encode(hashlib.file_digest(package, 'sha256').digest()).decode('ascii')
        s3.upload_file(db_path, staged, 'cidr.duckdb')
        for region, bucket_variable in REGIONS:
            bucket = os.environ[bucket_variable]
            boto3.client('s3', region_name=region).upload_file(package_path, bucket, 'cidr.zip')
            client = boto3.client('lambda', region_name=region)
            client.update_function_code(FunctionName='cidr', S3Bucket=bucket, S3Key='cidr.zip')
            client.get_waiter('function_updated_v2').wait(FunctionName='cidr')
            config = client.get_function_configuration(FunctionName='cidr')
            if config.get('LastUpdateStatus') != 'Successful' or config.get('CodeSha256') != digest:
                raise RuntimeError(f'Regional deployment verification failed for {region}: {config}')
        ssm.put_parameter(Name=SSM_SYNC_TOKEN, Type='String', Value=token, Overwrite=True)
    return {'updated': True, 'syncToken': token, 'last_updated': feed['createDate']}
