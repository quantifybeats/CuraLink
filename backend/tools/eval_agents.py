"""Score the agents' judgement on a fixed set of patient messages.

    python -m backend.tools.eval_agents          # built-in rules, free
    python -m backend.tools.eval_agents --live   # clinic routing through the AI provider
"""
import sys


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from backend.app.swarm import evaluation

    report = evaluation.run(use_llm="--live" in argv)
    print(f"Mode: {report['mode']}   Score: {report['passed']}/{report['total']}")
    for group in report["groups"]:
        print(f"  {group['name']}: {group['passed']}/{group['total']}")
        for failure in group["failures"]:
            print(f"    missed: {failure['message']!r}: expected {failure['expected']}, got {failure['got']}")
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
