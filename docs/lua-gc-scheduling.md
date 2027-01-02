# Testing Lua GC scheduling during loading

A loading screen can continue to submit frames until the game reports a Lua script heap allocation failure. The Android launcher now identifies that failure before reporting a generic exit. A signal or exit code alone does not establish a Lua failure.

## What the switch changes

In the Android Bionic build, **Settings → Diagnostics → Lua GC scheduling (test)** applies on the next game launch. It defaults to off. With affinity profile 5, the standard audit normally restricts general workers to CPUs 0–5. The experiment preserves the existing CPU mask of the Lua GC scheduler when it includes a general CPU. The normal repair still applies if the thread inherited only renderer CPUs. Registered graphics workers keep their original policy.

The experiment changes scheduling only. It does not resize the game’s Lua heap, change the garbage collector, or modify game files. The game can still exhaust its heap. A build with the new native renderer and the matching launcher script is required. Repackaging an old runtime will not enable the test.

## Comparing two runs

1. Keep the same title version, settings and loading sequence. Start with the switch off and export logs after the attempt.
2. Enable the switch, restart the game and repeat. Check the startup message `LuaGC Android scheduling requested`. Every CPU trace window should contain `LuaGC[policy=android` with the thread state, actual affinity mask, window and total CPU time, active samples and major faults, including windows where the scheduler consumed no measurable CPU (before v12 zero-tick rows were dropped, so the line could be absent entirely). The startup message alone only confirms the request.
3. Compare whether each run leaves the loading screen, how long it takes, and whether a Lua allocation error precedes the exit. The CPU hit counters are samples, not residency measurements. Repeat before drawing conclusions. Switch the option off if frame timing deteriorates.

Keep logs private. An exported archive can include device details and storage paths.

## v12 notes

The `goheroa00` Lua heap (2.00 MB) is a guest-side constant: no heap-size constant, WAD table or resize hook exists in this source tree, so enlarging it to 4 MB or 8 MB is not source-supported and would need the exact guest patch point, which must not be guessed. v12 therefore keeps the v11 scheduling experiment and graphics settings unchanged, adds the trace/telemetry above (`GOW2018 telemetry fps=...`, temperatures and major-fault deltas on the `GOW155 memory` line), and reduces host memory pressure on the 8 GB profile (malloc arena cap plus periodic `mallopt(M_PURGE)` (bionic has no `malloc_trim`) under low availability) so the GC scheduler is less likely to be starved by paging.

## v13 notes

v12 showed `LuaGC[policy=android affinity={0..7} state=S total_cpu_ms=0 idle_s=228]`: the scheduler is blocked in a wait, not starved, so affinity cannot wake it. Review of the pthread/condvar/semaphore/event-flag emulations found no lost-wakeup bug in their predicate-under-lock designs. v13 adds LuaGC-focused wait tracing (`GOW13 LuaGC wait-enter/wait-exit/signal` with primitive, object, timeout, wait duration and the signalling thread's name, plus `wchan=` in the trace row and a log line when a semaphore post is dropped on a full semaphore), fixes two latent defects (destroyed condvars resurrecting as fresh objects; cond-wait on a statically-initialised mutex returning EINVAL), and keeps the heap size unchanged — allocation still outpaces collection under paging, so the OOM may recur and the trace decides the next step.

Memory pressure (8 GB, MemAvailable minimum 385 MiB, 1.57M major faults, LMK exit): staging trim floor lowered 1 GiB → 256 MiB, staging keep 128 MiB on the 8 GB profile, heap purge trigger raised to 1 GiB available. `MALLOC_ARENA_MAX` was a glibc variable bionic ignores; the claim is removed.

Pipeline cache: resolution/preset/output no longer partition the cache root (viewport/scissor are dynamic state), so changing resolution reuses compiled pipelines; driver identity and recovery level still partition. Offline precompile now checkpoints the driver cache every 64 pipelines/15 s, so cancelling (exit 80) no longer discards all compiled work.

Battery temperature: Qualcomm battery zones are named `bms`/`batt_therm` (never containing "battery"), may enumerate past zone 63, and may report tenths; all three are handled, plus `bms`/`battery0`/`main` power-supply names.

## v14 notes

v13 trace: `LuaGCSchedulerThread` blocks in `sema_wait` (timeout -1, wchan futex) on `LuaGCSchedulerReadySemaphore` for 126.6 s at zero CPU. Review of `src/runtime_sema.c`: wait predicate, enqueue and signal all run under the registry lock, and a signal posted before the wait leaves a token the wait then acquires, so the host emulation cannot lose this wakeup. What v13 could not show: who created the semaphore, whether anyone ever signals it (successful signals were only logged while LuaGC was already waiting), whether another thread acquires its tokens, and cancel/delete. v14 logs creation with name+creator thread, and every LuaGC-semaphore signal/acquire/cancel/delete with acting thread, counts and running signal/acquire totals (`GOW14 sema ...`). The thread is not force-woken; the next log identifies the responsible signaller or proves none exists.

`AsyncFileQueueSetLock signal dropped current=1 max=1` (1574/1844): a max=1 binary semaphore used as a lock; a signal that would exceed max is refused whole with EINVAL, matching console/shadPS4 semantics, so the guest is signalling an already-unlocked lock and the return value is correct. The defect was logging every drop; v14 logs the first and every 256th with a running `dropped_total`.

Lua OOM (`goheroa00`, 2 MB, main.lua:5027) and 8 GB pressure (2241 ms in write-fault handlers, LMK reason=3) are unchanged by design in v14: heap size/alignment/GC timing are guest constants with no source hook, and texture-cache/fault-window settings are part of the controlled test. The dropped-signal log compression removes ~1.5k stderr writes per run from the paging path. Graphics, resolution, cache identity and signing are unchanged.
