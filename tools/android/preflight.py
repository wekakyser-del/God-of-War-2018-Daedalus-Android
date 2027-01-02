#!/usr/bin/env python3
"""Local preflight gate for the GOW 2018 Android build.

Reproduces the CI step "Source and native preparation tests"
(.github/workflows/bionic-apk.yml) locally, so patch-layer conflicts and
stale tests are caught BEFORE dispatching a build instead of after.

Usage:
    python3 tools/android/preflight.py            # patch layers + python tests
    python3 tools/android/preflight.py --full     # + native C/C++ host tests

Exit code 0 = safe to dispatch. Nonzero = do not dispatch; the summary
names the failing stage, patch, or test.

Known local-environment artifact: test_gow2018_cache_persistence
(test_restart_and_failures) aborts with SIGABRT on some local machines.
It fails the same way at the v12 commit (8fc1fb0) locally and passed in
v12 CI, so it is environment-only, not a code regression. When the full
discover run dies, preflight reruns discover excluding only that test;
if everything else passes, the crash is reported as KNOWN-ENV and does
not block dispatch. Any other failure still blocks.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KNOWN_ENV_TEST = "cache_persistence"  # substring of the test id, see docstring

results = []  # (stage, status, detail)  status: PASS / FAIL / KNOWN-ENV / SKIP


def run(cmd, env_extra=None, timeout=1800):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(cmd, cwd=ROOT, env=env, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout)
    return p.returncode, p.stdout


def stage(name, cmd, env_extra=None, fail_hint=None):
    print(f"\n=== {name} ===")
    print("$ " + " ".join(str(c) for c in cmd))
    try:
        rc, out = run(cmd, env_extra)
    except subprocess.TimeoutExpired:
        results.append((name, "FAIL", "timed out"))
        print("TIMEOUT")
        return False
    tail = "\n".join(out.rstrip().splitlines()[-25:])
    if tail:
        print(tail)
    if rc == 0:
        results.append((name, "PASS", ""))
        return True
    detail = fail_hint(out) if fail_hint else f"exit {rc}"
    results.append((name, "FAIL", detail))
    return False


def patch_hint(out):
    m = re.search(r"(gow2018-[\w-]+\.patch)", out)
    f = re.search(r"error: patch failed: (\S+)", out)
    parts = []
    if m:
        parts.append(f"patch {m.group(1)} does not apply")
    if f:
        parts.append(f"at {f.group(1)}")
    return " ".join(parts) or "patch layer sequence failed (see output above)"


def test_hint(out):
    names = re.findall(r"^(?:FAIL|ERROR): (\S+)", out, re.M)
    if names:
        return "failing: " + ", ".join(names[:10])
    return "test run failed (see output above)"


# Inline runner: unittest discover excluding tests whose id contains a needle.
FILTERED_RUNNER = """
import sys, unittest
needle, pattern = sys.argv[1], sys.argv[2]
suite = unittest.TestLoader().discover("tests", pattern=pattern)
def keep(s):
    out = unittest.TestSuite()
    for t in s:
        if isinstance(t, unittest.TestSuite):
            out.addTests(keep(t))
        elif needle not in t.id():
            out.addTest(t)
    return out
