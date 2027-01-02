# Preflight gate — run before dispatching a build

Repeated failure mode (2027-01-01, v13): builds were dispatched, then
failed minutes later in the CI step **"Source and native preparation
tests"** on patch-layer conflicts (r165 context vs tree edits) and stale
tests asserting pre-change behaviour. Each cycle cost a dispatch, a wait,
and a log-reading round-trip — and browser log reports invented failure
lines three times, sending fixes after tests that do not exist.

## The gate

Before dispatching `bionic-apk.yml` on any head, run locally:

```
python3 tools/android/preflight.py          # patch layers + python tests
python3 tools/android/preflight.py --full   # + native C/C++ host tests
```

- Exit 0 (PREFLIGHT GREEN) = dispatch.
- Nonzero (PREFLIGHT RED) = do not dispatch; the summary names the
  failing patch or test. Fix, rerun preflight, then dispatch.

The script reproduces the CI step's local-feasible checks in order:
patch-layer sequence (`tests/r138/layers.py`, the exact `git apply`
order CI uses), the full parallel-renderer patch sequence from
`build_gpu.sh` beyond layers.py (r175..r223 — v13's checkpoint broke
r180/r181/r188/r223 context and CI run 53209736280 failed 44 s into
the build step while the old preflight was green), a host syntax check
of the runtime C files, r172/r173 suites, full
`unittest discover -s tests -p 'test_gow2018*.py'`,
`build_prepare.sh host`, `test_bionic_prepare.py`, and `compileall`.
`--full` adds the native host tests CI compiles with g++/gcc.
CI-only pieces (kotlinc log-archive test, unicorn bachata tests,
spirv-val, aapt2) are not reproduced; they have not been the failure
source.

## Rules that go with it

1. Never dispatch on a head that has not passed preflight locally.
2. Never trust a quoted CI log line until the named test/file is
   confirmed to exist in the tree at that head (`grep` it). Three
   invented failures (`artifact_version`, `gc_step`, `test_lua_gc_scheduler`)
   each cost a fix cycle.
3. When behaviour changes intentionally (cache partitioning, trim
   floors, ...), update the tests asserting the old behaviour in the
   same commit — preflight will catch it if forgotten, before CI does.

## Known local-environment artifact

`test_gow2018_cache_persistence::test_restart_and_failures` aborts with
SIGABRT on some local machines. It fails identically at the v12 commit
(`8fc1fb0`) locally and passed in v12 CI, so it is environment-only.
Preflight detects the crash, reruns discover excluding only that test,
and reports it as `KNOWN-ENV` without blocking — but only if everything
else passes. Any other failure is RED.
