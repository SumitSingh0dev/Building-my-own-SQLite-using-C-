#!/usr/bin/env python3
"""Local test runner adapter for CodeCrafters 'Build your own SQLite' challenge.

Reproduces the publicly accessible test cases from:
- https://github.com/codecrafters-io/build-your-own-sqlite (course-definition.yml)
- https://github.com/codecrafters-io/sqlite-tester (internal/stage_*.go)

Runs compilation and every test case inside isolated temporary directories so
the local repository and .git directory remain completely unmodified.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable


CHALLENGE_NAME = "Build your own SQLite"

SAFE_WORDS = [
    "apples", "apricots", "avocados", "bananas", "berries", "cherries",
    "coconuts", "dates", "durians", "elderberries", "figs", "grapes",
    "grapefruits", "guavas", "kiwis", "lemons", "limes", "lychees",
    "mangoes", "melons", "nectarines", "olives", "oranges", "papayas",
    "peaches", "pears", "persimmons", "pineapples", "plums", "pomegranates",
    "quinces", "raisins", "raspberries", "strawberries", "tangerines",
]

SAFE_FIRST_NAMES = [
    "Alice", "Betty", "Clara", "Diana", "Elena", "Fiona", "Grace", "Hannah",
    "Irene", "Julia", "Katie", "Laura", "Maria", "Nora", "Olive", "Paula",
    "Quinn", "Rachel", "Sarah", "Tessa", "Ursula", "Vera", "Wendy", "Zoe",
]

SUPERHEROES_QUERIES = [
    "SELECT id, name FROM superheroes WHERE eye_color = 'Pink Eyes'",
    "SELECT id, name FROM superheroes WHERE eye_color = 'Amber Eyes'",
    "SELECT id, name FROM superheroes WHERE eye_color = 'Gold Eyes'",
    "SELECT id, name FROM superheroes WHERE hair_color = 'Reddish Brown Hair'",
    "SELECT id, name FROM superheroes WHERE hair_color = 'Silver Hair'",
    "SELECT id, name FROM superheroes WHERE hair_color = 'Violet Hair'",
    "SELECT id, name FROM superheroes WHERE hair_color = 'Gold Hair'",
]

COMPANIES_QUERIES = [
    "SELECT id, name FROM companies WHERE country = 'micronesia'",
    "SELECT id, name FROM companies WHERE country = 'north korea'",
    "SELECT id, name FROM companies WHERE country = 'tonga'",
    "SELECT id, name FROM companies WHERE country = 'eritrea'",
    "SELECT id, name FROM companies WHERE country = 'republic of the congo'",
    "SELECT id, name FROM companies WHERE country = 'montserrat'",
    "SELECT id, name FROM companies WHERE country = 'chad'",
]


@dataclasses.dataclass
class StepOutcome:
    """Result of executing or skipping a single challenge step."""

    step_id: str
    step_name: str
    command: str
    expected_result: str
    actual_result: str
    expected_exit_code: str
    actual_exit_code: str
    status: str  # PASS | FAIL | SKIPPED
    failure_reason: str = ""
    executed: bool = True


@dataclasses.dataclass(frozen=True)
class ChallengeStep:
    """Definition of an original CodeCrafters challenge step."""

    step_id: str
    step_name: str
    runner: Callable[[Path, Path, random.Random, Path | None], StepOutcome]
    fixture_name: str | None = None


def split_lines(text: str) -> list[str]:
    """Mirror sqlite-tester's splitBytesToLines helper."""
    trimmed = text.strip()
    if not trimmed:
        return []
    return [line.rstrip("\r") for line in trimmed.split("\n")]


def find_source_files(project_root: Path) -> tuple[list[Path], str]:
    """Locate C++ or C source files in the project directory."""
    search_dirs = [project_root / "src", project_root / "scr", project_root]
    cpp_exts = {".cpp", ".cc", ".cxx"}
    c_exts = {".c"}

    for directory in search_dirs:
        if not directory.is_dir():
            continue
        files = sorted(
            p for p in directory.rglob("*")
            if p.is_file()
            and ".git" not in p.parts
            and "build" not in p.parts
            and (p.suffix.lower() in cpp_exts or p.suffix.lower() in c_exts)
        )
        if files:
            has_cpp = any(f.suffix.lower() in cpp_exts for f in files)
            return files, ("cpp" if has_cpp else "c")

    return [], "unknown"


