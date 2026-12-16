"""Read-only !mute deployment diagnosis. Does NOT read .env or connect to Discord."""
from __future__ import annotations
from pathlib import Path
import ast
import sys

ROOT = Path(__file__).resolve().parent
EXPECTED_ROUTE = "2026-11-18-10s-command-5.2.1"
EXPECTED_PARSER = "2026-11-18-all-units-s-m-h-d-w-v3"


def main() -> int:
    import parsing
    from parsing import parse_action, parse_duration
    print("GT Bot !mute deployment diagnostic v5.2.1")
    print("Execution folder:", Path.cwd())
    print("Parser imported from:", Path(parsing.__file__).resolve())
    print("Parser build:", getattr(parsing, "DURATION_PARSER_BUILD", "OLD VERSION / MISSING"))
    source = ROOT / "moderation.py"
    try:
        source_text = source.read_text(encoding="utf-8")
        ast.parse(source_text)
        print("Moderation source:", source.resolve())
        if EXPECTED_ROUTE not in source_text:
            raise RuntimeError("moderation.py is outdated; replace it too")
    except (OSError, SyntaxError, RuntimeError) as exc:
        print("FAIL:", exc)
        return 1
    if getattr(parsing, "DURATION_PARSER_BUILD", None) != EXPECTED_PARSER:
        print("FAIL: parsing.py does not match this release")
        return 1
    examples = [
        ("10s", 10), ("1s", 1), ("1000s", 1000), ("100000s", 100000),
        ("10mins", 600), ("10 mins", 600), ("1w", 604800),
        ("1w2d3h4m5s", 788645), ("28d", 2419200),
    ]
    for duration, seconds in examples:
        try:
            actual, _ = parse_duration(duration)
            if actual != seconds:
                raise ValueError(f"Expected {seconds}s but received {actual}s")
            parsed = parse_action("mute", f"<@123456789012345678> {duration} testing")
            if parsed.duration_seconds != seconds:
                raise ValueError(f"Full !mute command received {parsed.duration_seconds}s")
        except Exception as exc:
            print(f"FAIL: {duration}: {exc}")
            return 1
        print(f"PASS: !mute @member {duration} => {seconds}s")
    if "Invalid duration. Use 30m, 2h, or 7d." in Path(parsing.__file__).read_text(encoding="utf-8"):
        print("FAIL: old duration error text found in live parser")
        return 1
    print("PASS: GT Bot !mute parser and registered command are up to date (v5.2.1)")
    print("Note: This checks local code; bot still needs a stop, GitHub pull, and restart.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
