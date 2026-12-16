"""Run every test in this folder, in sandboxes, and say plainly whether everything still works.

    python tests/run_all.py            all Python suites + the PowerShell bridge tests, then every function no test ran
    python tests/run_all.py --quick    Python suites only (skips the slower PowerShell bridge run)
    python tests/run_all.py -k api     only suites whose file name contains "api"

For CI (.github/workflows/ci.yml) the suites are shared out between machines, and the checks that need all of them
come after:
    python tests/run_all.py --shard 2/2 --keep out/      the 2nd of 2 shares of the suites (by expected time)
    python tests/run_all.py --bridges --keep out/        only the PowerShell bridge tests
    python tests/run_all.py --gate out1/ out2/ ...       every function run by some test, nothing left the sandbox

Every function (Python and the PowerShell bridges) must be run by some test: one that isn't fails the run, so new code
comes with its test.

Every Python test runs with tests/_guard on PYTHONPATH: writing to an installed hub's folders or this repo's data, connecting anywhere but this machine (or to the real Syncthing), and running ssh,
adb, schtasks and the like are refused and reported, so a test can never touch the real setup. Exits non-zero if
anything failed or a test tried to reach outside its sandbox.
"""
import ast
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
CODE = ["dashboard/*.py", "dashboard/pc/*.py", "bridges/hub/*.py", "bridges/lib/*.py"]
CODE_PS = ["bridges/lib/*.ps1", "bridges/hub/*.ps1"]   # the PowerShell bridges: recorded by test-bridges.ps1 (breakpoints)


def functions(path):
    """Every function and method in a file, by the qualified name Python gives it (Class.method, outer.<locals>.inner)."""
    out = []

    def walk(node, prefix):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = prefix + n.name
                out.append((q, n.lineno))
                walk(n, q + ".<locals>.")
            elif isinstance(n, ast.ClassDef):
                walk(n, prefix + n.name + ".")
            else:
                walk(n, prefix)
    walk(ast.parse(open(path, encoding="utf-8").read()), "")
    return out


def ps_functions(path):
    """Every function in a PowerShell file, by name (nested ones included)."""
    text = open(path, encoding="utf-8-sig").read()
    return [(m.group(1), text.count(chr(10), 0, m.start()) + 1) for m in re.finditer(r"(?m)^\s*function\s+([\w-]+)", text)]


def run(cmd, env, timeout):
    t = time.time()
    try:
        p = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        out, code = p.stdout + p.stderr, p.returncode
    except subprocess.TimeoutExpired as e:
        out, code = (e.stdout or "") + f"\nTIMED OUT after {timeout} s", -1
        out = out if isinstance(out, str) else out.decode("utf-8", "replace")
    return out, code, time.time() - t


# rough seconds per suite on a Windows machine (from a full run), so CI's machines get about the same amount each
EXPECTED = {"test_threeds_bridge.py": 241, "test_folder_check.py": 34, "test_conflicts_slots.py": 29, "test_api.py": 23, "test_hubsettings.py": 1,
            "test_devices.py": 13, "test_switch_bridge.py": 11, "test_accounts.py": 10, "test_ra.py": 8, "test_ra_signin_all.py": 7,
            "test_send_report.py": 6, "test_transfer_pak.py": 6}   # anything else: a few seconds


def shard_of(suites, k, n):
    """The suites for machine k of n: the slowest first, each to whichever machine has least so far."""
    loads, picks = [0.0] * n, [[] for _ in range(n)]
    for s in sorted(suites, key=lambda s: (-EXPECTED.get(os.path.basename(s), 3), s)):
        i = loads.index(min(loads))
        loads[i] += EXPECTED.get(os.path.basename(s), 3)
        picks[i].append(s)
    return sorted(picks[k - 1])


def report_untested(seen, ps_seen):
    """Print how much of each file the tests ran, and every function none did; return those."""
    untested = []
    print()
    print("  Functions run by the tests, per file:")
    files = [(p, functions(p)) for pat in CODE for p in sorted(glob.glob(os.path.join(REPO, pat)))]
    if ps_seen is not None:   # the PowerShell suite ran: its bridges count too
        files += [(p, ps_functions(p)) for pat in CODE_PS for p in sorted(glob.glob(os.path.join(REPO, pat)))]
    total = hit = 0
    for path, fs in files:
        base = os.path.basename(path)
        ran = ps_seen if path.endswith(".ps1") else seen
        got = [q for q, _ in fs if (base, q) in ran]
        total, hit = total + len(fs), hit + len(got)
        untested += [f"{os.path.relpath(path, REPO)}:{ln} {q}" for q, ln in fs if (base, q) not in ran]
        if fs:
            print(f"      {os.path.relpath(path, REPO):<34} {len(got):>4} of {len(fs):<4} ({100 * len(got) // len(fs)}%)")
    print(f"      {'all':<34} {hit:>4} of {total:<4} ({100 * hit // max(total, 1)}%)"
          + ("" if ps_seen is not None else "   (Python only: run without --quick to include the PowerShell bridges)"))
    if untested:
        print()
        print("  Not run by any test (every function should be; add a test for each):")
        for u in untested:
            print("      " + u)
    return untested


