from pathlib import Path
from xml.etree import ElementTree as ET
import subprocess, tempfile, unittest, re

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'android-launcher/app/src/main'
JAVA=APP/'java/ro/cobrabm/fexdroid'
def verify(extra=()):
    names=set()
    for path in (JAVA/'RuntimeFailure.java',JAVA/'GameActivity.java',APP/'java/com/gow3/android/data/PkgInstallManager.kt'):
        names.update(re.findall(r'R\.string\.(failure_\w+)',path.read_text()))
    pkg=(APP/'java/com/gow3/android/data/PkgInstallManager.kt').read_text()
    assert 'error(' not in pkg and 'showInstallError(' in pkg
    assert 'Game stopped (' not in (JAVA/'GameActivity.java').read_text()
    for locale in ('values','values-pt-rBR','values-es','values-zh-rCN'):
        entries=ET.parse(APP/'res'/locale/'strings.xml').findall('string')
        for name in names:
            assert len([e for e in entries if e.get('name')==name and e.text])==1,(locale,name)
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        (root/'R.java').write_text('package com.gow3.android; public class R {public static class string {'+
            ''.join(f'public static final int {k}={i};' for i,k in enumerate(sorted(names),1))+'}}')
        (root/'Check.java').write_text(r'''
import com.gow3.android.R;
import ro.cobrabm.fexdroid.RuntimeFailure;
import java.nio.file.*;
public class Check {
    static void test(int expected,int code,boolean offline,String... lines) {
        RuntimeFailure f=new RuntimeFailure();
        for (String line:lines) f.accept(line);
        assert f.message(code,offline)==expected;
    }
    public static void main(String[] args) throws Exception {
        test(R.string.failure_wad,134,false,"Runtime: open(/app0/optional.toc) -> not found",
            "Can't load R_System.wad !!!","STOP: guest raised debug exception","FORTIFY: mutex");
        test(R.string.failure_wad,87,false);
        test(R.string.failure_storage_wad,87,false,"GOW155 cannot read /app0/exec/wad/ORBIS_LE/R_System.wad errno=13.");
        test(R.string.failure_stopped,134,false,"Texture cache: memory pressure",
             "GOW2018: PRT guard retry 4/96","Runtime: open(/app0/optional.toc) -> not found");
        test(R.string.failure_update,1,false,"GOW2018 patch check failed: CUSA07408 '01.00' installed only. Install matching update 01.35");
        test(R.string.failure_europe,1,false,"GOW2018 patch check failed: CUSA07410 '01.00' installed only.");
        test(R.string.failure_lost,134,false,"GOW140 terminal submit result=-4 tick=9 known=4");
        test(R.string.failure_driver,4,false);
        test(R.string.failure_region,2,false,"Game update: Game and update are not the same title");
        test(R.string.failure_memory,134,false,"GOW140 terminal submit result=-2 tick=9 known=4");
        test(R.string.failure_stopped,137,false);
        test(R.string.failure_stopped,139,false,"Fault (signal 11)");
        test(R.string.failure_lua_heap,139,false,"Lua out of memory -- stack traceback:",
             "Fault (signal 11)", "VK_ERROR_OUT_OF_HOST_MEMORY");
        test(R.string.failure_lua_heap,139,false,
             "thunk.lua:1>Lua out of memory for WAD 'example'. Heap size is 2.00 MB.");
        test(R.string.failure_memory,139,false,"std::bad_alloc","Lua out of memory -- stack traceback:");
        test(R.string.failure_stopped,139,false,"LuaGC[policy=android cpu_ms=10.0]");
        test(R.string.failure_cache,5,true);
        RuntimeFailure cache=new RuntimeFailure();
        cache.accept("GOW_CACHE_ERROR phase=allocate bytes=537919488 errno=12 vk=0");
        assert cache.cacheDetail(true).contains("RAM") && cache.cacheDetail(true).contains("537919488");
        cache.accept("GOW_CACHE_ERROR phase=write bytes=12 errno=28 vk=0");
        assert cache.cacheDetail(true).contains("Armazenamento cheio");
        cache.accept("GOW_CACHE_ERROR phase=read bytes=12 errno=0 vk=-4");
        assert cache.cacheDetail(true).contains("GPU");
        cache.accept("GOW_CACHE_SAVED bytes=12");
        assert cache.cacheDetail(true).isEmpty();
        test(R.string.failure_recovery,78,true);
        assert RuntimeFailure.install("ENOSPC")==R.string.failure_space;
        assert RuntimeFailure.install("Permission denied")==R.string.failure_access;
        for (String path:args) {
            RuntimeFailure f=new RuntimeFailure();
            try (var lines=Files.lines(Path.of(path))) { lines.forEach(f::accept); }
            int id=f.message(-1,false);
            for (var field:R.string.class.getFields())
                if (field.getInt(null)==id) System.out.println(field.getName());
        }
    }
}''')
        subprocess.run(['java','-m','jdk.compiler/com.sun.tools.javac.Main','-d',tmp,root/'R.java',
                        JAVA/'RuntimeFailure.java',root/'Check.java'],check=True)
        subprocess.run(['java','-ea','-cp',tmp,'Check',*extra],check=True)

class Messages(unittest.TestCase):
    def test_diagnostics(self):
        verify()
