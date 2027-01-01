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
