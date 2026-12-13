"""Turn pytest's JUnit XML into GitHub annotations, so failing tests are readable without a login."""
import sys
from xml.etree import ElementTree


def clean(text: str) -> str:
    # Annotation messages: newlines as %0A, and keep them short enough to show in full.
    return text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")[:3500]


def main(path: str) -> None:
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        print(f"::warning title=No test report::{exc}")
        return
    for case in root.iter("testcase"):
        for problem in list(case.findall("failure")) + list(case.findall("error")):
            name = f"{case.get('classname', '')}.{case.get('name', '')}"
            body = (problem.get("message") or "") + "\n" + (problem.text or "")[-2500:]
            sys.stdout.buffer.write(f"::error title={name}::{clean(body)}\n".encode("utf-8"))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "test-results.xml")
