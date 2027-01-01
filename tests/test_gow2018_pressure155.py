from pathlib import Path
import tempfile,subprocess,unittest

ROOT=Path(__file__).resolve().parents[1]
VK=ROOT/'gpu/shadps4/video_core/renderer_vulkan'

def run(source,extra=()):
    with tempfile.TemporaryDirectory() as tmp:
        exe=Path(tmp)/'test'
        subprocess.run(['g++','-std=c++20','-Wall','-Wextra','-Werror','-pthread',
                        '-I',VK,'-I',ROOT,'-O2','-x','c++','-','-o',exe],
                       input=source,text=True,check=True)
        subprocess.run([exe,*extra],check=True)

class Pressure(unittest.TestCase):
    def test_submission_cpu_temporarily_unavailable(self):
        run(r"""
#include <sched.h>
#include <cassert>
#include <cerrno>
static cpu_set_t mask;
static int error=EINVAL, expected;
static unsigned attempts;
int read_mask(int,size_t,cpu_set_t* result) { *result=mask; return 0; }
int set_mask(int,size_t,const cpu_set_t* request) {
    ++attempts;
    if(expected>=0) assert(CPU_COUNT(request)==1 && CPU_ISSET(expected,request));
    else {
        assert(CPU_COUNT(request)==6);
        for(int i=0;i<6;++i) assert(CPU_ISSET(i,request));
    }
    if(error) {errno=error; return -1;}
    mask=*request;
    return 0;
}
#define __ANDROID__ 1
#define sched_getaffinity read_mask
#define sched_setaffinity set_mask
#include "gow3_affinity.h"
int main() {
    setenv("GOW3_AFFINITY_PROFILE","5",1);
    using namespace Gow3Affinity;
    for (Worker worker : {Worker::GpuComm,Worker::DrawRec}) {
        Registry().workers[42]=worker;
        const int cpu=worker==Worker::DrawRec?7:6;
        expected=cpu;
        auto audit=[&](AuditRetry& retry){Audit(42,WorkerName(worker),1,true,retry);};
        AuditRetry retry;
        CPU_ZERO(&mask);
        CPU_SET(cpu,&mask);
        attempts=0;
        audit(retry);
        assert(!attempts);
        CPU_ZERO(&mask);
        CPU_SET(0,&mask);
        CPU_SET(1,&mask);
        error=EINVAL;
        audit(retry);
        assert(attempts==1 && retry.skip==3 && CPU_COUNT(&mask)==2);
        error=0;
        for(int i=0;i<4;++i) audit(retry);
        assert(attempts==2 && CPU_ISSET(cpu,&mask) && !retry.failures);
        CPU_ZERO(&mask);
        CPU_SET(1,&mask);
        error=EINVAL;
        attempts=0;
        for (int i=0;i<40;++i) audit(retry);
        assert(attempts==4 && CPU_ISSET(1,&mask));
        CPU_ZERO(&mask);
        CPU_SET(cpu,&mask);
        for (int i=0;i<32;++i) audit(retry);
        assert(attempts==4 && !retry.failures);
        CPU_SET(1,&mask);
        error=EPERM;
        audit(retry);
        assert(retry.skip==3);
    }
    error=0;
    expected=-1;
    Registry().workers[43]=Worker::VkRecorder;
    for(int tid:{43,44}) {
        CPU_ZERO(&mask);
        CPU_SET(7,&mask);
        AuditRetry retry;
        Audit(tid,"helper",7,true,retry);
        assert(CPU_COUNT(&mask)==6 && !CPU_ISSET(6,&mask) && !CPU_ISSET(7,&mask));
    }
}
""")

    def test_ignored_mask(self):
        run(r'''
#include <sched.h>
#include <cassert>
#include <cstdio>
static bool ignored=true;
static unsigned attempts=0;
static cpu_set_t mask;
int read_mask(int,size_t,cpu_set_t* set) { *set=mask;return 0; }
int set_mask(int,size_t,const cpu_set_t* set) {
    ++attempts;
    if (!ignored) mask=*set;
    return 0;
}
#define __ANDROID__ 1
#define sched_getaffinity read_mask
#define sched_setaffinity set_mask
#include "gpu/shadps4/core/libraries/videoout/gow3_thread_trace.h"
int main(){
    setenv("GOW3_AFFINITY_PROFILE","1",1);
    using namespace Gow3Affinity;
    for(int i=0;i<8;i++) CPU_SET(i,&mask);
    AuditRetry retry;
    Registry().workers[42]=Worker::GpuComm;
    for(int i=0;i<1296;i++) Audit(42,"worker",7,true,retry);
    assert(attempts>30 && attempts<=44);
    printf("attempts=%u\n",attempts);
    ignored=false;
    for(int i=0;i<32;i++) Audit(42,"worker",7,true,retry);
    assert(!retry.failures && CPU_COUNT(&mask)==1 && CPU_ISSET(6,&mask));
    CPU_SET(4,&mask);
    Audit(42,"worker",4,true,retry);
    assert(CPU_COUNT(&mask)==1 && CPU_ISSET(6,&mask));
}
''')

    def test_reclaim(self):
        cpp=(VK/'vk_staging_buffer_pool.cpp').read_text()
        start=cpp.index('void StagingBufferPool::TrimPressure155(')
        method=cpp[start:cpp.index('void StagingBufferPool::PublishStats()',start)]
        run(r'''
#include "gow116_memory.h"
#include <algorithm>
#include <array>
#include <cassert>
#include <cstdio>
#include <vector>
using u64=unsigned long long;
using u32=unsigned;
enum class MemoryType { HostUncached };
constexpr u64 BLOCK_SIZE=16ull<<20;
struct StagingBufferPool {
    struct Buffer {u64 tick=0;u64 LastTick()const{return tick;}
        u64 SizeBytes()const{return 32ull<<20;}};
    struct Block {Buffer* buffer;u64 last_used_frame;};
    struct Ring {std::vector<Block> blocks;size_t current=0;};
    struct Large {Buffer* buffer;u64 tick,last_used_frame;bool held;};
    std::array<Ring,3> rings{};
    std::array<std::vector<Large>,3> large_caches{};
    u64 frame=0,trimmed=0,early_bytes155=0,keep_blocks=16;
    struct Stamp155 {u64 seconds{},frame{};};
    std::array<Stamp155,16> history155{};
    struct {bool IsFree(u64 tick){return tick<10;}} scheduler;
    void TrimPressure155(u64);
};
''' + method + r'''
int main(){
    using Pool=StagingBufferPool;
    Pool::Buffer ready{1},busy{50};
    Pool x;
    auto& ring=x.rings[0];
    ring.blocks.assign(14,{&ready,0});
    ring.current=13;
    ring.blocks[1].buffer=&busy;
    auto& cache=x.large_caches[0];
    cache.assign(45,{&ready,1,0,true});
    cache.push_back({&ready,12,0,false});
    cache.push_back({&ready,2,500,false});
    cache.push_back({&ready,2,0,false});
    x.frame=2;x.TrimPressure155(1);
    x.frame=18;x.TrimPressure155(13);
    assert(!x.trimmed);
    x.frame=22;x.TrimPressure155(14);
    assert(x.trimmed==32ull<<20 && cache.size()==47 && ring.blocks.size()==14);
    for(int k=0;k<4;k++){x.frame+=4;x.TrimPressure155(15+k);}
    assert(cache.size()==47 && ring.blocks.size()==12 && ring.current==11);
    assert(ring.blocks[1].buffer==&busy);
    assert(x.trimmed==64ull<<20);
    // v13: trim floor lowered 1 GiB -> 256 MiB (the 1 GiB floor never
    // engaged on the 8 GB profile). Below 256 MiB still no trim; a
    // 512 MiB pool that the old floor ignored must now retire.
    Pool small;
    small.large_caches[0].assign(7,{&ready,1,0,false});
    small.frame=2;small.TrimPressure155(1);
    small.frame=22;small.TrimPressure155(14);
    assert(!small.trimmed);
    Pool mid;
    mid.large_caches[0].assign(16,{&ready,1,0,false});
    mid.frame=2;mid.TrimPressure155(1);
    mid.frame=22;mid.TrimPressure155(14);
    assert(mid.trimmed==32ull<<20);
    Pool stream;
    stream.large_caches[0].assign(58,{&ready,1,0,false});
    for (int f=2;f<=120;f+=4) {
        stream.frame=f;
        stream.TrimPressure155(f/2);
    }
    printf("retired_in_120_frames_mib=%llu\n",stream.trimmed>>20);
}
''')
