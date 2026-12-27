"""Ad performance analysis."""
from __future__ import annotations

def analyze_performance(rows):
    if not rows:
        return "Nu exista date de analytics."

    def num(row, key):
        try:
            return float(row.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    best = max(rows, key=lambda x: num(x, "roas"))
    return (f"Best-performing ad by ROAS: {best.get('campaign', '-')} ({num(best, 'roas'):.2f}). "
            "Keep its creative direction and test new hooks.")
