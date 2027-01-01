package ro.cobrabm.fexdroid;

import com.gow3.android.R;

/** One classifier per subprocess. Keep the first specific failure, never full log lines. */
public final class RuntimeFailure {
    private int cause;
    private String phase;
    private long bytes, error, vk;

    public String cacheDetail(boolean pt) {
        if (phase == null) return "";
        String reason;
        if (error == 12 || vk == -1) reason = pt ? "Memória RAM insuficiente" : "Out of host memory";
        else if (vk == -2) reason = pt ? "Memória da GPU insuficiente" : "Out of device memory";
        else if (vk == -4) reason = pt ? "O driver perdeu acesso à GPU" : "GPU device lost";
        else if (error == 28 || error == 122) reason = pt ? "Armazenamento cheio" : "Out of storage";
        else if (error == 13 || error == 1 || error == 30) reason = pt ? "Sem permissão de escrita" : "Write access denied";
        else if (error == 27 || error == 75) reason = pt ? "Tamanho incompatível com o sistema" : "File size unsupported by system";
        else if (vk == 5) reason = pt ? "O driver só devolveu dados incompletos" : "Driver returned incomplete data";
        else if (vk != 0) reason = pt ? "Erro do driver Vulkan" : "Vulkan driver error";
        else if ("unavailable".equals(phase)) reason = pt ? "Cache Vulkan indisponível" : "Vulkan cache unavailable";
        else if ("publish".equals(phase) && error == 0) reason = pt ? "A validação final do cache não passou" : "Final cache validation failed";
        else if (error != 0) reason = pt ? "Erro de acesso ao arquivo" : "File access error";
        else reason = pt ? "Dados do cache inválidos" : "Invalid cache data";
        return reason + " · " + phase + (bytes > 0 ? " · " + bytes + " bytes" : "")
                + (error != 0 ? " · errno=" + error : "") + (vk != 0 ? " · VkResult=" + vk : "");
    }

    private boolean systemWadMissing;

    public void accept(String line) {
        if (line == null) return;
        if (line.startsWith("GOW_CACHE_SAVED ")) phase = null;
        if (line.startsWith("GOW_CACHE_ERROR ")) {
            java.util.regex.Matcher m = java.util.regex.Pattern.compile(
                "GOW_CACHE_ERROR phase=([a-z-]+) bytes=([0-9]+) errno=([0-9]+) vk=(-?[0-9]+)").matcher(line);
            if (m.find()) {
                try {
                    bytes = Long.parseLong(m.group(2));
                    error = Long.parseLong(m.group(3));
                    vk = Long.parseLong(m.group(4));
                    phase = m.group(1);
                } catch (NumberFormatException ignored) { phase = null; }
            }
            return;
        }
        if (cause != 0) return;
        // Normal probes can miss optional files and the PRT reservation can retry.
        if (line.startsWith("Runtime: open(")) {
            if (line.contains("/R_System.wad) -> not found")) systemWadMissing = true;
            return;
        }
        if (line.startsWith("GOW79 ") || line.startsWith("GOW59") || line.startsWith("GOW141 ")) return;
        // A Lua traceback can end on the same line as the WAD diagnostic.
        // This is a guest script heap, independent of host / Vulkan allocation failures.
        if (line.startsWith("Lua out of memory -- stack traceback:") ||
                (line.contains("Lua out of memory for WAD '") && line.contains("Heap size is "))) {
            cause = R.string.failure_lua_heap;
        } else if (line.startsWith("Can't load R_System.wad") || line.startsWith("GOW155 cannot read ")) {
            cause = line.contains(" errno=13.") || line.contains(" errno=1.")
                    ? R.string.failure_storage_wad : R.string.failure_wad;
        } else if (line.startsWith("GOW2018 patch check failed:")) {
            if (line.contains("installed only.")) {
                cause = line.contains("CUSA07410") ? R.string.failure_europe : R.string.failure_update;
            } else if (line.contains("TITLE_ID")) cause = R.string.failure_base;
            else cause = R.string.failure_patch;
        } else if (line.startsWith("Game missing:")) cause = R.string.failure_base;
        else if (line.startsWith("Game update:") || line.startsWith("Update missing:"))
            cause = line.contains("not the same title") ? R.string.failure_region : R.string.failure_overlay;
        else if (line.contains("No space left on device") || line.contains("ENOSPC")) cause = R.string.failure_space;
        else if (line.contains("VK_ERROR_OUT_OF_DEVICE_MEMORY") || line.contains("VK_ERROR_OUT_OF_HOST_MEMORY")
                || line.contains("Cannot allocate memory") || line.contains("std::bad_alloc")
                || (line.startsWith("GOW140 terminal ") && (line.contains(" result=-1 ") || line.contains(" result=-2 "))))
            cause = R.string.failure_memory;
        else if (line.contains("VK_ERROR_DEVICE_LOST") || line.contains("ErrorDeviceLost")
                || (line.startsWith("GOW140 terminal ") && line.contains(" result=-4 ")))
            cause = R.string.failure_lost;
        else if (line.startsWith("Invalid Bionic driver") || line.startsWith("Invalid custom driver")
                || line.startsWith("Selected custom driver is missing") || line.startsWith("Bundled Turnip God of War failed")
                || (line.startsWith("Bundled ") && line.contains(" driver is missing"))
                || line.startsWith("Bionic Vulkan driver initialization failed")) cause = R.string.failure_driver;
        else if (line.startsWith("Missing graphics runtime") || line.contains("CANNOT LINK EXECUTABLE"))
            cause = R.string.failure_runtime;
        else if (line.startsWith("GOW2018: PRT guard unavailable after")) cause = R.string.failure_layout;
    }

    public int message(int code, boolean offline) {
        if (cause != 0) return cause;
        if (code == 87 || systemWadMissing) return R.string.failure_wad;
        if (code == 4) return R.string.failure_driver;
        if (code == 86) return R.string.failure_layout;
        if (offline && code == 78) return R.string.failure_recovery;
        return offline ? R.string.failure_cache : R.string.failure_stopped;
    }

    public static int install(String details) {
        if (details.contains("No space left on device") || details.contains("ENOSPC"))
            return R.string.failure_space;
        if (details.contains("Permission denied") || details.contains("EACCES")
                || details.contains("Read-only file system")) return R.string.failure_access;
        return R.string.failure_pkg;
    }
}
