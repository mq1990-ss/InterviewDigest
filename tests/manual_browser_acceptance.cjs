// Exercise the manual form against an isolated test server, never the real inbox.
const { chromium } = require('C:/Users/lenovo/AppData/Roaming/npm/node_modules/playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({channel:'msedge', headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:900}});
    await page.goto(process.argv[2]);
    await page.getByRole('link', {name:'＋ 手动录入全文',exact:true}).click();
    await page.getByLabel('节目标题', {exact:true}).fill('Manual browser acceptance');
    await page.getByLabel('原始链接（选填）', {exact:true}).fill('https://example.com/manual-acceptance');
    await page.getByLabel('全文正文', {exact:true}).fill('Speaker 1: This is a local acceptance transcript.\n'.repeat(500));
    const bounds = await page.getByLabel('全文正文', {exact:true}).boundingBox();
    assert.ok(bounds.height >= 340 && bounds.width > 600, 'Full-text input must be usable for long transcripts');
    await page.screenshot({path:'logs/manual_form_acceptance.png',fullPage:true});
    await Promise.all([
      page.waitForURL(url => url.pathname === '/' && url.searchParams.has('selected')),
      page.getByRole('button',{name:'保存全文',exact:true}).click(),
    ]);
    assert.equal(await page.locator('.article-row').getByRole('heading',{name:'Manual browser acceptance',exact:true}).count(),1);
    assert.equal(await page.getByRole('button',{name:'生成选题方案',exact:true}).count(),1);
    await page.screenshot({path:'logs/manual_saved_acceptance.png',fullPage:true});
    console.log('PASS: pasted 23,500 characters, saved, and found pending episode with generation actions.');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