def gate(dirs):
    """After the shards (CI): every function run by some test, from all the machines' coverage put together, and
    nothing any test tried outside its sandbox."""
    seen, ps_seen, refused = set(), None, []
    for d in dirs:
        for f in glob.glob(os.path.join(d, "coverage", "*.json")):
            try:
                seen.update(tuple(x) for x in json.load(open(f, encoding="utf-8")))
            except (OSError, ValueError):
                pass
        ps = os.path.join(d, "ps-coverage.txt")
        if os.path.exists(ps):
            ps_seen = (ps_seen or set()) | {tuple(ln.strip().split("|", 1)) for ln in open(ps, encoding="utf-8-sig") if "|" in ln}
        g = os.path.join(d, "guard.log")
        if os.path.exists(g):
            refused += open(g, encoding="utf-8").read().strip().splitlines()
    untested = report_untested(seen, ps_seen) if seen else []
    if refused:
        print()
        print("  Tests tried to reach outside their sandbox (refused):")
        for ln in sorted(set(refused)):
            print("      " + ln)
    print()
    why = (["tests reached outside their sandbox"] if refused else []) + ([f"{len(untested)} function(s) no test runs"] if untested else []) \
        + ([] if seen else ["no coverage came back from the test machines"])
    if why:
        print("FAILED: " + "; ".join(why))
        sys.exit(1)
    print("ALL PASSED: every function is run by a test, and nothing left the sandbox")


def main():
    args = sys.argv[1:]
    if "--gate" in args:
        return gate(args[args.index("--gate") + 1:])
    quick = "--quick" in args
    only = args[args.index("-k") + 1] if "-k" in args else None
    shard = args[args.index("--shard") + 1] if "--shard" in args else None
    bridges_only = "--bridges" in args
    keep = args[args.index("--keep") + 1] if "--keep" in args else None
    work = os.path.abspath(keep) if keep else tempfile.mkdtemp(prefix="rc-tests-")
    os.makedirs(work, exist_ok=True)
    guard_log, cov_dir, ps_cov = os.path.join(work, "guard.log"), os.path.join(work, "coverage"), os.path.join(work, "ps-coverage.txt")
    os.makedirs(cov_dir, exist_ok=True)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [os.path.join(HERE, "_guard"), os.environ.get("PYTHONPATH")])),
               RC_GUARD_LOG=guard_log, RC_COVERAGE_DIR=cov_dir, RC_PS_COVERAGE=ps_cov, PYTHONIOENCODING="utf-8",
               RC_HUB_CONFIG=os.path.join(HERE, "fixtures", "hub-config.json"))   # every test sees the same made-up hub

    suites = sorted(glob.glob(os.path.join(HERE, "test_*.py")))
    if only:
        suites = [s for s in suites if only in os.path.basename(s)]
    if shard:
        k, n = (int(x) for x in shard.split("/"))
        suites = shard_of(suites, k, n)
        print(f"  machine {k} of {n}: " + ", ".join(os.path.basename(s) for s in suites))
    if bridges_only:
        suites = []
    results = []
    for s in suites:
        name = os.path.basename(s)
        print(f"  {name:<28}", end="", flush=True)
        out, code, secs = run([sys.executable, s], env, 900)
        m = re.search(r"RESULT: (\d+) failure", out)
        fails = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("FAIL")]
        ok = code == 0 and m and m.group(1) == "0"
        print(f"{'ok' if ok else 'FAILED'}  ({sum(1 for ln in out.splitlines() if ln.strip().startswith('PASS'))} checks, {secs:.0f} s)")
        if not ok:
            for ln in fails or out.strip().splitlines()[-15:]:
                print("      " + ln)
            keep = os.path.join(work, name + ".log")   # the whole output, to see why
            open(keep, "w", encoding="utf-8").write(out)
            print(f"      (full output: {keep})")
        results.append((name, ok))
    if (not quick and not only and not shard) or bridges_only:
        name = "test-bridges.ps1"
        print(f"  {name:<28}", end="", flush=True)
        out, code, secs = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(HERE, name)], env, 900)
        m = re.search(r"RESULT: (\d+) failure", out)
        ok = code == 0 and m and m.group(1) == "0"
        print(f"{'ok' if ok else 'FAILED'}  ({out.count('  PASS')} checks, {secs:.0f} s)")
        if not ok:
            for ln in [x for x in out.splitlines() if x.strip().startswith("FAIL")] or out.strip().splitlines()[-15:]:
                print("      " + ln.strip())
        results.append((name, ok))

    refused = open(guard_log, encoding="utf-8").read().strip().splitlines() if os.path.exists(guard_log) else []
    if refused:
        print("\n  Tests tried to reach outside their sandbox (refused):")
        for ln in sorted(set(refused)):
            print("      " + ln)

    # what no test ran
    seen = set()
    for f in glob.glob(os.path.join(cov_dir, "*.json")):
        try:
            seen.update(tuple(x) for x in json.load(open(f, encoding="utf-8")))
        except (OSError, ValueError):
            pass
    untested = []
    if seen and not only and not shard and not bridges_only:   # one shard's coverage is only part of it: --gate adds them up
        ps_seen = {tuple(ln.strip().split("|", 1)) for ln in open(ps_cov, encoding="utf-8-sig") if "|" in ln} if os.path.exists(ps_cov) else None
        untested = report_untested(seen, ps_seen)

    if shard or bridges_only:   # --gate reports these for the whole run, from every machine's guard log
        refused = []
    failed = [n for n, ok in results if not ok]
    print()
    if failed or refused or untested:
        why = ([", ".join(failed) or "no suite failed"] + (["tests reached outside their sandbox"] if refused else [])
               + ([f"{len(untested)} function(s) no test runs"] if untested else []))
        print("FAILED: " + "; ".join(why))
        sys.exit(1)
    print(f"ALL PASSED: {len(results)} suites")


if __name__ == "__main__":
    main()
