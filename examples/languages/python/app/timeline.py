"""Merge overlapping or touching half-open intervals, preserving uncovered gaps."""

import json
import sys


def merge(intervals):
    result = []
    for left, right in sorted(intervals):
        if left >= right:
            continue
        if result and left <= result[-1][1]:
            result[-1][1] = max(result[-1][1], right)
        else:
            result.append([left, right])
    return result


if __name__ == "__main__":
    print(json.dumps(merge(json.load(sys.stdin)), separators=(",", ":")))
