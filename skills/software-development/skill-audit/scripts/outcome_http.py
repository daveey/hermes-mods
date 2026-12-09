"""Private bounded GET worker for skill_audit; request/credentials arrive on stdin.

The parent enforces a total wall deadline by terminating this process, including
DNS, headers and slow trickle bodies. Socket inactivity timeouts alone cannot.
"""
import json
import sys
from urllib.request import Request, build_opener, HTTPRedirectHandler

MAX_BYTES = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('redirect refused')


def main():
    try:
        data = json.loads(sys.stdin.buffer.read(131073))
        headers = {'Authorization': 'Bearer ' + data['token']} if data['token'] else {}
        request = Request(data['url'], headers=headers, method='GET')
        with build_opener(NoRedirect).open(request, timeout=data['timeout']) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return 2
        sys.stdout.buffer.write(raw)
        return 0
    except Exception:
        # Never leak credentials, URLs or response bodies through tracebacks.
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
