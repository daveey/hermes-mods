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


def decode(raw):
    resources = []
    for resource in fields(raw).get(1, []):
        scopes = []
        for scope in fields(resource).get(2, []):
            metrics = []
            for metric in fields(scope).get(2, []):
                m = fields(metric); h = fields(m[9][0]); points = []
                for point in h.get(1, []):
                    p = fields(point); attrs = []
                    for attr in p.get(9, []):
                        a = fields(attr)
                        attrs.append({'key': a[1][0].decode(), 'value': {'stringValue': fields(a[2][0])[1][0].decode()}})
                    counts, bounds = p[6][0], p[7][0]
                    points.append(dict(attributes=attrs, count=str(struct.unpack('<Q', p[4][0])[0]),
                        sum=struct.unpack('<d', p[5][0])[0],
                        startTimeUnixNano=str(struct.unpack('<Q', p[2][0])[0]),
                        timeUnixNano=str(struct.unpack('<Q', p[3][0])[0]),
                        bucketCounts=[str(x[0]) for x in struct.iter_unpack('<Q', counts)],
                        explicitBounds=[x[0] for x in struct.iter_unpack('<d', bounds)]))
                metrics.append({'name': m[1][0].decode(), 'histogram': {'dataPoints': points, 'aggregationTemporality': h[2][0]}})
            scopes.append({'metrics': metrics})
        resources.append({'scopeMetrics': scopes})
    return {'resourceMetrics': resources}
