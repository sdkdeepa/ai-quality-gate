"""Measures what the gate adds on top of pytest's own pass/fail result.

Builds a small test suite in a temporary folder, breaks a copy of it in ways
pytest still reports as green, and runs the real `pytest` and `aqg check` on
each copy. It also covers ordinary failures (both should catch them) and clean
changes (neither should complain), then times `aqg check`.

The scenarios are chosen by hand. They show which kinds of problem the gate
detects, not how often those problems happen in real projects.

Usage, from backend/:
    uv run --with pytest-rerunfailures python ../scripts/benchmark_gate.py
    ... benchmark_gate.py --demo    # one scenario, with both tools' output
"""

from __future__ import annotations

import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

CART = "\n".join(f"def test_cart_{i}():\n    assert {i} + 1 == {i + 1}\n" for i in range(10))
CHECKOUT = (
    "def test_checkout_pays():\n    assert 2 + 2 == 4\n\n"
    "def test_checkout_refund():\n    assert 5 - 5 == 0\n"
)
PROFILE = "\n".join(f"def test_profile_{i}():\n    assert {i} >= 0\n" for i in range(8))
SUITE = {"test_cart.py": CART, "test_checkout.py": CHECKOUT, "test_profile.py": PROFILE}

CONFIG = """version: 1
project: benchmark
inputs:
  - {type: junit, path: results.xml, suite: shop}
policy:
  required: ["shop::*checkout*"]
"""
BASELINE = "baseline:\n  path: baseline.json\n"

SKIP = "import pytest\n@pytest.mark.skip(reason='later')\n"
XFAIL = "import pytest\n@pytest.mark.xfail\n"
BROKEN_CART = CART.replace("0 + 1 == 1", "0 + 1 == 2")
FLAKY = (
    "import pathlib\n\ndef test_cart_0():\n    seen = pathlib.Path('seen')\n"
    "    if not seen.exists():\n        seen.touch()\n        assert False\n\n"
    + CART.split("\n", 3)[3]
)
SETUP_ERROR = (
    "import pytest\n\n@pytest.fixture\ndef db():\n    raise RuntimeError('no db')\n\n"
    "def test_needs_db(db):\n    pass\n\n"
)


@dataclass(frozen=True)
class Scenario:
    name: str
    kind: str  # "hidden": pytest is green; "visible": pytest is red; "clean": nothing is wrong
    files: dict[str, str] = field(default_factory=dict)
    args: tuple[str, ...] = ()
    results: str = "ok"  # "ok", "missing" or "truncated"
    exit_code_ignored: bool = False  # CI runs `pytest || true`


SCENARIOS = [
    Scenario("Required test skipped", "hidden", {"test_checkout.py": SKIP + CHECKOUT}),
    Scenario(
        "Required test deleted",
        "hidden",
        {"test_checkout.py": CHECKOUT.split("def test_checkout_refund")[0]},
    ),
    Scenario("Results file missing", "hidden", results="missing"),
    Scenario("Results file cut short", "hidden", results="truncated"),
    Scenario(
        "Failure hidden by `|| true`",
        "hidden",
        {"test_cart.py": BROKEN_CART},
        exit_code_ignored=True,
    ),
    Scenario(
        "Other test deleted",
        "hidden",
        {"test_cart.py": CART.replace("def test_cart_9", "def _cart_9")},
    ),
    Scenario("Other test skipped", "hidden", {"test_cart.py": SKIP + CART}),
    Scenario(
        "Test renamed", "hidden", {"test_cart.py": CART.replace("test_cart_9", "test_basket_9")}
    ),
    Scenario("Failing test marked xfail", "hidden", {"test_cart.py": XFAIL + BROKEN_CART}),
    Scenario("Flaky test passed on retry", "hidden", {"test_cart.py": FLAKY}, ("--reruns=2",)),
    Scenario("Whole test file not run", "hidden", args=("--ignore=test_profile.py",)),
    Scenario(
        "Assertion weakened",
        "hidden",
        {"test_checkout.py": CHECKOUT.replace("assert 2 + 2 == 4", "assert True")},
    ),
    Scenario("Ordinary test failure", "visible", {"test_cart.py": BROKEN_CART}),
    Scenario("Setup error", "visible", {"test_cart.py": SETUP_ERROR + CART}),
    Scenario("Nothing changed", "clean"),
    Scenario(
        "New test added",
        "clean",
        {"test_profile.py": PROFILE + "\ndef test_new():\n    assert 1\n"},
    ),
    Scenario("Comment added", "clean", {"test_cart.py": "# comment\n\n" + CART}),
]


