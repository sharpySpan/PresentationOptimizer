"""Turn pytest's JUnit XML into GitHub annotations, so failing tests are readable without a login."""
import sys
from xml.etree import ElementTree


def clean(text: str) -> str:
    # Annotation messages: newlines as %0A, and keep them short enough to show in full.
    return text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")[:3500]


def prop(text: str) -> str:
    # Annotation properties (the title) also end at ':' and ','.
    return clean(text).replace(":", "%3A").replace(",", "%2C")[:200]


def hang_trace(path: str = "") -> None:
    """Written by tests/conftest.py when a test hung or crashed: every thread's stack."""
    import os

    path = path or os.environ.get("SHOWRUNNER_HANG_TRACE", "hang-trace.txt")
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return
    if text.strip():
        first, _, rest = text.partition("\n")
        stacks = rest[:3000] if "Current thread" not in rest else rest[rest.index("Current thread"):][:3000]
        sys.stdout.buffer.write(f"::error title={prop(first.strip())}::{clean(stacks or rest)}\n".encode("utf-8"))
        # The other threads, in case the main thread's stack alone does not explain it.
        if len(rest) > 3000:
            sys.stdout.buffer.write(f"::error title=All threads::{clean(rest[:3500])}\n".encode("utf-8"))


def main(path: str) -> None:
    hang_trace()
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        print(f"::warning title=No test report::{exc}")
        return
    for case in root.iter("testcase"):
        for problem in list(case.findall("failure")) + list(case.findall("error")):
            name = f"{case.get('classname', '')}.{case.get('name', '')}"
            body = (problem.get("message") or "") + "\n" + (problem.text or "")[-2500:]
            sys.stdout.buffer.write(f"::error title={prop(name)}::{clean(body)}\n".encode("utf-8"))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "test-results.xml")