def compile_implementation(project_root: Path, build_dir: Path) -> tuple[Path | None, str, str]:
    """Compile the user's C/C++ implementation into an isolated temp directory.

    Returns (executable_path, compile_command_str, error_message).
    """
    sources, lang = find_source_files(project_root)
    if not sources:
        return None, "N/A", "No C/C++ source files found in src/, scr/, or project root."

    empty_sources = [str(s.relative_to(project_root)) for s in sources if s.stat().st_size == 0]
    if len(empty_sources) == len(sources):
        return (
            None,
            "N/A",
            f"Source file(s) exist but are empty (0 bytes): {', '.join(empty_sources)}",
        )

    exe_name = "sqlite.exe" if os.name == "nt" else "sqlite"
    exe_path = build_dir / exe_name

    compiler = "g++" if lang == "cpp" else "gcc"
    if shutil.which(compiler) is None:
        return None, compiler, f"Compiler '{compiler}' not found on PATH."

    std_flag = ["-std=c++23"] if lang == "cpp" else ["-std=c11"]
    cmd = [compiler, *std_flag, "-O2", *(str(s) for s in sources), "-o", str(exe_path)]
    cmd_str = " ".join(cmd)

    proc = subprocess.run(cmd, cwd=str(project_root), capture_output=True, text=True)
    if proc.returncode != 0:
        details = (proc.stderr or proc.stdout).strip()
        return None, cmd_str, f"Compilation failed (exit code {proc.returncode}): {details}"

    return exe_path, cmd_str, ""


