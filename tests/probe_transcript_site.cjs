const { chromium } = require('C:/Users/lenovo/AppData/Roaming/npm/node_modules/playwright');
const fs = require('node:fs');
(async () => {
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage();
    await page.goto('https://youtubetotranscript.com/transcript?v=CXUGcp2PmnU', {waitUntil:'domcontentloaded', timeout:45000});
    console.log('homepage', await page.title());
    const inputs = page.getByPlaceholder('Paste YouTube URL here...');
    console.log('inputs', await inputs.count());
    {
      await page.waitForTimeout(12000);
      const text = await page.locator('body').innerText();
      fs.writeFileSync('logs/youtubetotranscript_probe.txt', text);
      fs.writeFileSync('logs/youtubetotranscript_rendered.html', await page.content());
      console.log('RESULT', page.url(), text.length, text.slice(-1800));
      await page.screenshot({path:'logs/youtubetotranscript_probe.png',fullPage:false});
    }
  } finally { await browser.close(); }
})().catch(e => {console.error(e.message); process.exitCode=1;});
