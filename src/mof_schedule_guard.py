"""Guard for fallback watch-jp triggers so MOF polling stays fresh without spam.

GitHub Actions scheduled cron runs can be delayed or dropped for many hours.
When watch-jp is triggered via workflow_run after watch-ofac completes, this
module checks the latest persisted MOF check timestamp (heartbeat or explicit
failure evidence) and decides whether a fresh MOF poll is due.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEARTBEAT_DIR = Path("data/heartbeat")
FAILURE_PATH = Path("data/monitoring/mof_failure.json")
# MOF dashboard warns at 420 min (7h) and goes critical at 600 min (10h).
# With watch-ofac running every ~75-90 min, a 270 min (4.5h) threshold keeps
# MOF cadence around 4.5-6h even when GitHub drops all scheduled cron runs.
DEFAULT_MAX_AGE_MINUTES = 270
MAX_FUTURE_SKEW = timedelta(minutes=5)


def _parse_utc(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _latest_mof_heartbeat(root: Path, now: datetime) -> datetime | None:
    directory = root / HEARTBEAT_DIR
    if not directory.is_dir():
        return None
    cutoff = now + MAX_FUTURE_SKEW
    latest: datetime | None = None
    for path in sorted(directory.glob("*.csv"), reverse=True):
        try:
            with path.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames or "source" not in reader.fieldnames or "checked_at" not in reader.fieldnames:
                    continue
                for row in reader:
                    if str(row.get("source") or "").strip() != "mof":
                        continue
                    ts = _parse_utc(str(row.get("checked_at") or ""))
                    if ts is None or ts > cutoff:
                        continue
                    if latest is None or ts > latest:
                        latest = ts
        except (OSError, csv.Error):
            continue
        if latest is not None:
            break
    return latest


def _latest_mof_failure(root: Path, now: datetime) -> datetime | None:
    path = root / FAILURE_PATH
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if str(payload.get("source") or "").strip() not in {"", "mof"}:
        return None
    ts = _parse_utc(str(payload.get("finished_at") or ""))
    if ts is None or ts > now + MAX_FUTURE_SKEW:
        return None
    return ts


def evaluate(
    root: Path = ROOT,
    *,
    max_age_minutes: int = DEFAULT_MAX_AGE_MINUTES,
    now: datetime | None = None,
) -> dict:
    """Return whether a fallback MOF check is due based on repository evidence."""
    if max_age_minutes <= 0:
        raise ValueError("max_age_minutes must be positive")
    if now is not None and (now.tzinfo is None or now.utcoffset() is None):
        raise ValueError("now must include a timezone")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hb_ts = _latest_mof_heartbeat(root, current)
    fail_ts = _latest_mof_failure(root, current)
    candidates = [ts for ts in (hb_ts, fail_ts) if ts is not None]
    if not candidates:
        return {
            "due": True,
            "reason": "no_valid_mof_check_recorded",
            "last_checked_at": "",
            "age_minutes": None,
            "max_age_minutes": max_age_minutes,
        }

    latest = max(candidates)
    age_minutes = max(0.0, (current - latest).total_seconds() / 60.0)
    due = age_minutes >= max_age_minutes
    source_kind = "failure" if (fail_ts is not None and (hb_ts is None or fail_ts > hb_ts)) else "heartbeat"
    return {
        "due": due,
        "reason": f"stale_{source_kind}" if due else f"fresh_{source_kind}",
        "last_checked_at": latest.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "age_minutes": round(age_minutes, 1),
        "max_age_minutes": max_age_minutes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--max-age-minutes",
        type=int,
        default=DEFAULT_MAX_AGE_MINUTES,
    )
    parser.add_argument(
        "--write-github-output",
        action="store_true",
        help="Write due/last_checked_at/age_minutes to $GITHUB_OUTPUT if set.",
    )
    args = parser.parse_args(argv)

    decision = evaluate(args.root, max_age_minutes=args.max_age_minutes)
    print(json.dumps(decision, ensure_ascii=False))

    if args.write_github_output:
        gh_output = os.environ.get("GITHUB_OUTPUT")
        if gh_output:
            with open(gh_output, "a", encoding="utf-8") as handle:
                handle.write(f"due={'true' if decision['due'] else 'false'}\n")
                handle.write(f"last_checked_at={decision['last_checked_at']}\n")
                age = "" if decision["age_minutes"] is None else str(decision["age_minutes"])
                handle.write(f"age_minutes={age}\n")
                handle.write(f"reason={decision['reason']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
