import base64
import binascii
import ipaddress
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, unquote

import duckdb

MAX_IPS = 300
MAX_BODY_BYTES = 262144


def _append(values, candidate):
    if isinstance(candidate, str):
        values.extend(part.strip() for part in candidate.split(',') if part.strip())
    elif isinstance(candidate, list):
        for item in candidate:
            _append(values, item)


def _body(event):
    body = event.get('body')
    if body is None:
        return None
    if not isinstance(body, str):
        raise ValueError('Request body must be a string')
    if event.get('isBase64Encoded'):
        try:
            body = base64.b64decode(body, validate=True).decode('utf-8')
        except (binascii.Error, UnicodeDecodeError) as error:
            raise ValueError('Invalid base64 request body') from error
    if len(body.encode('utf-8')) > MAX_BODY_BYTES:
        raise ValueError('Request body too large')
    if not body.strip():
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError as error:
        raise ValueError('Invalid JSON request body') from error


def _inputs(event, body):
    values = []
    path = event.get('rawPath')
    if isinstance(path, str) and '/cidr/' in path.rstrip('/'):
        _append(values, unquote(path.rstrip('/').rsplit('/', 1)[-1]))
    query = event.get('rawQueryString')
    if isinstance(query, str):
        for value in parse_qs(query).get('ip', []):
            _append(values, value)
    _append(values, event.get('ip'))
    _append(values, event.get('ips'))
    if isinstance(body, dict):
        _append(values, body.get('ip'))
        _append(values, body.get('ips'))
    elif isinstance(body, list):
        _append(values, body)
    if not values:
        request = event.get('requestContext')
        http = request.get('http', {}) if isinstance(request, dict) else {}
        if (isinstance(http, dict) and str(http.get('method', '')).upper() == 'GET'
                and isinstance(path, str) and path.rstrip('/') in ('/cidr', '/net/cidr')):
            _append(values, http.get('sourceIp'))
    return values


def _lookup(event, body, context):
    values = _inputs(event, body)
    if not values:
        return 400, {'error': 'At least one IP address is required'}
    if len(values) > MAX_IPS:
        return 400, {'error': f'Too many IPs requested: {len(values)}. Maximum allowed is {MAX_IPS}'}
    database = Path(__file__).parent / 'cidr.duckdb'
    if not database.is_file():
        return 503, {'error': 'Missing cidr.duckdb database'}
    results = []
    cache = {}
    with duckdb.connect(str(database), read_only=True) as db:
        updated = db.execute('SELECT last_updated FROM metadata').fetchone()[0]
        for value in values:
            if context is not None and context.get_remaining_time_in_millis() < 1500:
                return 503, {'error': 'Insufficient processing time remaining. Reduce batch size and retry.'}
            try:
                address = ipaddress.ip_address(value)
                if getattr(address, 'scope_id', None):
                    raise ValueError('Scoped IPv6 addresses are not supported')
            except ValueError:
                results.append({'ip': value, 'error': f'Invalid IP address: {value}'})
                continue
            text = str(address)
            if text not in cache:
                rows = db.execute("""
                    SELECT cidr, region, service, network_border_group FROM prefixes
                    WHERE family = ? AND first_ip <= ? AND last_ip >= ?
                    ORDER BY cidr, region, service, network_border_group
                """, [address.version, address.packed, address.packed]).fetchall()
                cache[text] = {
                    'ip': text,
                    'cidr': [
                        {'prefix': prefix, 'region': region, 'service': service,
                         'network_border_group': border}
                        for prefix, region, service, border in rows
                    ]
                }
            results.append(cache[text])
    payload = {'results': results, 'requested_count': len(values), 'last_updated': updated}
    if os.environ.get('AWS_REGION'):
        payload['region'] = os.environ['AWS_REGION']
    return 200, payload


def lookup(event, context=None):
    return _lookup(event or {}, None, context)[1]


def _response(status, payload):
    return {'statusCode': status, 'headers': {'content-type': 'application/json'},
            'body': json.dumps(payload, indent=4)}


def _mcp(request, context):
    request_id = request.get('id')
    method = request['method']
    if method == 'notifications/initialized':
        return _response(202, {})
    if method == 'initialize':
        result = {'protocolVersion': '2025-03-26', 'capabilities': {'tools': {'listChanged': False}},
                  'serverInfo': {'name': 'cidr', 'version': '1.0.0'}}
    elif method == 'tools/list':
        result = {'tools': [{
            'name': 'cidr_lookup', 'description': 'Look up AWS IP ranges containing IP addresses.',
            'inputSchema': {
                'type': 'object',
                'properties': {'ip': {'type': 'string'}, 'ips': {'type': 'array', 'items': {'type': 'string'}}},
                'anyOf': [{'required': ['ip']}, {'required': ['ips']}],
                'additionalProperties': False,
            },
        }]}
    elif method == 'tools/call':
        params = request.get('params')
        if not isinstance(params, dict) or params.get('name') != 'cidr_lookup':
            return _response(200, {'jsonrpc': '2.0', 'id': request_id,
                                   'error': {'code': -32602, 'message': 'Unknown tool. Use cidr_lookup.'}})
        arguments = params.get('arguments', {})
        if not isinstance(arguments, dict):
            return _response(200, {'jsonrpc': '2.0', 'id': request_id,
                                   'error': {'code': -32602, 'message': 'Tool arguments must be an object.'}})
        status, payload = _lookup(arguments, None, context)
        result = {'content': [{'type': 'text', 'text': json.dumps(payload, separators=(',', ':'))}],
                  'structuredContent': payload, 'isError': status >= 400}
    else:
        return _response(200, {'jsonrpc': '2.0', 'id': request_id,
                               'error': {'code': -32601, 'message': f'Method not found: {method}'}})
    return _response(200, {'jsonrpc': '2.0', 'id': request_id, 'result': result})


def handler(event, context):
    event = event or {}
    http = any(key in event for key in ('body', 'headers', 'rawPath', 'rawQueryString', 'requestContext'))
    try:
        body = _body(event)
    except ValueError as error:
        payload = {'error': str(error)}
        return _response(413 if str(error) == 'Request body too large' else 400, payload) if http else payload
    if isinstance(body, dict) and body.get('jsonrpc') == '2.0' and isinstance(body.get('method'), str):
        return _mcp(body, context)
    status, payload = _lookup(event, body, context)
    return _response(status, payload) if http else payload
