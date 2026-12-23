"""Run every check once: `python -m clanker_on_call.monitoring.checks`.

Exit codes: 0 = all ok, 1 = something is failing or could not be checked.
"""

import sys

from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.config import load_checks

def main() -> None:
    results = [run_check(check) for check in load_checks()]
    for result in results:
        print(f"{result.status.value:<8} {result.check:<15} {result.summary}")
    sys.exit(0 if all(result.status is Status.OK for result in results) else 1)


if __name__ == "__main__":
    main()
