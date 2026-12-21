import json
import sys
from pathlib import Path

totals = json.loads(Path(sys.argv[1]).read_text())["totals"]
metrics = {
    "Line": 100 * totals["covered_lines"] / max(1, totals["num_statements"]),
    "Branch": 100 * totals["covered_branches"] / max(1, totals["num_branches"]),
}
for name, coverage in metrics.items():
    print(f"{name} coverage: {coverage:.2f}%")
raise SystemExit(int(min(metrics.values()) < 80))