def run_binary(
    exe_path: Path, args: list[str], cwd: Path, timeout_sec: float
) -> tuple[int | None, str, str, str]:
    """Execute the compiled binary in an isolated working directory."""
    try:
        proc = subprocess.run(
            [str(exe_path), *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        return proc.returncode, proc.stdout, proc.stderr, ""
    except subprocess.TimeoutExpired:
        return None, "", "", f"Timed out after {timeout_sec}s"
    except OSError as exc:
        return None, "", "", f"Failed to execute binary: {exc}"


def verify_db_intact(db_path: Path) -> str | None:
    """Verify the test database file was not deleted or emptied."""
    if not db_path.exists():
        return "Test database 'test.db' was deleted during execution."
    if db_path.stat().st_size == 0:
        return "Test database 'test.db' was truncated to 0 bytes."
    return None


def make_command_display(args: list[str]) -> str:
    """Format the executed command concisely as shown in CodeCrafters logs."""
    formatted = []
    for arg in args:
        if " " in arg or "'" in arg:
            formatted.append(f'"{arg}"')
        else:
            formatted.append(arg)
    return f"./sqlite {' '.join(formatted)}"


def format_actual_output(stdout: str, stderr: str) -> str:
    """Format captured stdout/stderr for readable reporting."""
    out = stdout.rstrip("\n")
    err = stderr.strip()
    if out and err:
        return f"{out}\n[stderr]: {err}"
    if out:
        return out
    if err:
        return f"<empty stdout> [stderr]: {err}"
    return "<empty>"


def run_stage_dr6(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """dr6: Print page size (internal/stage_init.go)."""
    step_id, step_name = "dr6", "Print page size"
    page_size = rng.choice([512, 1024, 2048, 4096, 8192, 16384, 32768])
    db_path = work_dir / "test.db"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(f"PRAGMA page_size = {page_size};")
        conn.execute("CREATE TABLE test (id integer primary key, name text);")
        conn.commit()
    finally:
        conn.close()

    args = ["test.db", ".dbinfo"]
    cmd_str = make_command_display(args)
    expected = f"database page size: {page_size}"
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")

    pattern = re.compile(rf"database page size:\s+{page_size}\b")
    if not pattern.search(stdout):
        return StepOutcome(
            step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr),
            "0", str(rc), "FAIL", f"Expected stdout to contain {expected!r}",
        )
    return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def run_stage_ce0(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """ce0: Print number of tables (internal/stage_print_table_count.go)."""
    step_id, step_name = "ce0", "Print number of tables"
    table_count = 2 + rng.randrange(0, 7)
    table_names = rng.sample(SAFE_WORDS, table_count)
    db_path = work_dir / "test.db"

    conn = sqlite3.connect(str(db_path))
    try:
        for name in table_names:
            conn.execute(f"create table {name} (id integer primary key, name text);")
        conn.commit()
    finally:
        conn.close()

    args = ["test.db", ".dbinfo"]
    cmd_str = make_command_display(args)
    expected = f"number of tables: {table_count}"
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")

    pattern = re.compile(rf"number of tables:\s+{table_count}\b")
    if not pattern.search(stdout):
        return StepOutcome(
            step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr),
            "0", str(rc), "FAIL", f"Expected stdout to contain {expected!r}",
        )
    return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def run_stage_sz4(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """sz4: Print table names (internal/stage_table_names.go)."""
    step_id, step_name = "sz4", "Print table names"
    table_names = sorted(rng.sample(SAFE_WORDS, 5))
    db_path = work_dir / "test.db"

    conn = sqlite3.connect(str(db_path))
    try:
        for name in table_names:
            conn.execute(f"create table {name} (id integer primary key, name text);")
        conn.commit()
    finally:
        conn.close()

    args = ["test.db", ".tables"]
    cmd_str = make_command_display(args)
    expected = " ".join(table_names)
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")

    pattern = re.compile(r"\s+".join(re.escape(t) for t in table_names))
    if not pattern.search(stdout):
        return StepOutcome(
            step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr),
            "0", str(rc), "FAIL", f"Expected stdout to match {expected!r}",
        )
    return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def run_stage_nd9(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """nd9: Count rows in a table (internal/stage_row_counts.go)."""
    step_id, step_name = "nd9", "Count rows in a table"
    table_name = rng.choice(SAFE_WORDS)
    row_count = rng.randrange(100, 200)
    db_path = work_dir / "test.db"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(f"create table {table_name} (id integer primary key, name text);")
        values = ", ".join(["('dummy_value')"] * row_count)
        conn.execute(f"insert into {table_name} (name) VALUES {values};")
        conn.commit()
    finally:
        conn.close()

    query = f"select count(*) from {table_name}"
    args = ["test.db", query]
    cmd_str = make_command_display(args)
    expected = f"{row_count}"
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")

    if stdout.replace("\r\n", "\n") != f"{row_count}\n":
        return StepOutcome(
            step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr),
            "0", str(rc), "FAIL", f"Expected {f'{row_count}\\n'!r} as stdout, got {stdout!r}",
        )
    return StepOutcome(step_id, step_name, cmd_str, expected, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def create_random_multi_column_table(
    db_path: Path, rng: random.Random
) -> tuple[str, list[str], list[dict[str, str]]]:
    """Create a 5-column table with 4..7 random rows matching schema_generators.go."""
    pool = rng.sample(SAFE_WORDS, 6)
    table_name = pool[0]
    col_names = pool[1:6]
    num_records = 4 + rng.randrange(0, 4)

    records: list[dict[str, str]] = []
    for _ in range(num_records):
        records.append({col: rng.choice(SAFE_FIRST_NAMES) for col in col_names})

    conn = sqlite3.connect(str(db_path))
    try:
        cols_def = ", ".join(f"{c} text" for c in col_names)
        conn.execute(f"create table {table_name} (id integer primary key, {cols_def});")
        rows_sql = ", ".join(
            "(" + ", ".join(f"'{rec[c]}'" for c in col_names) + ")"
            for rec in records
        )
        conn.execute(f"insert into {table_name} ({', '.join(col_names)}) VALUES {rows_sql};")
        conn.commit()
    finally:
        conn.close()

    return table_name, col_names, records


def compare_unordered_lines(actual_stdout: str, expected_lines: list[str]) -> str | None:
    """Validate line count and sorted line equality like sqlite-tester."""
    actual_lines = split_lines(actual_stdout)
    if len(actual_lines) != len(expected_lines):
        return f"Expected exactly {len(expected_lines)} lines of output, got {len(actual_lines)}"
    if sorted(actual_lines) != sorted(expected_lines):
        return f"Expected values {sorted(expected_lines)}, got {sorted(actual_lines)}"
    return None


def run_stage_az9(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """az9: Read data from a single column (internal/stage_read_single_column.go)."""
    step_id, step_name = "az9", "Read data from a single column"
    db_path = work_dir / "test.db"
    table_name, col_names, records = create_random_multi_column_table(db_path, rng)
    target_col = rng.choice(col_names)
    expected_lines = [rec[target_col] for rec in records]

    query = f"select {target_col} from {table_name}"
    args = ["test.db", query]
    cmd_str = make_command_display(args)
    expected_display = "\n".join(expected_lines)
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")
    if cmp_err := compare_unordered_lines(stdout, expected_lines):
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", cmp_err)

    return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def run_stage_vc9(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """vc9: Read data from multiple columns (internal/stage_read_multiple_columns.go)."""
    step_id, step_name = "vc9", "Read data from multiple columns"
    db_path = work_dir / "test.db"
    table_name, col_names, records = create_random_multi_column_table(db_path, rng)
    target_cols = rng.sample(col_names, 3)
    expected_lines = ["|".join(rec[c] for c in target_cols) for rec in records]

    query = f"select {', '.join(target_cols)} from {table_name}"
    args = ["test.db", query]
    cmd_str = make_command_display(args)
    expected_display = "\n".join(expected_lines)
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")
    if cmp_err := compare_unordered_lines(stdout, expected_lines):
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", cmp_err)

    return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def run_stage_rf3(
    exe_path: Path, work_dir: Path, rng: random.Random, _fixtures_dir: Path | None
) -> StepOutcome:
    """rf3: Filter data with a WHERE clause (internal/stage_where.go)."""
    step_id, step_name = "rf3", "Filter data with a WHERE clause"
    db_path = work_dir / "test.db"
    table_name, col_names, records = create_random_multi_column_table(db_path, rng)
    target_cols = rng.sample(col_names, 3)
    filter_col = rng.choice(col_names)
    filter_val = records[0][filter_col]

    expected_lines = [
        "|".join(rec[c] for c in target_cols)
        for rec in records
        if rec[filter_col] == filter_val
    ]

    query = f"select {', '.join(target_cols)} from {table_name} where {filter_col} = '{filter_val}'"
    args = ["test.db", query]
    cmd_str = make_command_display(args)
    expected_display = "\n".join(expected_lines)
    rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=10)

    if run_err:
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
    if db_err := verify_db_intact(db_path):
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", db_err)
    if rc != 0:
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")
    if cmp_err := compare_unordered_lines(stdout, expected_lines):
        return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", cmp_err)

    return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "PASS")


def locate_fixture(filename: str, project_root: Path, fixtures_dir: Path | None) -> Path | None:
    """Search candidate local directories for a database fixture without downloading."""
    candidates = []
    if fixtures_dir is not None:
        candidates.append(fixtures_dir / filename)
    candidates.extend([
        project_root / filename,
        project_root / "fixtures" / filename,
    ])
    for candidate in candidates:
        if candidate.is_file() and candidate.stat().st_size > 1024:
            return candidate
    return None


def run_fixture_query_stage(
    step_id: str,
    step_name: str,
    fixture_name: str,
    queries: list[str],
    num_queries: int,
    timeout_sec: float,
    exe_path: Path,
    work_dir: Path,
    rng: random.Random,
    project_root: Path,
    fixtures_dir: Path | None,
) -> StepOutcome:
    """Shared runner for fixture-backed stages (ws9 and nz8)."""
    fixture_path = locate_fixture(fixture_name, project_root, fixtures_dir)
    if fixture_path is None:
        return StepOutcome(
            step_id=step_id,
            step_name=step_name,
            command=f"./sqlite test.db \"<{num_queries} randomized queries on {fixture_name}>\"",
            expected_result=f"Matching query output from {fixture_name}",
            actual_result="N/A",
            expected_exit_code="0",
            actual_exit_code="N/A",
            status="SKIPPED",
            failure_reason=(
                f"External database fixture '{fixture_name}' is not present locally. "
                "Obtain it from codecrafters-io/sample-sqlite-databases (or codecrafters-io/sqlite-tester LFS) "
                "and pass --fixtures-dir <path> or place it in the project root."
            ),
            executed=False,
        )

    db_path = work_dir / "test.db"
    try:
        os.symlink(fixture_path, db_path)
    except OSError:
        shutil.copy2(fixture_path, db_path)

    selected_queries = rng.sample(queries, num_queries)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        executed_cmds: list[str] = []
        for query in selected_queries:
            args = ["test.db", query]
            cmd_str = make_command_display(args)
            executed_cmds.append(cmd_str)
            expected_rows = [f"{row[0]}|{row[1]}" for row in conn.execute(query).fetchall()]
            expected_display = "\n".join(expected_rows)

            rc, stdout, stderr, run_err = run_binary(exe_path, args, work_dir, timeout_sec=timeout_sec)
            if run_err:
                return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", run_err)
            if rc != 0:
                return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", f"Expected exit code 0, got {rc}")
            if cmp_err := compare_unordered_lines(stdout, expected_rows):
                return StepOutcome(step_id, step_name, cmd_str, expected_display, format_actual_output(stdout, stderr), "0", str(rc), "FAIL", cmp_err)

        return StepOutcome(
            step_id=step_id,
            step_name=step_name,
            command="; ".join(executed_cmds),
            expected_result=f"All {num_queries} randomized queries matched reference SQLite output",
            actual_result=f"All {num_queries} randomized queries matched",
            expected_exit_code="0",
            actual_exit_code="0",
            status="PASS",
        )
    finally:
        conn.close()


def run_stage_ws9(
    exe_path: Path, work_dir: Path, rng: random.Random, fixtures_dir: Path | None
) -> StepOutcome:
    """ws9: Retrieve data using a full-table scan (internal/stage_table_scan.go)."""
    return run_fixture_query_stage(
        step_id="ws9",
        step_name="Retrieve data using a full-table scan",
        fixture_name="superheroes.db",
        queries=SUPERHEROES_QUERIES,
        num_queries=3,
        timeout_sec=60.0,
        exe_path=exe_path,
        work_dir=work_dir,
        rng=rng,
        project_root=Path(__file__).resolve().parent,
        fixtures_dir=fixtures_dir,
    )


def run_stage_nz8(
    exe_path: Path, work_dir: Path, rng: random.Random, fixtures_dir: Path | None
) -> StepOutcome:
    """nz8: Retrieve data using an index (internal/stage_index_scan.go)."""
    return run_fixture_query_stage(
        step_id="nz8",
        step_name="Retrieve data using an index",
        fixture_name="companies.db",
        queries=COMPANIES_QUERIES,
        num_queries=2,
        timeout_sec=20.0,
        exe_path=exe_path,
        work_dir=work_dir,
        rng=rng,
        project_root=Path(__file__).resolve().parent,
        fixtures_dir=fixtures_dir,
    )


CHALLENGE_STEPS: list[ChallengeStep] = [
    ChallengeStep("dr6", "Print page size", run_stage_dr6),
    ChallengeStep("ce0", "Print number of tables", run_stage_ce0),
    ChallengeStep("sz4", "Print table names", run_stage_sz4),
    ChallengeStep("nd9", "Count rows in a table", run_stage_nd9),
    ChallengeStep("az9", "Read data from a single column", run_stage_az9),
    ChallengeStep("vc9", "Read data from multiple columns", run_stage_vc9),
    ChallengeStep("rf3", "Filter data with a WHERE clause", run_stage_rf3),
    ChallengeStep("ws9", "Retrieve data using a full-table scan", run_stage_ws9, fixture_name="superheroes.db"),
    ChallengeStep("nz8", "Retrieve data using an index", run_stage_nz8, fixture_name="companies.db"),
]


def print_step_list() -> None:
    """Display all challenge steps in original CodeCrafters order."""
    print(f"Challenge: {CHALLENGE_NAME}")
    print("Available steps (in original order):")
    for idx, step in enumerate(CHALLENGE_STEPS, start=1):
        fixture_note = f" [requires external fixture: {step.fixture_name}]" if step.fixture_name else ""
        print(f"  {idx}. [{step.step_id}] {step.step_name}{fixture_note}")


def print_outcome(outcome: StepOutcome) -> None:
    """Print a single step result in the requested structured format."""
    print(f"Challenge: {CHALLENGE_NAME}")
    print(f"Step ID: {outcome.step_id}")
    print(f"Step Name: {outcome.step_name}")
    print(f"Command: {outcome.command}")
    print(f"Expected Result: {outcome.expected_result}")
    print(f"Actual Result: {outcome.actual_result}")
    print(f"Exit Code: {outcome.expected_exit_code} vs {outcome.actual_exit_code}")
    print(f"Status: {outcome.status}")
    if outcome.failure_reason:
        print(f"Failure Reason: {outcome.failure_reason}")
    print("-" * 60)


def print_summary(outcomes: list[StepOutcome]) -> None:
    """Print the final execution summary."""
    total_discovered = len(CHALLENGE_STEPS)
    total_executed = sum(1 for o in outcomes if o.executed)
    passed = sum(1 for o in outcomes if o.status == "PASS")
    failed = sum(1 for o in outcomes if o.status == "FAIL")
    skipped = sum(1 for o in outcomes if o.status == "SKIPPED")

    print("Summary:")
    print(f"- Total tests discovered: {total_discovered}")
    print(f"- Total tests executed: {total_executed}")
    print(f"- Passed tests: {passed}")
    print(f"- Failed tests: {failed}")
    print(f"- Skipped tests: {skipped}")
    print("- Tests unavailable from the public repository: 0 (ws9 and nz8 require external DB fixtures if absent locally)")


def execute_steps(
    selected_steps: list[ChallengeStep],
    project_root: Path,
    fixtures_dir: Path | None,
    seed: int | None,
    stop_on_fail: bool,
) -> int:
    """Compile once in an isolated temp directory and run the selected steps."""
    rng = random.Random(seed)
    outcomes: list[StepOutcome] = []

    with tempfile.TemporaryDirectory(prefix="cc_sqlite_test_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        build_dir = tmp_root / "build"
        build_dir.mkdir(parents=True, exist_ok=True)

        exe_path, compile_cmd, compile_err = compile_implementation(project_root, build_dir)
        if exe_path is None:
            first_step = selected_steps[0]
            outcomes.append(
                StepOutcome(
                    step_id=first_step.step_id,
                    step_name=first_step.step_name,
                    command=compile_cmd,
                    expected_result="Successful compilation of C/C++ implementation",
                    actual_result="Compilation did not produce an executable",
                    expected_exit_code="0",
                    actual_exit_code="1",
                    status="FAIL",
                    failure_reason=compile_err,
                    executed=True,
                )
            )
            for remaining in selected_steps[1:]:
                outcomes.append(
                    StepOutcome(
                        step_id=remaining.step_id,
                        step_name=remaining.step_name,
                        command="N/A",
                        expected_result="N/A",
                        actual_result="N/A",
                        expected_exit_code="0",
                        actual_exit_code="N/A",
                        status="SKIPPED",
                        failure_reason=f"Skipped because prerequisite step '{first_step.step_id}' failed to compile.",
                        executed=False,
                    )
                )
        else:
            failed_prerequisite: str | None = None
            for idx, step in enumerate(selected_steps):
                if stop_on_fail and failed_prerequisite is not None:
                    outcomes.append(
                        StepOutcome(
                            step_id=step.step_id,
                            step_name=step.step_name,
                            command="N/A",
                            expected_result="N/A",
                            actual_result="N/A",
                            expected_exit_code="0",
                            actual_exit_code="N/A",
                            status="SKIPPED",
                            failure_reason=f"Skipped because prerequisite step '{failed_prerequisite}' failed.",
                            executed=False,
                        )
                    )
                    continue

                step_work_dir = tmp_root / f"step_{idx}_{step.step_id}"
                step_work_dir.mkdir(parents=True, exist_ok=True)
                outcome = step.runner(exe_path, step_work_dir, rng, fixtures_dir)
                outcomes.append(outcome)
                if outcome.status == "FAIL" and stop_on_fail:
                    failed_prerequisite = step.step_id

    for outcome in outcomes:
        print_outcome(outcome)
    print_summary(outcomes)

    return 1 if any(o.status == "FAIL" for o in outcomes) else 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Local CodeCrafters 'Build your own SQLite' challenge test runner."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="Display all available challenge test steps.")
    group.add_argument("--id", dest="step_id", help="Execute a test using its original step ID (e.g., dr6).")
    group.add_argument("--step", dest="step_name", help='Execute a test using its original step name (e.g., "Print page size").')
    group.add_argument("--all", action="store_true", help="Execute all available tests in original challenge order.")

    parser.add_argument(
        "--fixtures-dir",
        type=Path,
        default=None,
        help="Optional directory containing superheroes.db and/or companies.db for stages ws9/nz8.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional random seed for reproducible test database generation.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if args.list:
        print_step_list()
        return 0

    project_root = Path(__file__).resolve().parent

    if args.all:
        return execute_steps(
            CHALLENGE_STEPS,
            project_root=project_root,
            fixtures_dir=args.fixtures_dir,
            seed=args.seed,
            stop_on_fail=True,
        )

    if args.step_id:
        matches = [s for s in CHALLENGE_STEPS if s.step_id.lower() == args.step_id.strip().lower()]
        if not matches:
            print(f"Error: Unknown step ID '{args.step_id}'. Use --list to see valid step IDs.", file=sys.stderr)
            return 2
        return execute_steps(
            matches,
            project_root=project_root,
            fixtures_dir=args.fixtures_dir,
            seed=args.seed,
            stop_on_fail=False,
        )

    if args.step_name:
        matches = [s for s in CHALLENGE_STEPS if s.step_name.lower() == args.step_name.strip().lower()]
        if not matches:
            print(f"Error: Unknown step name '{args.step_name}'. Use --list to see valid step names.", file=sys.stderr)
            return 2
        return execute_steps(
            matches,
            project_root=project_root,
            fixtures_dir=args.fixtures_dir,
            seed=args.seed,
            stop_on_fail=False,
        )

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
