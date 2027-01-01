import os, subprocess, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
VK=ROOT/'gpu/shadps4/video_core/renderer_vulkan'
class R106(unittest.TestCase):
    def test_cache_matrix(self):
        script=(ROOT/'tools/android/bionic/run-bionic.sh').read_text()
        block=script[script.index('# R106: all persistent'):script.index('export GOW3_PRESENT_SOCKET')]
        with tempfile.TemporaryDirectory() as tmp:
            so=Path(tmp)/'driver.so'
            so.write_bytes(b'first')
            def run(mode,driver='custom',action='game',level='0'):
                env=dict(os.environ,files=tmp,selection=mode,resolution=mode,turnip=driver,
                         GOW3_VULKAN_DRIVER=str(so),action=action,level=level)
                return subprocess.check_output(['sh','-eu','-c','getprop(){ echo build; }\n'+block+
                    '\necho "$GOW3_GPU_USER_DIR|$MESA_SHADER_CACHE_DIR"'],env=env,text=True).splitlines()[-1]
            cases=['540p','720p','1080p','fsr720q','fsr720b','fsr720e','fsr720p','fsr1080q','fsr1080p']
            # v13: pipelines are resolution independent (dynamic viewport/
            # scissor), so selection/resolution/output no longer partition
            # the cache root; only driver identity (incl. the viewport129
            # shader variant at <=540p) and recovery level do. Same driver
            # must share one key across resolutions so a resolution change
            # reuses the cache instead of recompiling from cold.
            keys=set()
            for driver in ['system','custom','gen8','adreno7xx']:
                shared=None
                for mode in cases:
                    key=run(mode,driver)
                    self.assertEqual(key,run(mode,driver,'precompile'))
                    if mode=='540p':
                        self.assertNotIn(key,keys)
                        keys.add(key)
                    elif shared is None:
                        shared=key
                        self.assertNotIn(key,keys)
                        keys.add(key)
                    else:
                        self.assertEqual(key,shared)
            self.assertNotIn(run('720p',level='1'),keys)
            so.write_bytes(b'second')
            self.assertNotIn(run('720p'),keys)
    def test_capture_order(self):
        fsr=(VK/'gow2018_fsr.inc').read_text()
        self.assertLess(fsr.index('eTransferSrcOptimal'),fsr.index('Capture106::Save'))
        self.assertLess(fsr.index('Capture106::Save'),fsr.index('cmd.blitImage(output'))
        present=(VK/'vk_presenter.cpp').read_text()
        self.assertLess(present.index('pp_pass.Render'),present.index('Capture106::Save'))
        header=(VK/'gow106_capture.h').read_text()
        self.assertLess(header.index('DeferPriorityOperation'),header.index('vmaInvalidateAllocation'))
        self.assertLess(header.index('std::fclose'),header.index('std::rename'))
        self.assertIn('VkDeviceSize(w)*h*bpp',header)
        self.assertIn('eR16G16B16A16Sfloat: bpp=8',header)
    def test_sparse_order(self):
        s=(VK.parent/'buffer_cache/buffer_cache.cpp').read_text().split('void BufferCache::SubmitPendingArenaBinds')[1]
        self.assertLess(s.index('pWaitSemaphoreValues = &info.prior_draw_tick'),s.index('.bindSparse('))
        self.assertLess(s.index('.bindSparse('),s.index('info.AddWait('))
