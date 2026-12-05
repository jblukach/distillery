import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError


ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load('distillery_build_handler', 'aws/aws.py')
cidr = load('distillery_cidr_handler', 'cidr/cidr.py')
invoke_build = load('invoke_build', 'scripts/invoke_build.py')

FEED = {
    'syncToken': '123',
    'createDate': '2026-01-02-03-04-05',
    'prefixes': [
        {'ip_prefix': '1.2.3.0/24', 'region': 'us-east-1', 'service': 'AMAZON',
         'network_border_group': 'us-east-1'},
        {'ip_prefix': '1.2.3.0/25', 'region': 'us-east-1', 'service': 'EC2',
         'network_border_group': 'us-east-1'},
    ],
    'ipv6_prefixes': [
        {'ipv6_prefix': 'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ff00/120', 'region': 'global',
         'service': 'AMAZON', 'network_border_group': 'global'}
    ],
}


class LookupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        build.build_database(FEED, self.directory.name)
        self.path = patch.object(cidr, 'Path', return_value=Path(self.directory.name) / 'cidr.py')
        self.path.start()
        self.addCleanup(self.path.stop)

    def test_ranges_overlaps_boundaries_and_errors(self):
        result = cidr.handler({'ips': [
            '1.2.3.0', '1.2.3.127', '1.2.3.128', '1.2.4.0',
            'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff', '::1', 'invalid'
        ]}, None)
        self.assertEqual([len(item.get('cidr', [])) for item in result['results']], [2, 2, 1, 0, 1, 0, 0])
        self.assertEqual(result['results'][4]['cidr'][0]['prefix'], FEED['ipv6_prefixes'][0]['ipv6_prefix'])
        self.assertIn('error', result['results'][-1])
        self.assertEqual(result['last_updated'], FEED['createDate'])

    def test_http_and_mcp(self):
        event = {'rawPath': '/cidr', 'rawQueryString': 'ip=1.2.3.1',
                 'requestContext': {'http': {'method': 'GET'}}}
        response = cidr.handler(event, None)
        self.assertEqual(response['statusCode'], 200)
        self.assertEqual(len(json.loads(response['body'])['results'][0]['cidr']), 2)
        event = {'body': json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                     'params': {'name': 'cidr_lookup', 'arguments': {'ip': '1.2.3.1'}}})}
        result = json.loads(cidr.handler(event, None)['body'])['result']
        self.assertFalse(result['isError'])
        self.assertEqual(len(result['structuredContent']['results'][0]['cidr']), 2)

    def test_missing_database(self):
        (Path(self.directory.name) / 'cidr.duckdb').unlink()
        error = {'error': 'Missing cidr.duckdb database'}
        self.assertEqual(cidr.handler({'ip': '1.2.3.1'}, None), error)
        response = cidr.handler({'rawPath': '/cidr', 'rawQueryString': 'ip=1.2.3.1'}, None)
        self.assertEqual(response['statusCode'], 503)
        self.assertEqual(json.loads(response['body']), error)
        event = {'body': json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                     'params': {'name': 'cidr_lookup', 'arguments': {'ip': '1.2.3.1'}}})}
        result = json.loads(cidr.handler(event, None)['body'])['result']
        self.assertTrue(result['isError'])
        self.assertEqual(result['structuredContent'], error)
        self.assertEqual(json.loads(result['content'][0]['text']), error)

    def test_input_limits(self):
        result = cidr.handler({'ips': ['1.2.3.1'] * 300}, None)
        self.assertEqual(result['requested_count'], 300)
        self.assertEqual(len(result['results']), 300)
        self.assertIn('error', cidr.handler({'ips': ['1.2.3.1'] * 301}, None))
        response = cidr.handler({'body': 'x' * 262145}, None)
        self.assertEqual(response['statusCode'], 413)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.s3 = MagicMock()
        self.ssm = MagicMock()
        self.clients = {region: MagicMock() for region, _ in build.REGIONS}
        self.env = patch.dict(os.environ, {'S3_STAGED': 'stage', 'S3_USE1': 'one',
                                           'S3_USE2': 'two', 'S3_USW2': 'three'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.opener = patch.object(build, 'urlopen')
        self.open = self.opener.start()
        self.addCleanup(self.opener.stop)
        self.open.return_value.__enter__.return_value = io.BytesIO(json.dumps(FEED).encode())
        self.client = patch.object(build.boto3, 'client', side_effect=self.make_client)
        self.client.start()
        self.addCleanup(self.client.stop)

    def make_client(self, service, region_name=None):
        if service == 'lambda':
            return self.clients[region_name]
        if service == 'ssm':
            return self.ssm
        return self.s3

    def test_unchanged_token_skips_build(self):
        self.ssm.get_parameter.return_value = {'Parameter': {'Value': '123'}}
        self.assertFalse(build.handler({}, None)['updated'])
        self.s3.upload_file.assert_not_called()
        self.ssm.put_parameter.assert_not_called()
        for client in self.clients.values():
            client.update_function_code.assert_not_called()

    def test_failure_does_not_commit_token(self):
        self.ssm.get_parameter.side_effect = ClientError(
            {'Error': {'Code': 'ParameterNotFound'}}, 'GetParameter')
        self.s3.download_file.side_effect = lambda bucket, key, path: Path(path).write_text('pass')
        self.clients['us-east-1'].get_function_configuration.return_value = {
            'LastUpdateStatus': 'Failed'}
        with self.assertRaises(RuntimeError):
            build.handler({}, None)
        self.ssm.put_parameter.assert_not_called()

    def test_force_redeploys_unchanged_token(self):
        self.ssm.get_parameter.return_value = {'Parameter': {'Value': FEED['syncToken']}}
        self.s3.download_file.side_effect = lambda bucket, key, path: Path(path).write_text('handler')
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / 'cidr.duckdb'
            db_path.write_bytes(b'database')
            with patch.object(build, 'build_database', return_value=str(db_path)):
                with patch.object(build.hashlib, 'file_digest') as digest:
                    digest.return_value.digest.return_value = b'checksum'
                    for client in self.clients.values():
                        client.get_function_configuration.return_value = {
                            'LastUpdateStatus': 'Successful', 'CodeSha256': 'Y2hlY2tzdW0='}
                    result = build.handler({'force': True}, None)
        self.assertTrue(result['updated'])
        self.ssm.put_parameter.assert_called_once_with(
            Name=build.SSM_SYNC_TOKEN, Type='String', Value=FEED['syncToken'], Overwrite=True)
        for client in self.clients.values():
            client.update_function_code.assert_called_once()

    def test_all_regions_verified_before_commit(self):
        self.ssm.get_parameter.return_value = {'Parameter': {'Value': 'old'}}
        self.s3.download_file.side_effect = lambda bucket, key, path: Path(path).write_text('pass')
        with patch.object(build.hashlib, 'file_digest') as digest:
            digest.return_value.digest.return_value = b'checksum'
            for client in self.clients.values():
                client.get_function_configuration.return_value = {
                    'LastUpdateStatus': 'Successful', 'CodeSha256': 'Y2hlY2tzdW0='}
            result = build.handler({}, None)
        self.assertTrue(result['updated'])
        self.assertEqual(result['last_updated'], FEED['createDate'])
        self.ssm.put_parameter.assert_called_once_with(
            Name=build.SSM_SYNC_TOKEN, Type='String', Value='123', Overwrite=True)
        for client in self.clients.values():
            client.update_function_code.assert_called_once()
            client.get_waiter.return_value.wait.assert_called_once()


class BuildInvocationTests(unittest.TestCase):
    def test_checks_invocation_and_deployment_result(self):
        cases = [
            ({'StatusCode': 200}, {'updated': True}, False),
            ({'StatusCode': 200, 'FunctionError': 'Unhandled'}, {'errorMessage': 'failed'}, True),
            ({'StatusCode': 200}, {'updated': False}, True),
        ]
        for metadata, response, fails in cases:
            with self.subTest(metadata=metadata, response=response):
                def invoke(command, **kwargs):
                    Path(command[-1]).write_text(json.dumps(response), encoding='utf-8')
                    return CompletedProcess(command, 0, stdout=json.dumps(metadata))

                with patch.object(invoke_build.subprocess, 'run', side_effect=invoke):
                    if fails:
                        with self.assertRaises(SystemExit):
                            invoke_build.main()
                    else:
                        invoke_build.main()


if __name__ == '__main__':
    unittest.main()
