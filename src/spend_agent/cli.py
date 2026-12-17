import logging
import sys

COMMANDS = {
    "synth": "Generate synthetic bank transactions with labels",
    "serve": "Run the MCP server over stdio (SPEND_DB, SPEND_IMPORT_DIR)",
    "categorize": "Run the agent: rules, then LLM, with approval before writes",
    "report": "Write a monthly spend report (Markdown)",
    "eval": "Measure categorization accuracy on eval/labeled.csv",
}


def _usage() -> str:
    lines = ["usage: spend-agent <command> [options]", "", "commands:"]
    lines += [f"  {name:<10} {desc}" for name, desc in COMMANDS.items()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # httpx logs every request at INFO; the trace already records each call.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not argv or argv[0] in ("-h", "--help"):
        print(_usage())
        return 0
    command, rest = argv[0], argv[1:]
    if command == "synth":
        from spend_agent.synth import main as synth_main

        return synth_main(rest)
    if command == "serve":
        from spend_agent.server import main as serve_main

        return serve_main()
    if command == "categorize":
        from spend_agent.runner import categorize_main

        return categorize_main(rest)
    if command == "report":
        from spend_agent.runner import report_main

        return report_main(rest)
    if command == "eval":
        from spend_agent.evaluate import main as eval_main

        return eval_main(rest)
    print(f"unknown command: {command}\n\n{_usage()}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
