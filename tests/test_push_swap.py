#!/usr/bin/env python3
"""Self-contained functional tester for the push_swap subject.

The tester does not need checker_linux. It validates the operation stream with an
independent implementation of both stacks and checks parsing, strategy selectors,
benchmark output, small-input optimality, exhaustive permutations, and performance.
"""

from __future__ import annotations

import argparse
import itertools
import random
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Callable, Iterable, Sequence


OPERATIONS = (
    "sa",
    "sb",
    "ss",
    "pa",
    "pb",
    "ra",
    "rb",
    "rr",
    "rra",
    "rrb",
    "rrr",
)
OPERATION_SET = set(OPERATIONS)
STRATEGIES = (None, "--simple", "--medium", "--complex", "--adaptive")


class TestFailure(Exception):
    """Raised when a subject requirement is not met."""


class TestSkipped(Exception):
    """Raised when an optional external tool is unavailable."""


@dataclass(frozen=True)
class Execution:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


@dataclass
class Context:
    root: Path
    binary: Path
    timeout: float
    rng: random.Random

    def execute(self, arguments: Sequence[str]) -> Execution:
        command = [str(self.binary), *arguments]
        try:
            result = subprocess.run(
                command,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            rendered = " ".join(command[:8])
            raise TestFailure(
                f"timeout after {self.timeout:.1f}s: {rendered}"
            ) from error
        return Execution(
            tuple(arguments), result.returncode, result.stdout, result.stderr
        )


def short_text(text: str, limit: int = 240) -> str:
    escaped = text.replace("\n", "\\n")
    if len(escaped) <= limit:
        return escaped
    return escaped[:limit] + "..."


def label_for(arguments: Sequence[str]) -> str:
    rendered = " ".join(shlex.quote(argument) for argument in arguments)
    if len(rendered) > 100:
        rendered = rendered[:97] + "..."
    return f"./push_swap {rendered}".rstrip()


def parse_operations(stdout: str) -> list[str]:
    if stdout and not stdout.endswith("\n"):
        raise TestFailure("the final operation is not terminated by a newline")
    operations = stdout.splitlines()
    for operation in operations:
        if operation not in OPERATION_SET:
            raise TestFailure(f"illegal stdout line: {operation!r}")
    return operations


def apply_operation(
    state: tuple[tuple[int, ...], tuple[int, ...]], operation: str
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    a = list(state[0])
    b = list(state[1])

    if operation in ("sa", "ss") and len(a) >= 2:
        a[0], a[1] = a[1], a[0]
    if operation in ("sb", "ss") and len(b) >= 2:
        b[0], b[1] = b[1], b[0]
    if operation == "pa" and b:
        a.insert(0, b.pop(0))
    if operation == "pb" and a:
        b.insert(0, a.pop(0))
    if operation in ("ra", "rr") and len(a) >= 2:
        a.append(a.pop(0))
    if operation in ("rb", "rr") and len(b) >= 2:
        b.append(b.pop(0))
    if operation in ("rra", "rrr") and len(a) >= 2:
        a.insert(0, a.pop())
    if operation in ("rrb", "rrr") and len(b) >= 2:
        b.insert(0, b.pop())

    return tuple(a), tuple(b)


def simulate(numbers: Sequence[int], operations: Iterable[str]) -> None:
    state = (tuple(numbers), tuple())
    for operation in operations:
        state = apply_operation(state, operation)
    expected = (tuple(sorted(numbers)), tuple())
    if state != expected:
        raise TestFailure(f"final stacks are A={list(state[0])}, B={list(state[1])}")


def validate_sort(
    execution: Execution,
    numbers: Sequence[int],
    *,
    allow_stderr: bool = False,
) -> list[str]:
    command = label_for(execution.args)
    if execution.returncode != 0:
        raise TestFailure(
            f"{command}: exit={execution.returncode}, stderr="
            f"{short_text(execution.stderr)!r}"
        )
    if execution.stderr and not allow_stderr:
        raise TestFailure(f"{command}: unexpected stderr={short_text(execution.stderr)!r}")
    operations = parse_operations(execution.stdout)
    try:
        simulate(numbers, operations)
    except TestFailure as error:
        raise TestFailure(f"{command}: {error}") from error
    return operations


def strategy_arguments(strategy: str | None, numbers: Sequence[int]) -> list[str]:
    arguments: list[str] = []
    if strategy is not None:
        arguments.append(strategy)
    arguments.extend(str(number) for number in numbers)
    return arguments


def assert_error(ctx: Context, arguments: Sequence[str]) -> None:
    execution = ctx.execute(arguments)
    command = label_for(arguments)
    if execution.stdout != "":
        raise TestFailure(f"{command}: error text leaked to stdout")
    if execution.stderr != "Error\n":
        raise TestFailure(
            f"{command}: expected stderr='Error\\n', got "
            f"{short_text(execution.stderr)!r}"
        )
    if execution.returncode == 0:
        raise TestFailure(f"{command}: invalid input returned exit code 0")


def build_project(ctx: Context) -> str:
    result = subprocess.run(
        ["make"], cwd=ctx.root, capture_output=True, text=True, timeout=120
    )
    if result.returncode != 0:
        raise TestFailure(
            f"make failed:\n{short_text(result.stdout + result.stderr, 1200)}"
        )
    if not ctx.binary.is_file():
        raise TestFailure(f"binary was not created: {ctx.binary}")

    generated = [ctx.binary]
    generated.extend(ctx.root.rglob("*.o"))
    generated.extend(ctx.root.rglob("*.a"))
    before = {path: path.stat().st_mtime_ns for path in generated if path.exists()}
    second = subprocess.run(
        ["make"], cwd=ctx.root, capture_output=True, text=True, timeout=120
    )
    if second.returncode != 0:
        raise TestFailure("the second make invocation failed")
    after = {path: path.stat().st_mtime_ns for path in before}
    changed = [str(path.relative_to(ctx.root)) for path in before if before[path] != after[path]]
    if changed:
        raise TestFailure("unnecessary relinking/rebuild: " + ", ".join(changed[:8]))
    return f"compiled {ctx.binary.name}; second make did not rebuild files"


def basic_cli(ctx: Context) -> str:
    for arguments in ((), ("42",), ("1", "2", "3")):
        execution = ctx.execute(arguments)
        if execution.returncode != 0 or execution.stdout or execution.stderr:
            raise TestFailure(
                f"{label_for(arguments)}: expected silent success, got "
                f"exit={execution.returncode}, stdout={short_text(execution.stdout)!r}, "
                f"stderr={short_text(execution.stderr)!r}"
            )

    numbers = [3, -5, 9, 0]
    execution = ctx.execute(["3 -5 9 0"])
    validate_sort(execution, numbers)
    return "no arguments, sorted input, one value, and quoted list"


def invalid_inputs(ctx: Context) -> str:
    cases = (
        ("0", "one", "2"),
        ("3", "2", "3"),
        ("2147483648",),
        ("-2147483649",),
        ("+",),
        ("-",),
        ("--unknown", "1"),
        ("--simple", "--medium", "3", "2", "1"),
        ("--bench",),
    )
    for arguments in cases:
        assert_error(ctx, arguments)
    return f"{len(cases)} malformed, duplicate, overflow, and flag cases"


def empty_inputs(ctx: Context) -> str:
    for arguments in (("",), ("   ",), ("1", "", "2")):
        assert_error(ctx, arguments)
    return "empty and whitespace-only numeric arguments"


def integer_boundaries(ctx: Context) -> str:
    numbers = [2_147_483_647, -2_147_483_648, 0, -1, 1]
    for strategy in STRATEGIES:
        execution = ctx.execute(strategy_arguments(strategy, numbers))
        validate_sort(execution, numbers)
    return "INT_MIN and INT_MAX with every strategy"


def disorder_percent(numbers: Sequence[int]) -> float:
    pairs = len(numbers) * (len(numbers) - 1) // 2
    if pairs == 0:
        return 0.0
    inversions = sum(
        numbers[left] > numbers[right]
        for left in range(len(numbers))
        for right in range(left + 1, len(numbers))
    )
    return inversions * 100.0 / pairs


def extract_bench_integer(stderr: str, label: str) -> int:
    match = re.search(rf"\b{re.escape(label)}:\s*(\d+)\b", stderr)
    if not match:
        raise TestFailure(f"benchmark is missing {label!r}")
    return int(match.group(1))


def validate_benchmark(
    execution: Execution,
    numbers: Sequence[int],
    expected_strategy: str,
) -> int:
    operations = validate_sort(execution, numbers, allow_stderr=True)
    stderr = execution.stderr
    if not stderr:
        raise TestFailure(f"{label_for(execution.args)}: benchmark stderr is empty")
    if any(not line.startswith("[bench]") for line in stderr.splitlines()):
        raise TestFailure("benchmark contains an unprefixed stderr line")

    disorder_match = re.search(r"disorder:\s*(\d+\.\d{2})%", stderr)
    if not disorder_match:
        raise TestFailure("benchmark disorder is missing or does not have two decimals")
    actual_disorder = float(disorder_match.group(1))
    expected_disorder = disorder_percent(numbers)
    if abs(actual_disorder - expected_disorder) > 0.011:
        raise TestFailure(
            f"disorder is {actual_disorder:.2f}%, expected {expected_disorder:.2f}%"
        )

    strategy_match = re.search(r"strategy:\s*([^\n]+)", stderr)
    if not strategy_match or expected_strategy not in strategy_match.group(1):
        got = strategy_match.group(1) if strategy_match else "missing"
        raise TestFailure(f"strategy is {got!r}, expected {expected_strategy!r}")

    total = extract_bench_integer(stderr, "total ops")
    reported = Counter()
    for operation in OPERATIONS:
        reported[operation] = extract_bench_integer(stderr, operation)
    actual = Counter(operations)
    if total != len(operations):
        raise TestFailure(
            f"reported total={total}, stdout contains {len(operations)} operations"
        )
    if sum(reported.values()) != total:
        raise TestFailure("sum of per-operation benchmark counters differs from total")
    if reported != actual:
        raise TestFailure(f"operation counters differ: reported={reported}, actual={actual}")
    return total


def benchmark_unsorted(ctx: Context) -> str:
    numbers = [5, 1, 4, 2, 3]
    expected = {
        None: "Adaptive",
        "--simple": "Simple",
        "--medium": "Medium",
        "--complex": "Complex",
        "--adaptive": "Adaptive",
    }
    totals = []
    for strategy in STRATEGIES:
        arguments = ["--bench"]
        if strategy is not None:
            arguments.append(strategy)
        arguments.extend(str(number) for number in numbers)
        totals.append(
            validate_benchmark(ctx.execute(arguments), numbers, expected[strategy])
        )
    return f"all strategies; operation totals={totals}"


def benchmark_sorted(ctx: Context) -> str:
    numbers = [1, 2, 3]
    execution = ctx.execute(["--bench", *map(str, numbers)])
    total = validate_benchmark(execution, numbers, "Adaptive")
    if total != 0:
        raise TestFailure(f"sorted input generated {total} operations")
    return "sorted input reports disorder and zero operation counters"


def optimal_distances(size: int) -> dict[tuple[tuple[int, ...], tuple[int, ...]], int]:
    goal = (tuple(range(size)), tuple())
    distances = {goal: 0}
    queue = deque([goal])
    while queue:
        state = queue.popleft()
        distance = distances[state]
        for operation in OPERATIONS:
            neighbour = apply_operation(state, operation)
            if neighbour not in distances:
                distances[neighbour] = distance + 1
                queue.append(neighbour)
    return distances


def small_input_minimality(ctx: Context, maximum: int) -> str:
    checked = 0
    for size in range(2, maximum + 1):
        distances = optimal_distances(size)
        for numbers in itertools.permutations(range(size)):
            execution = ctx.execute([*map(str, numbers)])
            operations = validate_sort(execution, numbers)
            optimum = distances[(tuple(numbers), tuple())]
            if len(operations) != optimum:
                raise TestFailure(
                    f"input={numbers}: generated {len(operations)} operations, "
                    f"optimum={optimum}; output={operations}"
                )
            checked += 1
    return f"{checked} permutations up to {maximum} elements"


def exhaustive_correctness(ctx: Context, maximum: int) -> str:
    checked = 0
    for size in range(1, maximum + 1):
        for numbers in itertools.permutations(range(size)):
            for strategy in STRATEGIES:
                execution = ctx.execute(strategy_arguments(strategy, numbers))
                validate_sort(execution, numbers)
                checked += 1
    return f"{checked} strategy/permutation combinations up to n={maximum}"


def random_correctness(ctx: Context, trials_per_size: int) -> str:
    sizes = (8, 20, 100)
    checked = 0
    for size in sizes:
        for _ in range(trials_per_size):
            numbers = ctx.rng.sample(range(-2_000_000_000, 2_000_000_001), size)
            for strategy in STRATEGIES:
                execution = ctx.execute(strategy_arguments(strategy, numbers))
                validate_sort(execution, numbers)
                checked += 1
    return f"{checked} runs across n={sizes} and every strategy"


def performance(
    ctx: Context,
    size: int,
    trials: int,
    pass_limit: int,
    good_limit: int,
    excellent_limit: int,
) -> str:
    counts: list[int] = []
    for _ in range(trials):
        numbers = ctx.rng.sample(range(-2_000_000_000, 2_000_000_001), size)
        execution = ctx.execute([*map(str, numbers)])
        counts.append(len(validate_sort(execution, numbers)))
    maximum = max(counts)
    if maximum >= pass_limit:
        raise TestFailure(
            f"n={size}: maximum={maximum}, required < {pass_limit}; "
            f"mean={mean(counts):.1f}"
        )
    if maximum < excellent_limit:
        rating = "excellent"
    elif maximum < good_limit:
        rating = "good"
    else:
        rating = "pass"
    return (
        f"n={size}, trials={trials}, min={min(counts)}, "
        f"mean={mean(counts):.1f}, max={maximum}, rating={rating}"
    )


def norminette(ctx: Context) -> str:
    executable = shutil.which("norminette")
    if executable is None:
        raise TestSkipped("norminette is not installed")
    source_files = sorted(ctx.root.glob("*.c"))
    source_files += sorted(ctx.root.glob("*.h"))
    source_files += sorted((ctx.root / "libft").glob("*.c"))
    source_files += sorted((ctx.root / "libft").glob("*.h"))
    result = subprocess.run(
        [executable, *map(str, source_files)],
        cwd=ctx.root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode != 0 or "Error!" in result.stdout:
        raise TestFailure(short_text(result.stdout + result.stderr, 1400))
    return f"{len(source_files)} source and header files"


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test push_swap without relying on checker_linux."
    )
    parser.add_argument("--binary", default="push_swap", help="binary path")
    parser.add_argument("--seed", type=int, default=20260728)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--no-build", action="store_true", help="skip make checks")
    parser.add_argument("--full", action="store_true", help="run the slower suite")
    parser.add_argument("--exhaustive-max", type=int)
    parser.add_argument("--random-per-size", type=int)
    parser.add_argument("--perf-100", type=int)
    parser.add_argument("--perf-500", type=int)
    parser.add_argument(
        "--strict-minimal",
        action="store_true",
        help="require globally minimal output for every permutation up to n=5",
    )
    parser.add_argument(
        "--skip-minimal", action="store_true", help="skip small-input minimality"
    )
    return parser.parse_args()


def positive(name: str, value: int) -> int:
    if value <= 0:
        raise SystemExit(f"{name} must be greater than zero")
    return value


def main() -> int:
    options = parse_arguments()
    root = Path(__file__).resolve().parent.parent
    binary = Path(options.binary)
    if not binary.is_absolute():
        binary = root / binary
    ctx = Context(root, binary.resolve(), options.timeout, random.Random(options.seed))

    exhaustive_max = options.exhaustive_max
    if exhaustive_max is None:
        exhaustive_max = 7 if options.full else 6
    random_per_size = options.random_per_size
    if random_per_size is None:
        random_per_size = 50 if options.full else 10
    perf_100 = options.perf_100
    if perf_100 is None:
        perf_100 = 200 if options.full else 50
    perf_500 = options.perf_500
    if perf_500 is None:
        perf_500 = 100 if options.full else 20

    positive("--exhaustive-max", exhaustive_max)
    positive("--random-per-size", random_per_size)
    positive("--perf-100", perf_100)
    positive("--perf-500", perf_500)
    if exhaustive_max > 8:
        raise SystemExit("--exhaustive-max above 8 would launch too many processes")

    tests: list[tuple[str, Callable[[], str]]] = []
    if not options.no_build:
        tests.append(("build and no relink", lambda: build_project(ctx)))
    elif not ctx.binary.is_file():
        raise SystemExit(f"binary does not exist: {ctx.binary}")

    tests.extend(
        (
            ("basic CLI", lambda: basic_cli(ctx)),
            ("invalid input handling", lambda: invalid_inputs(ctx)),
            ("empty input handling", lambda: empty_inputs(ctx)),
            ("integer boundaries", lambda: integer_boundaries(ctx)),
            ("benchmark on unsorted input", lambda: benchmark_unsorted(ctx)),
            ("benchmark on sorted input", lambda: benchmark_sorted(ctx)),
        )
    )
    if not options.skip_minimal:
        minimal_max = 5 if options.strict_minimal else 3
        tests.append(
            (
                "small-input minimality",
                lambda: small_input_minimality(ctx, minimal_max),
            )
        )
    tests.extend(
        (
            (
                "exhaustive correctness",
                lambda: exhaustive_correctness(ctx, exhaustive_max),
            ),
            (
                "random correctness",
                lambda: random_correctness(ctx, random_per_size),
            ),
            (
                "100-number performance",
                lambda: performance(ctx, 100, perf_100, 2000, 1500, 700),
            ),
            (
                "500-number performance",
                lambda: performance(ctx, 500, perf_500, 12000, 8000, 5500),
            ),
            ("Norminette", lambda: norminette(ctx)),
        )
    )

    passed = 0
    failed = 0
    skipped = 0
    started = time.monotonic()
    print(f"push_swap tester | seed={options.seed} | binary={ctx.binary}")
    print()
    for name, test in tests:
        test_started = time.monotonic()
        try:
            detail = test()
        except TestSkipped as error:
            skipped += 1
            print(f"[SKIP] {name}: {error}")
        except (TestFailure, subprocess.SubprocessError, OSError) as error:
            failed += 1
            print(f"[FAIL] {name}: {error}")
        else:
            passed += 1
            elapsed = time.monotonic() - test_started
            print(f"[PASS] {name}: {detail} ({elapsed:.2f}s)")

    elapsed = time.monotonic() - started
    print()
    print(
        f"Summary: {passed} passed, {failed} failed, {skipped} skipped "
        f"in {elapsed:.2f}s"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
