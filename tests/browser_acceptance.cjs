// Uses the machine's existing Playwright and Edge; no application dependency.
const { chromium } = require('C:/Users/lenovo/AppData/Roaming/npm/node_modules/playwright');
const path = require('node:path');

(async () => {
  const [action = 'inspect', iid = '', tid = ''] = process.argv.slice(2);
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    let card;
    for (let n = 1; n <= 20; n++) {
      await page.goto(`http://127.0.0.1:8876/?page=${n}`);
      if (!iid) break;
      card = page.locator('section.episode').filter({has: page.locator(`input[name="episode_id"][value="${iid}"]`)});
      if (await card.count()) break;
      if (n === 20) throw new Error('Episode not visible: ' + iid);
    }
    console.log('page', await page.title(), page.url());
    if (iid) console.log('episode', (await card.innerText()).slice(0, 180));
    if (['full', 'retryplan', 'approve', 'reject', 'unreject', 'unhold'].includes(action)) {
      const form = card.locator(`form[action="/${action}"]`);
      if (await form.count() !== 1) throw new Error('Action unavailable on this episode: ' + action);
      if (action === 'approve') await form.locator(`input[name="topic_id"][value="${tid}"]`).check();
      const submit = action === 'approve' ? card.locator(`button[form="approve-${iid}"]`) : form.locator('button');
      console.log('submit_button', await submit.count(), await submit.isEnabled());
      await page.screenshot({path:`logs/browser_before_${action}.png`,fullPage:false});
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'POST', {timeout:15000}),
        submit.click({timeout:10000}),
      ]);
      console.log('submitted', action, response.status());
      await page.waitForLoadState('load');
      console.log('disabled_buttons', await page.locator('button:disabled').count());
    }
    if (action === 'draft') {
      await page.goto(`http://127.0.0.1:8876/draft/${iid}/${tid}`);
      const text = await page.locator('body').innerText();
      if (text.includes('EDITOR_CHECK_MD')) throw new Error('Internal checklist leaked');
      console.log('article_characters', text.length);
    }
    const output = path.join('logs', `browser_${action}_${iid || 'home'}.png`);
    await page.screenshot({path: output, fullPage: false});
    console.log('screenshot', output, 'page_errors', errors);
    if (action === 'inspect') {
      await page.setViewportSize({width:390,height:844});
      await page.reload();
      console.log('mobile_overflow', await page.evaluate(() => document.documentElement.scrollWidth > innerWidth));
      await page.screenshot({path:'logs/browser_mobile.png',fullPage:false});
    }
    if (errors.length) throw new Error(errors.join('\n'));
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
