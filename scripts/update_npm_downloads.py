"""Update the Codex Limits lifetime npm download count in README.md."""

import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from stat import S_IMODE
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

PACKAGE = "@simonesiega/codex-limits"
PACKAGE_URL = f"https://www.npmjs.com/package/{PACKAGE}"
API_URL = "https://api.npmjs.org/downloads/point"
PUBLISHED = date(2026, 7, 8)
START_MARKER = "<!-- codex-downloads:start -->"
END_MARKER = "<!-- codex-downloads:end -->"
COUNT_LINK = re.compile(
    r"\[([0-9]+)(?:\.([0-9]))?([KM]\+)? npm downloads\]\("
    + re.escape(PACKAGE_URL)
    + r"\)"
)


def format_downloads(total: int) -> str:
    """Format exact counts without rounding a milestone upward."""
    if type(total) is not int or total < 0:
        raise ValueError("Download count must be a nonnegative integer")
    if total < 1_000:
        return str(total)

    unit, suffix = (1_000_000, "M+") if total >= 1_000_000 else (1_000, "K+")
    whole, tenth = divmod(total // (unit // 10), 10)
    fraction = f".{tenth}" if tenth else ""
    return f"{whole}{fraction}{suffix}"


def parse_downloads(payload: bytes, start: date, end: date) -> int:
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise ValueError("npm returned invalid download JSON") from exc
    if (
        not isinstance(data, dict)
        or "error" in data
        or data.get("package") != PACKAGE
        or data.get("start") != start.isoformat()
        or data.get("end") != end.isoformat()
        or type(data.get("downloads")) is not int
        or data["downloads"] < 0
    ):
        raise ValueError(f"Invalid npm download data for {start} to {end}")
    return data["downloads"]


def fetch_downloads(end: date) -> int:
    """Sum npm's inclusive date ranges from the package's first release."""
    if end < PUBLISHED:
        raise ValueError("Download range ends before publication")
    total = 0
    start = PUBLISHED
    while start <= end:
        # npm can silently clip requests that span more than 18 months.
        last_day = min(start + timedelta(days=364), end)
        url = f"{API_URL}/{start}:{last_day}/{PACKAGE}"
        with urlopen(url, timeout=30) as reply:
            total += parse_downloads(reply.read(), start, last_day)
        start = last_day + timedelta(days=1)
    return total


def download_link(total: int) -> str:
    return f"[{format_downloads(total)} npm downloads]({PACKAGE_URL})"


def replace_count(readme: str, total: int) -> str:
    if readme.count(START_MARKER) != 1 or readme.count(END_MARKER) != 1:
        raise ValueError("README.md needs exactly one of each download marker")
    before, remaining = readme.split(START_MARKER)
    current, closing, after = remaining.partition(END_MARKER)
    if not closing:
        raise ValueError("README.md download markers are out of order")

    match = COUNT_LINK.fullmatch(current)
    if not match:
        raise ValueError("README.md markers must enclose the npm link")
    whole, tenth, suffix = match.groups()
    unit = {None: 1, "K+": 1_000, "M+": 1_000_000}[suffix]
    published_floor = int(whole) * unit + int(tenth or 0) * (unit // 10)
    if current != download_link(published_floor):
        raise ValueError("README.md contains a malformed download count")

    updated_link = download_link(total)
    if total < published_floor:
        raise ValueError(
            f"npm reported {total} downloads, below "
            f"the published {format_downloads(published_floor)}"
        )
    return before + START_MARKER + updated_link + END_MARKER + after


def update_readme(path: Path, total: int) -> bool:
    original = path.read_bytes()
    updated = replace_count(original.decode("utf-8"), total).encode("utf-8")
    if updated == original:
        return False

    mode = S_IMODE(path.stat().st_mode)
    output = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(updated)
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def main(path: Path = Path("README.md")) -> int:
    try:
        yesterday = datetime.now(UTC).date() - timedelta(days=1)
        update_readme(path, fetch_downloads(yesterday))
    except (HTTPException, OSError, ValueError) as exc:
        print(f"Could not update npm downloads: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