result = unittest.TextTestRunner(verbosity=1).run(keep(suite))
sys.exit(0 if result.wasSuccessful() else 1)
"""


def discover_stage(name, pattern):
    print(f"\n=== {name} ===")
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests",
           "-p", pattern]
    print("$ " + " ".join(cmd))
    rc, out = run(cmd)
    print("\n".join(out.rstrip().splitlines()[-25:]))
    if rc == 0:
        results.append((name, "PASS", ""))
        return True
    if rc < 0 or "Aborted" in out or "SIGABRT" in out:
        # Process died (e.g. SIGABRT). Isolate: rerun without the known
        # environment-only test. Only that exact crash is excused.
        print(f"\n-- discover died (exit {rc}); rerunning excluding "
              f"'{KNOWN_ENV_TEST}' to isolate --")
        rc2, out2 = run([sys.executable, "-c", FILTERED_RUNNER,
                         KNOWN_ENV_TEST, pattern])
        print("\n".join(out2.rstrip().splitlines()[-25:]))
        if rc2 == 0:
            results.append((name, "KNOWN-ENV",
                            f"only {KNOWN_ENV_TEST} crashes locally "
                            "(also at v12 locally; passed v12 CI)"))
            return True
        results.append((name, "FAIL", test_hint(out2)))
        return False
    results.append((name, "FAIL", test_hint(out)))
    return False



def full_patch_sequence(candidate):
    """Apply build_gpu.sh patches that layers.py does not cover."""
    name = "full parallel patch sequence (build_gpu.sh)"
    print(f"\n=== {name} ===")
    build = (ROOT / "tools/android/bionic/build_gpu.sh").read_text()
    layers = (ROOT / "tests/r138/layers.py").read_text()
    order = []
    for rev in re.findall(r"gow2018-(parallel|r\d+)\.patch", build):
        if rev not in order:
            order.append(rev)
    covered = set(re.findall(r"\b(parallel|r\d+)\b", layers))
    extra = [rev for rev in order if rev not in covered]
    print("patches beyond layers.py:", " ".join(extra) or "(none)")
    for rev in extra:
        patch = ROOT / f"tools/android/bionic/gow2018-{rev}.patch"
        p = subprocess.run(["git", "apply", str(patch)], cwd=candidate,
                           text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
        if p.returncode != 0:
            print(p.stdout.rstrip())
            results.append((name, "FAIL",
                            f"patch gow2018-{rev}.patch does not apply "
                            "(update its context for tree edits)"))
            return False
        print(f"applied gow2018-{rev}.patch")
    results.append((name, "PASS", ""))
    return True

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--full", action="store_true",
                    help="also compile/run the native C/C++ host tests "
                         "from the CI step (needs g++/gcc)")
    args = ap.parse_args()
    py = sys.executable

    rc, head = run(["git", "rev-parse", "--short", "HEAD"])
    print(f"Preflight at {head.strip() if rc == 0 else '(unknown head)'} "
          f"in {ROOT}")

    ok = True
    with tempfile.TemporaryDirectory(prefix="gow-preflight-") as td:
        # 1. Patch-layer sequence: the exact application order CI uses.
        #    Catches patch context conflicts (e.g. r165 vs tree edits).
        layers_ok = stage("patch layers (tests/r138/layers.py)",
                          [py, "tests/r138/layers.py",
                           str(Path(td) / "check")],
                          fail_hint=patch_hint)
        ok &= layers_ok
        # 1b. Full parallel-renderer patch sequence. layers.py stops at
        #     r173, but build_gpu.sh keeps applying r175..r223 on top;
        #     v13's checkpoint broke r180/r181/r188/r223 context there
        #     and CI failed 44 s into the build step (run 53209736280)
        #     while preflight was green. Apply every build_gpu.sh patch
        #     layers.py does not cover, in build order, on the candidate.
        if layers_ok:
            ok &= full_patch_sequence(Path(td) / "check" / "candidate")
        # 1c. Host syntax check of the runtime C files (-Werror in CI's
        #     build_runtime.sh). Cheap; catches the C compile class.
        #     GPU C++ syntax needs fetched deps (fmt/vulkan/boost), so it
        #     is not reproduced here; the patch-sequence stage above is
        #     what guards the GPU tree edits.
        if shutil.which("gcc"):
            ok &= stage(
                "runtime C syntax (gcc -fsyntax-only)",
                ["gcc", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                 "-fsyntax-only", "-I.", "-Isrc",
                 "src/runtime_thread.c", "src/runtime_mutex.c",
                 "src/runtime_sema.c", "src/runtime_evf.c"])
        else:
            results.append(("runtime C syntax (gcc -fsyntax-only)",
                            "SKIP", "gcc not installed"))
        # 2. Small standalone suites CI runs before discover.
        ok &= stage("r172 exec tests", [py, "tests/r172/test_exec.py"],
                    fail_hint=test_hint)
        ok &= stage("r173 pack tests",
                    [py, "-m", "unittest", "r173.test_pack"],
                    env_extra={"PYTHONPATH": "tests"}, fail_hint=test_hint)
        # 3. Full python test discover, exactly CI's pattern.
        ok &= discover_stage("unittest discover test_gow2018*.py",
                             "test_gow2018*.py")
        # 4. Remaining python checks from the CI step.
        ok &= stage("build_prepare host",
                    ["bash", "tools/android/bionic/build_prepare.sh", "host"])
        ok &= discover_stage("unittest discover test_bionic_prepare.py",
                             "test_bionic_prepare.py")
        ok &= stage("compileall tools/android/bionic scripts",
                    [py, "-m", "compileall", "-q",
                     "tools/android/bionic", "scripts"])

        if args.full:
            native = [
                ("thread-trace", ["g++", "-std=c++20", "-I.",
                                  "tests/gow2018_thread_trace.cpp"]),
                ("affinity", ["g++", "-std=c++20", "-I.",
                              "tests/gow2018_affinity.cpp"]),
                ("sampler62", ["g++", "-std=c++20", "-O2",
                               "tests/gow2018_sampler62.cpp"]),
                ("fiber", ["g++", "-std=c++20", "-pthread",
                           "tests/test_fiber_bionic.cpp"]),
                ("stack", ["g++", "-std=c++20", "tests/gow2018_stack.cpp"]),
                ("prt", ["gcc", "-std=c11", "-O2", "-I.", "-Isrc",
                         "-ffunction-sections", "-fdata-sections",
                         "-Wl,--gc-sections", "tests/gow2018_prt.c",
                         "-pthread"]),
                ("hooks", ["gcc", "-std=c11", "-O2", "-I.", "-Isrc",
                           "-ffunction-sections", "-fdata-sections",
                           "-Wl,--gc-sections", "tests/gow2018_hooks.c",
                           "-pthread"]),
                ("image", ["gcc", "-std=c11", "-O2", "-I.", "-Isrc",
                           "-ffunction-sections", "-fdata-sections",
                           "-Wl,--gc-sections", "tests/gow2018_image.c",
                           "-pthread"]),
                ("stream", ["gcc", "-std=c11", "-O2", "-I.", "-Isrc",
                            "-ffunction-sections", "-fdata-sections",
                            "-Wl,--gc-sections", "tests/gow2018_stream.c",
                            "-pthread"]),
            ]
            for name, cmd in native:
                if not shutil.which(cmd[0]):
                    results.append((f"native {name}", "SKIP",
                                    f"{cmd[0]} not installed"))
                    continue
                exe = str(Path(td) / name)
                if stage(f"native {name} compile", cmd + ["-o", exe]):
                    ok &= stage(f"native {name} run", [exe])
                else:
                    ok = False

    print("\n================ PREFLIGHT SUMMARY ================")
    for name, status, detail in results:
        print(f"[{status:9}] {name}" + (f" -- {detail}" if detail else ""))
    if ok:
        print("\nPREFLIGHT GREEN: safe to dispatch bionic-apk.yml.")
        return 0
    print("\nPREFLIGHT RED: do NOT dispatch. Fix the FAIL stages above first.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
