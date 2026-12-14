const { chromium } = require('C:/Users/lenovo/AppData/Roaming/npm/node_modules/playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1600, height: 1000}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const response = await page.goto('http://127.0.0.1:8876/?selected=2bdb6b83ef26ee96');
    assert.equal(response.status(), 200);
    assert.equal(await page.locator('.task-sidebar').count(), 1);
    assert.ok(await page.locator('.article-row').count() > 0);
    const links = await page.locator('a[href^="/draft/"], a[href^="/original/"], a[href^="/logs"]').evaluateAll(nodes => [...new Set(nodes.map(node => node.href))]);
    assert.ok(links.some(link => link.includes('/draft/')));
    for (const link of links) assert.equal((await page.request.get(link)).status(), 200, link);
    await page.screenshot({path: 'logs/reader_live_20261125.png', fullPage: true});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({status: 'PASS', rows: await page.locator('.article-row').count(), checkedReadOnlyLinks: links.length, screenshot: 'logs/reader_live_20261125.png'}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