def run(folder: Path, module: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    return subprocess.run(
        [sys.executable, "-m", module, *args], cwd=folder, env=env, capture_output=True, text=True
    )


def run_pytest(folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run(folder, "pytest", "-q", "-p", "no:cacheprovider", *args)


def write_suite(folder: Path, files: dict[str, str], config: str) -> None:
    folder.mkdir()
    for name, text in {**SUITE, **files, "quality-gate.yml": config}.items():
        (folder / name).write_text(text)


def approve_baseline(root: Path) -> Path:
    folder = root / "baseline"
    write_suite(folder, {}, CONFIG)
    run_pytest(folder, "--junitxml=results.xml")
    run(folder, "aqg", "check")
    report, output = "aqg-report/report.json", "baseline.json"
    approved = run(
        folder, "aqg", "baseline", "approve",
        "--report", report, "--approved-by", "benchmark", "--output", output,
    )  # fmt: skip
    if approved.returncode:
        sys.exit(f"could not approve the baseline:\n{approved.stdout}{approved.stderr}")
    return folder / output


def play(root: Path, baseline: Path, index: int, scenario: Scenario) -> tuple[bool, str]:
    """Returns whether pytest was green, and the gate's decision."""
    folder = root / f"scenario-{index}"
    write_suite(folder, scenario.files, CONFIG + BASELINE)
    shutil.copy(baseline, folder)
    args = list(scenario.args)
    if "--reruns=2" in args:
        args += ["-p", "pytest_rerunfailures"]
    if scenario.results != "missing":
        args.append("--junitxml=results.xml")
    code = run_pytest(folder, *args).returncode
    if code not in (0, 1):
        sys.exit(f"{scenario.name}: pytest could not run (exit {code})")
    if scenario.results == "truncated":
        results = folder / "results.xml"
        results.write_text(results.read_text()[:700])
    gate = run(folder, "aqg", "check")
    decision = re.search(r"Quality gate: (\w+)", gate.stdout)
    if decision is None and gate.returncode != 3:  # 3: missing or broken result files
        sys.exit(f"{scenario.name}: aqg could not run\n{gate.stdout}{gate.stderr}")
    green = code == 0 or scenario.exit_code_ignored
    return green, decision.group(1) if decision else "ERROR"


def time_gate(root: Path, checks: int, repeats: int = 5) -> float:
    folder = root / f"timing-{checks}"
    folder.mkdir()
    (folder / "quality-gate.yml").write_text(CONFIG.split("policy:")[0])
    cases = "".join(
        f'<testcase classname="tests.m{i % 100}" name="test_{i}" time="0.01"/>'
        for i in range(checks)
    )
    (folder / "results.xml").write_text(
        f'<testsuites><testsuite name="pytest" tests="{checks}">{cases}</testsuite></testsuites>'
    )
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        if run(folder, "aqg", "check").returncode:
            sys.exit("the timing run did not pass")
        times.append(time.perf_counter() - start)
    return statistics.median(times)


def demo(root: Path, baseline: Path) -> None:
    scenario = SCENARIOS[1]
    folder = root / "demo"
    write_suite(folder, scenario.files, CONFIG + BASELINE)
    shutil.copy(baseline, folder)
    print("# test_checkout_refund, a required test, was deleted\n")
    print("$ pytest -q --junitxml=results.xml")
    tests = run_pytest(folder, "--junitxml=results.xml")
    print(f"{tests.stdout.strip()}\n[exit code {tests.returncode}]\n")
    print("$ aqg check")
    gate = run(folder, "aqg", "check")
    lines = [x for x in gate.stdout.splitlines() if not x.lstrip().startswith("Report:")]
    print("\n".join(lines) + f"\n[exit code {gate.returncode}]")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        baseline = approve_baseline(root)
        if "--demo" in sys.argv[1:]:
            demo(root, baseline)
            return
        with ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
            jobs = [pool.submit(play, root, baseline, i, s) for i, s in enumerate(SCENARIOS)]
            outcomes = [job.result() for job in jobs]

        titles = {
            "hidden": "Hidden problems",
            "visible": "Ordinary failures",
            "clean": "Clean changes",
        }
        for kind, title in titles.items():
            print(f"{title:<30}{'pytest':<10}aqg")
            for scenario, (green, decision) in zip(SCENARIOS, outcomes, strict=True):
                if scenario.kind == kind:
                    print(f"  {scenario.name:<28}{'green' if green else 'RED':<10}{decision}")
            print()

        hidden = [o for s, o in zip(SCENARIOS, outcomes, strict=True) if s.kind == "hidden"]
        clean = [o for s, o in zip(SCENARIOS, outcomes, strict=True) if s.kind == "clean"]
        stopped = sum(d in ("BLOCK", "ERROR") for _, d in hidden)
        warned = sum(d == "WARN" for _, d in hidden)
        print(
            f"Hidden problems flagged by pytest: {sum(not g for g, _ in hidden)} of {len(hidden)}"
        )
        print(
            f"Hidden problems flagged by aqg:    {stopped + warned} of {len(hidden)}"
            f" ({stopped} stopped, {warned} warned)"
        )
        alarms = sum(d != "PASS" for _, d in clean)
        print(f"False alarms on clean changes:     {alarms} of {len(clean)}")
        for checks in (1_000, 10_000):
            print(f"Time to check {checks:>6,} results:      {time_gate(root, checks):.2f} s")


if __name__ == "__main__":
    main()
