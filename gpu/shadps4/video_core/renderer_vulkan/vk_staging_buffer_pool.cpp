// SPDX-FileCopyrightText: Copyright 2026 shadPS4 Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "gow3_toggles.h"
#include "gow116_memory.h"
#include <cstdio>
#include <algorithm>
#include <bit>
#include <cstdlib>
#include <cstring>
#include <chrono>

#include "common/alignment.h"
#include "common/assert.h"
#include "common/types.h"
#include "core/devtools/widget/gpu_memory.h"
#include "video_core/renderer_vulkan/vk_instance.h"
#include "video_core/renderer_vulkan/vk_scheduler.h"
#include "video_core/renderer_vulkan/vk_staging_buffer_pool.h"

namespace Vulkan {

using VideoCore::MemoryType;

namespace {

// gow3: staging memory is populated (allocated and cleared) by the kernel on first CPU access,
// ~2 ms per 16 MiB block. Pre-touch only two on smaller devices, then grow on demand.
constexpr u64 RING_IDLE_FRAMES = 3000;
constexpr u64 LARGE_IDLE_FRAMES = 3000;
const u64 PREWARM_BLOCKS = Gow197::Compact() ? 2 : 8;
constexpr u64 LARGE_MIN_GRANULARITY = 64_KB;
constexpr u64 BLOCK_SIZE = 16_MB;

u64 RoundAllocationSize(u64 size) {
    const u64 step = std::max(std::bit_floor(size) / 4, LARGE_MIN_GRANULARITY);
    // Keep large buffers close to requested size. A 65 MiB transfer
    // previously occupied an 80 MiB allocation, even on the 8/12 GiB profiles.
    return Common::AlignUp(size, Gow197::Compact() ? std::min<u64>(step,1_MB) : step);
}

} // Anonymous namespace

StagingBufferPool::StagingBufferPool(const Instance& instance_, Scheduler& scheduler_)
    : instance{instance_}, scheduler{scheduler_} {
    const char* env = std::getenv("GOW3_STAGING_KEEP_MB");
    keep_blocks = (env ? std::strtoull(env, nullptr, 10) : 512) * 1_MB / BLOCK_SIZE;
    Ring& ring = rings[u32(MemoryType::HostUncached)];
    for (u64 i = 0; i < PREWARM_BLOCKS; ++i) {
        auto& block = ring.blocks.emplace_back(Block{
            .buffer = std::make_unique<VideoCore::StreamBuffer>(
                instance, scheduler, MemoryType::HostUncached, BLOCK_SIZE),
            .last_used_frame = frame,
        });
        if (!block.buffer->mapped_data.empty()) {
            std::memset(block.buffer->mapped_data.data(), 0, block.buffer->mapped_data.size());
        }
    }
}

StagingBufferPool::~StagingBufferPool() = default;

StagingBufferRef StagingBufferPool::Request(u64 size, MemoryType type, u64 alignment,
                                            bool deferred) {
    Ring& ring = rings[u32(type)];
    if (deferred || size > BLOCK_SIZE) {
        return RequestLarge(size, type, deferred);
    }
    return RequestFromRing(ring, size, alignment, type);
}

StagingBufferRef StagingBufferPool::RequestFromRing(Ring& ring, u64 size, u64 alignment,
                                                    MemoryType type) {
    Block* best{};
    u64 best_offset{};
    for (size_t i = 0; i < ring.blocks.size(); ++i) {
        const size_t index = (ring.current + i) % ring.blocks.size();
        Block* block = &ring.blocks[index];
        if (const auto offset = block->buffer->Reserve(size, alignment, false)) {
            ring.current = index;
            best = block;
            best_offset = *offset;
            break;
        }
    }

    if (!best) {
        best = &ring.blocks.emplace_back(Block{
            .buffer =
                std::make_unique<VideoCore::StreamBuffer>(instance, scheduler, type, BLOCK_SIZE),
            .last_used_frame = frame,
        });
        ring.current = ring.blocks.size() - 1;
        best_offset = *best->buffer->Reserve(size, alignment, false);
    }

    auto& buffer = *best->buffer;
    best->last_used_frame = frame;

    StagingBufferRef ref{
        .buffer = &buffer,
        .offset = best_offset,
        .size = size,
        .type = type,
    };
    if (!buffer.mapped_data.empty()) {
        ref.mapped = buffer.mapped_data.data() + best_offset;
    }
    return ref;
}

StagingBufferRef StagingBufferPool::RequestLarge(u64 size, MemoryType type, bool deferred) {
    auto& cache = large_caches[u32(type)];
    const u64 max_size = std::max(size + size / 4, RoundAllocationSize(size));

    LargeBuffer* best{};
    for (LargeBuffer& entry : cache) {
        const u64 entry_size = entry.buffer->SizeBytes();
        if (entry.held || entry_size < size || entry_size > max_size ||
            !scheduler.IsFree(entry.tick)) {
            continue;
        }
        if (!best || entry_size < best->buffer->SizeBytes()) {
            best = &entry;
        }
    }

    if (!best) {
        best = &cache.emplace_back(LargeBuffer{
            .buffer = std::make_unique<VideoCore::Buffer>(instance, 0, RoundAllocationSize(size),
                                                          type, "StagingBufferPool:Dedicated"),
            .tick = 0,
            .last_used_frame = frame,
            .held = false,
        });
    }

    best->tick = scheduler.CurrentTick();
    best->last_used_frame = frame;
    best->held = deferred;

    VideoCore::Buffer& buffer = *best->buffer;
    StagingBufferRef ref{
        .buffer = &buffer,
        .offset = 0,
        .size = size,
        .type = type,
    };
    if (!buffer.mapped_data.empty()) {
        ref.mapped = buffer.mapped_data.data();
    }
    return ref;
}

void StagingBufferPool::FreeDeferred(const StagingBufferRef& ref) {
    auto& cache = large_caches[u32(ref.type)];
    const auto it = std::ranges::find_if(
        cache, [&](const LargeBuffer& entry) { return entry.buffer.get() == ref.buffer; });
    ASSERT_MSG(it != cache.end() && it->held, "FreeDeferred on an allocation that is not held");
    it->held = false;
    it->tick = scheduler.CurrentTick();
    it->last_used_frame = frame;
}

StagingBufferRef StagingBufferPool::TextureScratch198(u64 size, u64 alignment) {
    const auto allocate=[&] { return Request(size,MemoryType::DeviceLocal,alignment); };
    static const bool enabled=!std::getenv("GOW198_NO_SCRATCH");
    if (!enabled || !Gow197::Compact()) return allocate();
    return scratch198.acquire(scheduler.CurrentTick(),size,alignment,allocate);
}

void StagingBufferPool::FinishTexture198(const VideoCore::Buffer* buffer,u64 offset) {
    scratch198.finish(scheduler.CurrentTick(),buffer,offset);
}

void StagingBufferPool::TickFrame() {
    ++frame;
    const bool trim = Gow118::enabled() && Gow118::trim.load(std::memory_order_relaxed);
    // Stop rotating through the entire high-water mark after a burst. Reserve
    // still tries every block without waiting before allocating another one.
    if (!trim || frame % 16 == 0) {
        for (Ring& ring : rings) {
            if (trim) ring.current = 0;
            TrimRing(ring, trim);
        }
        for (auto& cache : large_caches) {
            TrimLarge(cache, trim);
        }
    }
    // At low FPS a frame-only timeout can retain idle allocations for
    // minutes. Never add destruction to the normal maintenance frame.
    // Pack active uploads toward the start of the ring so the tail can age out.
    // Skip the normal trim passes and bound emergency work to two releases.
    scratch198.invalidate();
    if (Gow118::enabled()) {
        const auto now=std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count();
        if (u64(now)>=pressure197.next) {
            pressure197.update(Gow197::Sample(),now,frame);
            Gow197::lowRam.store(pressure197.active,std::memory_order_relaxed);
        }
        if (pressure197.active) {
            if (frame%4==0) for (auto& ring:rings) ring.current=0;
            if (pressure197.collectFrame(frame)) {
                const auto bytes=pressure197.trimFrame([&] {
                    return pressure197.reclaim(rings,large_caches,scheduler,
                        u32(MemoryType::HostUncached),keep_blocks,BLOCK_SIZE,frame,now);
                }, [] {
                    return std::chrono::duration_cast<std::chrono::microseconds>(
                        std::chrono::steady_clock::now().time_since_epoch()).count();
                });
                trimmed+=bytes;
                pressure197.released+=bytes;
            }
        }
        if (u64(now)>=pressure197.lastLog+5000) {
            pressure197.lastLog=now;
            std::fprintf(stderr,"GOW199 scratch requests=%llu reused=%llu avoidedRequestBytes=%llu minAvailKiB=%llu below1536=%llu samples=%llu\n",
                (unsigned long long)scratch198.requests,(unsigned long long)scratch198.reused,
                (unsigned long long)scratch198.saved,
                (unsigned long long)(pressure197.minimum>>10),
                (unsigned long long)pressure197.below,(unsigned long long)pressure197.samples);
            u64 blocks=0,large=0,held=0;
            for (const auto& ring:rings) blocks+=ring.blocks.size()*BLOCK_SIZE;
            for (const auto& cache:large_caches) for (const auto& e:cache) {
                large+=e.buffer->SizeBytes();
                if (e.held) held+=e.buffer->SizeBytes();
            }
            std::fprintf(stderr,"GOW197 availableMiB=%llu ringMiB=%llu largeMiB=%llu heldMiB=%llu releasedMiB=%llu\n",
                (unsigned long long)(pressure197.memory.available>>20),
                (unsigned long long)(blocks>>20),(unsigned long long)(large>>20),
                (unsigned long long)(held>>20),(unsigned long long)(pressure197.released>>20));
        }
    }
    static const bool wall155 = [] {
        const char* enabled = std::getenv("GOW155_STAGING");
        return enabled && enabled[0] == '1';
    }();
    if (wall155 && trim && frame % 4 == 2 && Gow118::trim.load(std::memory_order_relaxed)) {
        const auto now = std::chrono::steady_clock::now().time_since_epoch();
        TrimPressure155(std::chrono::duration_cast<std::chrono::seconds>(now).count());
    }
    if (trim && frame % 512 == 0) {
        u64 bytes = 0;
        for (const auto& ring : rings) bytes += ring.blocks.size() * BLOCK_SIZE;
        for (const auto& cache : large_caches)
            for (const auto& entry : cache) bytes += entry.buffer->SizeBytes();
        std::fprintf(stderr, "GOW118 staging MiB=%llu trimmed_MiB=%llu\n",
                     (unsigned long long)(bytes >> 20), (unsigned long long)(trimmed >> 20));
    }
    PublishStats();
}

void StagingBufferPool::TrimRing(Ring& ring, bool trim) {
    const bool upload = &ring == &rings[u32(MemoryType::HostUncached)];
    const auto floor = trim ? Gow118::floor_blocks(upload, keep_blocks) : keep_blocks;
    const auto idle = trim ? 480u : RING_IDLE_FRAMES;
    auto& blocks = ring.blocks;
    for (size_t i = blocks.size(); i-- > 0;) {
        const Block& block = blocks[i];
        if (blocks.size() <= floor || frame - block.last_used_frame < idle ||
            !scheduler.IsFree(block.buffer->LastTick())) {
            continue;
        }
        blocks.erase(blocks.begin() + i);
        if (i < ring.current) {
            --ring.current;
        } else if (i == ring.current) {
            ring.current = 0;
        }
        if (trim) {
            trimmed += BLOCK_SIZE;
            break; // bound destruction work per maintenance pass
        }
    }
    if (ring.current >= blocks.size()) {
        ring.current = 0;
    }
}

void StagingBufferPool::TrimLarge(std::vector<LargeBuffer>& cache, bool trim) {
    if (trim) {
        for (auto it = cache.begin(); it != cache.end(); ++it) {
            if (it->held || frame - it->last_used_frame < 720 || !scheduler.IsFree(it->tick))
                continue;
            trimmed += it->buffer->SizeBytes();
            cache.erase(it);
            break;
        }
        return;
    }
    std::erase_if(cache, [this](const LargeBuffer& entry) {
        return !entry.held && frame - entry.last_used_frame >= LARGE_IDLE_FRAMES &&
               scheduler.IsFree(entry.tick);
    });
}

void StagingBufferPool::TrimPressure155(u64 now) {
    auto& stamp = history155[now % history155.size()];
    if (!stamp.frame || stamp.seconds != now) stamp = {now,frame};
    u64 cutoff = 0;
    for (const auto& sample : history155) {
        if (sample.frame && now >= sample.seconds + 13 && frame >= sample.frame + 16)
            cutoff = std::max(cutoff,sample.frame);
    }
    if (!cutoff) return;
    u64 bytes = 0;
    for (const auto& ring : rings) bytes += ring.blocks.size() * BLOCK_SIZE;
    for (const auto& cache : large_caches)
        for (const auto& entry : cache) bytes += entry.buffer->SizeBytes();
    if (bytes < (256ull << 20)) return; // v13: 1 GiB floor never engaged on 8 GB

    // Retire at most one completed allocation. Recheck the live tick and
    // preserve all deferred readbacks, upload floors and active ring heads.
    const auto note = [&](u64 size) {
        trimmed += size;
        const u64 prior = early_bytes155;
        early_bytes155 += size;
        if (!prior || (prior >> 28) != (early_bytes155 >> 28))
            std::fprintf(stderr,"GOW155 staging releasedMiB=%llu remainingMiB=%llu\n",
                (unsigned long long)(early_bytes155 >> 20),
                (unsigned long long)((bytes-size) >> 20));
    };
    for (auto& cache : large_caches) {
        for (auto it=cache.begin(); it!=cache.end(); ++it) {
            if (it->held || it->last_used_frame >= cutoff || !scheduler.IsFree(it->tick)) continue;
            note(it->buffer->SizeBytes());
            cache.erase(it);
            return;
        }
    }
    for (auto& ring : rings) {
        const bool upload = &ring == &rings[u32(MemoryType::HostUncached)];
        if (ring.blocks.size() <= Gow118::floor_blocks(upload,keep_blocks)) continue;
        for (size_t i=ring.blocks.size(); i-- > 0;) {
            const auto& block = ring.blocks[i];
            if (i == ring.current || block.last_used_frame >= cutoff ||
                !scheduler.IsFree(block.buffer->LastTick())) continue;
            ring.blocks.erase(ring.blocks.begin()+i);
            if (i < ring.current) --ring.current;
            note(BLOCK_SIZE);
            return;
        }
    }
}

void StagingBufferPool::PublishStats() const {
    using namespace Core::Devtools::Widget;
    if (!GpuMemoryViewer::IsEnabled()) {
        return;
    }
    static constexpr std::array<const char*, NUM_TYPES> names = {"DeviceLocal", "HostUncached",
                                                                 "HostCached"};
    GpuMemoryGroup group{.name = "Staging"};
    for (size_t i = 0; i < NUM_TYPES; ++i) {
        u64 bytes = 0;
        for (const Block& block : rings[i].blocks) {
            bytes += block.buffer->SizeBytes();
        }
        for (const LargeBuffer& entry : large_caches[i]) {
            bytes += entry.buffer->SizeBytes();
        }
        if (bytes != 0) {
            group.rows.push_back({.name = names[i], .bytes = bytes});
        }
    }
    GpuMemoryViewer::Publish(std::move(group));
}

} // namespace Vulkan
