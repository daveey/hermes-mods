"""Minimal dependency-free OTLP protobuf encoder for explicit histogram metrics.

Only the OTLP ExportMetricsServiceRequest fields emitted by exporter are supported.
Field numbers follow opentelemetry/proto/{metrics,resource,common}/v1/*.proto.
"""
import struct


def varint(value):
    value = int(value)
    if value < 0 or value >= 1 << 64:
        raise ValueError('unsigned 64-bit integer required')
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(number, value):
    if isinstance(value, str):
        value = value.encode('utf-8')
    return varint(number << 3 | 2) + varint(len(value)) + value


def fixed(number, value):
    return varint(number << 3 | 1) + struct.pack('<Q', int(value))


def double(number, value):
    return varint(number << 3 | 1) + struct.pack('<d', value)


def attributes(items, number):
    return b''.join(field(number, field(1, a['key']) + field(2, field(1, a['value']['stringValue']))) for a in items)


def encode(body):
    resources = []
    for resource in body['resourceMetrics']:
        scopes = []
        for scope in resource['scopeMetrics']:
            metrics = []
            for metric in scope['metrics']:
                points = []
                for point in metric['histogram']['dataPoints']:
                    points.append(field(1,
                        attributes(point['attributes'], 9)
                        + fixed(2, point['startTimeUnixNano'])
                        + fixed(3, point['timeUnixNano'])
                        + fixed(4, point['count'])
                        + double(5, point['sum'])
                        + field(6, b''.join(struct.pack('<Q', int(n)) for n in point['bucketCounts']))
                        + field(7, b''.join(struct.pack('<d', n) for n in point['explicitBounds']))))
                histogram = b''.join(points) + varint(2 << 3) + varint(metric['histogram']['aggregationTemporality'])
                metrics.append(field(2, field(1, metric['name']) + field(3, metric['unit']) + field(9, histogram)))
            scopes.append(field(2, field(1, field(1, scope['scope']['name'])) + b''.join(metrics)))
        resources.append(field(1, field(1, attributes(resource['resource']['attributes'], 1)) + b''.join(scopes)))
    return b''.join(resources)
