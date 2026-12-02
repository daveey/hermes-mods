"""Small test-side protobuf wire decoder, independent of the production encoder."""
import struct


def fields(raw):
    i = 0
    def integer():
        nonlocal i
        n, shift = 0, 0
        while True:
            b = raw[i]; i += 1
            n |= (b & 127) << shift
            if b < 128:
                return n
            shift += 7
    result = {}
    while i < len(raw):
        tag = integer(); number, wire = tag >> 3, tag & 7
        if wire == 2:
            size = integer(); value = raw[i:i+size]; i += size
        elif wire == 1:
            value = raw[i:i+8]; i += 8
        elif wire == 0:
            value = integer()
        else:
            raise AssertionError(wire)
        result.setdefault(number, []).append(value)
    return result


def packed(raw):
    value, shift = 0, 0
    for byte in raw:
        value |= (byte & 127) << shift
        if byte < 128:
            yield value
            value, shift = 0, 0
        else:
            shift += 7
    assert shift == 0


def decode(raw):
    resources = []
    for resource in fields(raw).get(1, []):
        scopes = []
        for scope in fields(resource).get(2, []):
            metrics = []
            for metric in fields(scope).get(2, []):
                m = fields(metric); exponential = 10 in m
                if 5 in m:  # gauge: OTLP Gauge.data_points is field 1
                    points = []
                    for point in fields(m[5][0]).get(1, []):
                        p = fields(point)
                        points.append(dict(attributes=[{'key': fields(a)[1][0].decode(),
                            'value': {'stringValue': fields(fields(a)[2][0])[1][0].decode()}} for a in p.get(7, [])],
                            timeUnixNano=str(struct.unpack('<Q', p[3][0])[0]), asDouble=struct.unpack('<d', p[4][0])[0]))
                    metrics.append({'name': m[1][0].decode(), 'gauge': {'dataPoints': points}})
                    continue
                h = fields(m[10 if exponential else 9][0]); points = []
                for point in h.get(1, []):
                    p = fields(point); attrs = []
                    for attr in p.get(1 if exponential else 9, []):
                        a = fields(attr)
                        attrs.append({'key': a[1][0].decode(), 'value': {'stringValue': fields(a[2][0])[1][0].decode()}})
                    if exponential:
                        b = fields(p[8][0])
                        offset = b[1][0]
                        scale = p[6][0]
                        points.append(dict(attributes=attrs, count=str(struct.unpack('<Q', p[4][0])[0]),
                            sum=struct.unpack('<d', p[5][0])[0],
                            startTimeUnixNano=str(struct.unpack('<Q', p[2][0])[0]),
                            timeUnixNano=str(struct.unpack('<Q', p[3][0])[0]),
                            scale=(scale >> 1) ^ -(scale & 1),
                            zeroCount=str(struct.unpack('<Q', p[7][0])[0]),
                            zeroThreshold=struct.unpack('<d', p[14][0])[0],
                            positive={'offset': (offset >> 1) ^ -(offset & 1),
                                      'bucketCounts': [str(n) for n in packed(b[2][0])]}))
                        continue
                    counts, bounds = p[6][0], p[7][0]
                    points.append(dict(attributes=attrs, count=str(struct.unpack('<Q', p[4][0])[0]),
                        sum=struct.unpack('<d', p[5][0])[0],
                        startTimeUnixNano=str(struct.unpack('<Q', p[2][0])[0]),
                        timeUnixNano=str(struct.unpack('<Q', p[3][0])[0]),
                        bucketCounts=[str(x[0]) for x in struct.iter_unpack('<Q', counts)],
                        explicitBounds=[x[0] for x in struct.iter_unpack('<d', bounds)]))
                metrics.append({'name': m[1][0].decode(), ('exponentialHistogram' if exponential else 'histogram'): {'dataPoints': points, 'aggregationTemporality': h[2][0]}})
            scopes.append({'metrics': metrics})
        resources.append({'scopeMetrics': scopes})
    return {'resourceMetrics': resources}
