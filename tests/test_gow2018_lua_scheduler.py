"""Exercise the Android scheduler policy without changing the host CPU mask."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class LuaScheduling(unittest.TestCase):
    def test_launch_setting(self):
        script = (ROOT / "tools/android/bionic/run-bionic.sh").read_text()
        policy = script[script.index("unset GOW2018_LUA_GC_ANDROID"):script.index("# Idle upload reclamation")]
        for action, value, expected in (("game", "", "0"), ("game", "1", "1"),
                                        ("game", "yes", "0"), ("precompile", "1", "0"),
                                        ("vulkan", "1", "0")):
            run = subprocess.run(["sh", "-eu", "-c", """
                action=$1
                GOW2018_LUA_GC_ANDROID=1
                setting() { test "$1" = gow2018_lua_gc_android && echo "$value"; }
                value=$2
            """ + policy + 'echo "${GOW2018_LUA_GC_ANDROID:-0}"', "sh", action, value],
                check=True, capture_output=True, text=True)
            self.assertEqual(run.stdout.splitlines()[-1], expected)

    def test_only_lua_scheduler_may_keep_a_mixed_mask(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "lua-schedule"
            subprocess.run(["g++", "-std=c++20", "-pthread", "-Wall", "-Wextra", "-Werror",
                            "-I", ROOT, "-x", "c++", "-", "-o", exe], text=True, check=True,
                           input=r"""
#include <cassert>
#include <sched.h>
static cpu_set_t mask;
static int writes;
int get_mask(int, size_t, cpu_set_t* result) { *result = mask; return 0; }
int set_mask(int, size_t, const cpu_set_t* value) { mask = *value; ++writes; return 0; }
#define __ANDROID__ 1
#define sched_getaffinity get_mask
#define sched_setaffinity set_mask
#include "gpu/shadps4/core/libraries/videoout/gow3_thread_trace.h"
int main(int argc, char** argv) {
    assert(argc == 3);
    using namespace Gow3Affinity;
    setenv("GOW3_AFFINITY_PROFILE", argv[1], 1);
    setenv("GOW2018_LUA_GC_ANDROID", argv[2], 1);
    const bool keep = std::string_view(argv[1]) == "5" && std::string_view(argv[2]) == "1";
    AuditRetry retry;
    auto audit = [&](const char* name, bool mixed) {
        writes = 0;
        CPU_ZERO(&mask);
        CPU_SET(7, &mask);
        if (mixed) CPU_SET(4, &mask);
        Audit(42, name, 4, true, retry);
    };
    for (auto name : {"LuaGCSchedulerT", "LuaGCSchedulerThread"}) {
        audit(name, true);
        assert(writes == !keep);
        if (keep) assert(CPU_COUNT(&mask) == 2 && CPU_ISSET(4,&mask) && CPU_ISSET(7,&mask));
        else assert(CPU_COUNT(&mask) == 6 && !CPU_ISSET(7,&mask));
        audit(name, false);
        assert(writes == 1 && CPU_COUNT(&mask) == 6);
    }
    audit("LuaGCSchedulerX", true);
    assert(writes == 1 && CPU_COUNT(&mask) == 6);
    Registry().workers[42] = Worker::GpuComm;
    audit("LuaGCSchedulerT", true);
    assert(writes == 1 && CPU_COUNT(&mask) == 1 && CPU_ISSET(6, &mask));
}
""")
            for profile, enabled in (("5", "0"), ("5", "1"), ("4", "1"), ("5", "yes")):
                subprocess.run([exe, profile, enabled], check=True, capture_output=True)


class LuaTraceV12(unittest.TestCase):
    def test_parse_task_stat_state_and_major_faults(self):
        exe_src = r"""
