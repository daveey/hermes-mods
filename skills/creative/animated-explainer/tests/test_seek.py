"""Real browser capture contract; optional Playwright needed for headless proof."""
import tempfile
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

SKILL = Path(__file__).resolve().parents[1]
JS = r"""
const EXPLAINER = {title:'Capture proof', scenes:[
 {title:'One', kick:'First', svg:()=>'<circle id="dot" class="pulse" cx="100" cy="100" r="25"/>',
  enter(ctx) {ctx.every(()=>{ctx.$('dot').setAttribute('fill',ctx.clock()>=2?'blue':'red');},100);},
  render(t,ctx) {ctx.$('dot').setAttribute('cx',100+t*20);}},
 {title:'Two', kick:'Second', svg:()=>'<rect width="200" height="150" fill="green"/>'}
]};
"""


@unittest.skipIf(sync_playwright is None, 'install playwright + Chromium for real capture qualification')
class SeekCapture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        try:
            # LCD glyph fringes can retain pixels from replaced text in Chromium.
            # Partial raster reuse can also retain fractional progress-edge pixels.
            # Fresh grayscale rasterization is part of the byte-exact capture setup.
            cls.browser = cls.pw.chromium.launch(
                headless=True, args=['--no-sandbox', '--disable-lcd-text',
                                     '--disable-partial-raster'])
        except Exception:
            cls.pw.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'proof.html'
        html = (SKILL / 'templates/shell.html').read_text()
        values = {'__TITLE__':'Proof','__UI_LANG__':'en','__CSS__':
                  '@keyframes pulse{from{opacity:.2}to{opacity:1}} .pulse{animation:pulse 4s linear infinite}',
                  '__EXPLAINER__':JS,'__NARR__':'["One sentence. Second sentence.","Another scene."]',
                  '__AUDIO__':'[]','__DUR__':'[4,3]','__DEFS__':''}
        for key, value in values.items():
            html = html.replace(key, value)
        self.path.write_text(html)
        self.page = self.browser.new_page(viewport={'width':1440,'height':900})
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on('pageerror', lambda e:self.errors.append(str(e)))

    def test_exact_time_pixels_reverse_seek_and_no_wall_clock(self):
        self.page.goto(self.path.as_uri()+'?render')
        self.assertAlmostEqual(self.page.evaluate('window.DURATION'),9.4)
        self.page.evaluate('window.seek(2.5)')
        self.assertEqual(self.page.locator('#scene #dot').get_attribute('cx'),'150')
        self.assertEqual(self.page.locator('#scene #dot').get_attribute('fill'),'blue')
        first = self.page.screenshot()
        self.page.wait_for_timeout(250)
        self.assertEqual(first,self.page.screenshot(),'capture advanced on wall time')
        self.page.evaluate('window.seek(7)')
        self.assertEqual(self.page.locator('#title').inner_text(),'Two')
        self.page.evaluate('window.seek(2.5)')
        self.assertEqual(first,self.page.screenshot(),'reverse seek retained previous scene state')
        self.page.evaluate('window.seek(1)')
        self.assertEqual(self.page.locator('#scene #dot').get_attribute('fill'),'red')
        self.assertNotEqual(first,self.page.screenshot())
        self.assertEqual(self.page.evaluate('window.seek(-2).time'),0)
        self.assertEqual(self.page.evaluate('window.seek(100).time'),9.4)
        self.assertFalse(self.errors,self.errors)

    def test_repeated_seeks_and_same_task_chapter_changes(self):
        self.page.goto(self.path.as_uri()+'?render')
        self.page.evaluate('window.seek(2.5)')
        expected = self.page.screenshot()
        for _ in range(3):
            self.page.evaluate('window.seek(window.DURATION)')
            self.page.screenshot()
            self.page.evaluate('window.seek(2.5)')
            self.assertEqual(expected, self.page.screenshot())
            self.page.evaluate('window.seek(7); window.seek(2.5)')
            self.assertEqual(expected, self.page.screenshot())
        self.assertFalse(self.errors,self.errors)

    def test_interactive_path_still_plays_and_pending_mount_cannot_overwrite_seek(self):
        self.page.goto(self.path.as_uri())
        self.page.wait_for_timeout(20)
        self.page.locator('#cover').click()
        self.page.wait_for_timeout(350)
        self.assertNotIn('paused',self.page.locator('#stage').get_attribute('class'))
        self.page.evaluate("document.getElementById('next').click(); window.seek(1)")
        self.page.wait_for_timeout(350)
        self.assertEqual(self.page.locator('#title').inner_text(),'One')
        self.assertEqual(self.page.locator('#scene #dot').get_attribute('cx'),'120')
        self.assertFalse(self.errors,self.errors)


if __name__ == '__main__':
    unittest.main()
