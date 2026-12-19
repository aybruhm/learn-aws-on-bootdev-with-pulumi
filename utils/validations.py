import subprocess
import sys
from datetime import UTC, datetime

from components.cdn import create_signed_url

CACHE_HIT = "Hit from cloudfront"


def get_stack_output(name: str) -> str:
    result = subprocess.run(
        ["pulumi", "stack", "output", name],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def fetch_headers(url: str) -> dict[str, str]:
    result = subprocess.run(
        ["curl", "-sI", url],
        capture_output=True,
        text=True,
        check=True,
    )
    lines = result.stdout.splitlines()
    headers = {"status": lines[0].strip() if lines else ""}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    return headers


def validate_cdn_favicon_cache_hit(key_pair_id: str | None = None) -> bool:
    url = get_stack_output("cdn_favicon_url")
    print(f"[{datetime.now(UTC).isoformat(timespec='seconds')}] {url}")

    # The distribution only serves signed urls; sign once, request twice
    signed_url = create_signed_url(
        url=url,
        key_pair_id=key_pair_id or get_stack_output("cdn_public_key_id"),
        ttl=60,
    )
    responses = [fetch_headers(signed_url) for _ in range(2)]
    for index, headers in enumerate(responses, start=1):
        print(
            f"  request {index}: {headers['status']} | "
            f"x-cache: {headers.get('x-cache', '-')} | "
            f"age: {headers.get('age', '-')} | "
            f"etag: {headers.get('etag', '-')}"
        )

    passed = responses[1].get("x-cache") == CACHE_HIT
    print(f"  second request is a cache hit: {'PASS' if passed else 'FAIL'}")
    return passed


if __name__ == "__main__":
    sys.exit(0 if validate_cdn_favicon_cache_hit() else 1)