#include <cassert>
#include <string>
#include "gpu/shadps4/core/libraries/videoout/gow3_thread_trace.h"
int main() {
    using namespace Libraries::VideoOut::Gow3ThreadTrace;
    // comm, then fields 3..: state ppid pgrp session tty tpgid flags
    // minflt cminflt majflt cmajflt utime stime ... processor at field 39.
    std::string line = "4242 (LuaGCSchedulerT) S 1 1 1 0 -1 0 100 0 37 0 12 3";
    for (int i = 0; i < 23; ++i) line += " 0";
    line += " 5";
    ParsedTaskStat out;
    assert(ParseTaskStat(line, out));
    assert(out.name == "LuaGCSchedulerT");
    assert(out.state == 'S');
    assert(out.major_faults == 37);
    assert(out.cpu_ticks == 15);
    assert(out.processor == 5);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "trace-parse"
            subprocess.run(["g++", "-std=c++20", "-pthread", "-Wall", "-Wextra", "-Werror",
                            "-I", ROOT, "-x", "c++", "-", "-o", exe], text=True, check=True,
                           input=exe_src)
            subprocess.run([exe], check=True, capture_output=True)

    def test_zero_tick_lua_row_and_telemetry_fields(self):
        header = (ROOT / "gpu/shadps4/core/libraries/videoout/gow3_thread_trace.h").read_text()
        # Zero-tick LuaGC rows must survive Report() (v11 omission root cause).
        self.assertIn("const bool always = Gow3Affinity::LuaScheduler(task.name);", header)
        self.assertIn("if (ticks || always)", header)
        for field in ("affinity=%s", "total_cpu_ms=", "active_samples=", "majflt=",
                      "cpuTempC=", "batteryTempC=", "majorDelta=", "mallopt(M_PURGE, 0)"):
            self.assertIn(field, header)
        driver = (ROOT / "gpu/shadps4/core/libraries/videoout/driver.cpp").read_text()
        self.assertIn("GOW2018 telemetry fps=", driver)
        script = (ROOT / "tools/android/bionic/run-bionic.sh").read_text()
        self.assertIn("GOW3_STAGING_KEEP_MB", script)


class V13(unittest.TestCase):
    def test_wait_tracing_and_fixes(self):
        mutex = (ROOT / "src/runtime_mutex.c").read_text()
        for s in ('runtime_wait_enter("cond_wait"', 'runtime_wait_signal("cond_signal"',
                  "ensure_mutex(mutex)", "(GuestCond *)(uintptr_t)2"):
            self.assertIn(s, mutex)
        sema = (ROOT / "src/runtime_sema.c").read_text()
        self.assertIn("GOW14 sema signal dropped", sema)
        self.assertIn('runtime_wait_enter("sema_wait"', sema)
        thread = (ROOT / "src/runtime_thread.c").read_text()
        self.assertIn("GOW13 LuaGC wait-enter", thread)
        self.assertIn("GOW13 LuaGC signal", thread)
        header = (ROOT / "gpu/shadps4/core/libraries/videoout/gow3_thread_trace.h").read_text()
        for s in ("wchan=%s", '"bms"', "zone < 256", "raw > 100 ? raw / 10.0"):
            self.assertIn(s, header)
        script = (ROOT / "tools/android/bionic/run-bionic.sh").read_text()
        self.assertIn("GOW3_STAGING_KEEP_MB", script)
        # Resolution no longer partitions the pipeline cache root.
        self.assertNotIn('"${selection:-720p}" "${resolution:-720p}"', script)
        ser = (ROOT / "gpu/shadps4/video_core/renderer_vulkan/vk_pipeline_serialization.cpp").read_text()
        self.assertIn("GOW13 precompile checkpoint", ser)


class V14(unittest.TestCase):
    def test_sema_identity_tracing_and_drop_summary(self):
        sema = (ROOT / "src/runtime_sema.c").read_text()
        for s in ("GOW14 sema signal id=", "GOW14 sema acquire id=",
                  "GOW14 sema cancel id=", "GOW14 sema delete id=",
                  "dropped_total=", "s->dropped%256==0",
                  "name=%s creator=%s", "last_signaller"):
            self.assertIn(s, sema)
        # Dropped-signal semantics stay console-correct: refused whole.
        self.assertIn("count>s->maximum-s->count", sema)
