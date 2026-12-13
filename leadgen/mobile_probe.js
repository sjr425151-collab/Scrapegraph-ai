// Tier B mobile probe (headless Chromium via Playwright): document scrollWidth at a
// 412 px viewport (W4 overflow), viewport meta, final protocol, and "website by ..."
// credits. Usage: node mobile_probe.js in.json out.jsonl [concurrency]
// Input: JSON [{id,url}]. Output: one JSON object per line.
const { chromium } = require('playwright');
const fs = require('fs');
const [, , inFile, outFile, concArg] = process.argv;
const sites = JSON.parse(fs.readFileSync(inFile, 'utf8'));
const conc = parseInt(concArg || '6', 10);
const out = fs.createWriteStream(outFile, { flags: 'w' });
const CREDIT = /(website|web site|web design|site|designed|developed|built|powered)\s+(by|with)\s+[^<\n]{2,60}/i;

(async () => {
  const proxy = process.env.HTTPS_PROXY ? { server: process.env.HTTPS_PROXY } : undefined;
  const browser = await chromium.launch({ proxy });
  const ctx = await browser.newContext({
    viewport: { width: 412, height: 915 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1,
    userAgent: 'Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36',
  });
  let i = 0;
  async function worker() {
    while (i < sites.length) {
      const s = sites[i++];
      const page = await ctx.newPage();
      const rec = { id: s.id };
      try {
        const raw = s.url.startsWith('http') ? s.url : 'https://' + s.url;
        let r;
        try {
          // HTTPS first (as browsers upgrade); plain HTTP through this proxy returns 405.
          r = await page.goto(raw.replace(/^http:/, 'https:'), { waitUntil: 'load', timeout: 30000 });
        } catch (e) {
          if (/ERR_CERT|SSL|certificate/i.test(e.message)) { rec.cert_error = true; }
          r = await page.goto(raw.replace(/^https:/, 'http:'), { waitUntil: 'load', timeout: 30000 });
        }
        if (r && r.status() === 405) throw new Error('proxy 405 (plain HTTP not testable here)');
        await page.waitForTimeout(1500);
        const m = await page.evaluate((src) => {
          const re = new RegExp(src, 'i');
          const txt = document.body ? document.body.innerText.slice(-4000) : '';
          const credit = (txt.match(re) || [''])[0];
          return {
            sw: document.documentElement.scrollWidth,
            vp: !!document.querySelector('meta[name=viewport]'),
            https: location.protocol === 'https:',
            final: location.href,
            credit,
          };
        }, CREDIT.source);
        Object.assign(rec, m, { status: r ? r.status() : null });
      } catch (e) {
        const msg = e.message.split('\n')[0];
        rec.error = msg;
        rec.cert_error = rec.cert_error || /ERR_CERT|SSL|certificate/i.test(msg);
      }
      out.write(JSON.stringify(rec) + '\n');
      await page.close();
    }
  }
  await Promise.all(Array.from({ length: conc }, worker));
  await browser.close();
  out.end();
})();
