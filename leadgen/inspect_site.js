// Rendered website inspection (headless Chromium via Playwright).
//
// For each URL: render at desktop (1366x768) and mobile (412x915), HTTPS first
// with an HTTP fallback, up to 3 attempts per viewport. Records only what was
// observed; nothing is inferred when a render fails. Every rendered page is
// classified (page_kind) so that error pages, bot challenges and proxy errors
// are never mistaken for the business's website.
//
// Usage: node inspect_site.js in.json out.jsonl [concurrency]
// Input:  JSON [{id, url, name?, phone?}]   (phone = 10 digits)
// Output: one JSON object per line:
//   {id, url, attempts:[{viewport, page_kind|error_kind, status, at}],
//    desktop:{...}|null, mobile:{...}|null, error, error_kind, started_at}
//   page_kind:  ok | not_found | blocked | upstream_error | parked |
//               hosting_error | empty
//   error_kind: tls | dns | timeout | connection | proxy | other |
//               blocked | upstream_error | tls_or_upstream | empty
// A viewport result is only kept when page_kind is "ok", "not_found",
// "parked" or "hosting_error" (observations about the site itself);
// blocked/upstream_error/empty pages are retried and otherwise reported as
// errors, never as inspected pages.
const { chromium } = require('playwright');
const fs = require('fs');
const [, , inFile, outFile, concArg] = process.argv;
const sites = JSON.parse(fs.readFileSync(inFile, 'utf8'));
const conc = parseInt(concArg || '6', 10);
const out = fs.createWriteStream(outFile, { flags: 'w' });

const VIEWPORTS = {
  desktop: { viewport: { width: 1366, height: 768 }, isMobile: false, hasTouch: false,
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36' },
  mobile: { viewport: { width: 412, height: 915 }, isMobile: true, hasTouch: true, deviceScaleFactor: 1,
    userAgent: 'Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36' },
};
const KEEP = new Set(['ok', 'not_found', 'parked', 'hosting_error']);
const CHALLENGE = /checking your browser|just a moment|one moment, please|request is being verified|attention required|access denied|verify you are human|ddos protection|captcha/i;
const GENERIC = /^(llc|inc|corp|company|services?|construction|contracting|contractors?|roofing|plumbing|remodeling|home|homes|improvement|the|and)$/;

function kindOf(msg) {
  if (/ERR_CERT|SSL|certificate/i.test(msg)) return 'tls';
  if (/ERR_NAME_NOT_RESOLVED|chrome-error:\/\//i.test(msg)) return 'dns';
  if (/Timeout/i.test(msg)) return 'timeout';
  if (/ERR_TUNNEL|ERR_PROXY|proxy 405/i.test(msg)) return 'proxy';
  if (/ERR_CONNECTION|ERR_EMPTY_RESPONSE|ERR_ADDRESS|ERR_SOCKET/i.test(msg)) return 'connection';
  return 'other';
}

function pageKind(m) {
  const s = m.status || 0;
  if (m.parked) return 'parked';
  if (s === 404 || s === 410) return 'not_found';
  if (m.error_page) return 'hosting_error';
  if (s === 401 || s === 403 || s === 429 || CHALLENGE.test(m.title)) return 'blocked';
  if (s >= 500) return 'upstream_error';
  if (m.text_len < 40 && !m.title) return 'empty';
  return 'ok';
}

async function render(browser, kind, url, name, phone) {
  const ctx = await browser.newContext(VIEWPORTS[kind]);
  const page = await ctx.newPage();
  try {
    const t0 = Date.now();
    let resp, usedHttp = false, tlsError = false;
    try {
      resp = await page.goto(url.replace(/^http:/, 'https:'), { waitUntil: 'load', timeout: 30000 });
    } catch (e) {
      tlsError = /ERR_CERT|SSL|certificate/i.test(e.message);
      if (/ERR_NAME_NOT_RESOLVED/i.test(e.message)) throw e;
      usedHttp = true;
      resp = await page.goto(url.replace(/^https:/, 'http:'), { waitUntil: 'load', timeout: 30000 });
    }
    const status = resp ? resp.status() : null;
    if (status === 405 && usedHttp) throw new Error('proxy 405 (plain HTTP not testable here)');
    await page.waitForTimeout(1500);
    const loadMs = Date.now() - t0;
    const m = await page.evaluate(([bizName, bizPhone, generic]) => {
      const html = document.documentElement.outerHTML;
      const low = html.toLowerCase();
      const txt = document.body ? document.body.innerText : '';
      const imgs = [...document.images];
      const yrs = (txt.match(/(?:©|copyright)\s*(?:\d{4}\s*[-–]\s*)?((?:19|20)\d\d)/gi) || [])
        .map(s => parseInt(s.match(/(19|20)\d\d(?!.*(19|20)\d\d)/)[0], 10));
      const digits = (txt + ' ' + [...document.querySelectorAll('a[href^="tel:"]')]
        .map(a => a.getAttribute('href')).join(' ')).replace(/\D/g, '');
      const re = new RegExp(generic);
      const tokens = (bizName || '').toLowerCase().replace(/&/g, ' ').split(/[^a-z0-9]+/)
        .filter(t => t.length >= 4 && !re.test(t));
      // The hostname is deliberately excluded: a guessed domain always
      // contains the name, so it proves nothing about ownership.
      const lowTxt = (document.title + ' ' + txt).toLowerCase();
      const where = document.title + ' ' + txt + ' ' + location.href;
      return {
        final_url: location.href,
        https: location.protocol === 'https:',
        title: document.title.slice(0, 120),
        text_len: txt.length,
        text_sample: txt.replace(/\s+/g, ' ').slice(0, 1500),
        name_hit: tokens.length > 0 && tokens.every(t => lowTxt.includes(t)),
        phone_hit: !!bizPhone && digits.includes(bizPhone),
        viewport_meta: !!document.querySelector('meta[name=viewport]'),
        scroll_width: document.documentElement.scrollWidth,
        h1: !!document.querySelector('h1'),
        lang: !!document.documentElement.getAttribute('lang'),
        img_count: imgs.length,
        img_missing_alt: imgs.filter(i => !i.hasAttribute('alt')).length,
        tel_link: !!document.querySelector('a[href^="tel:"]'),
        forms: document.forms.length,
        email_link: !!document.querySelector('a[href^="mailto:"]'),
        booking: /calendly|acuityscheduling|setmore|housecallpro|getjobber|jobber\.com|servicetitan|workiz|book online|book now|schedule online|online booking/i.test(low),
        chat: /podium|birdeye|livechat|tawk\.to|intercom|drift\.com|leadconnector|msgsndr|webchat/i.test(low),
        copyright_year: yrs.length ? Math.max(...yrs) : null,
        generator: (document.querySelector('meta[name=generator]') || {}).content || '',
        parked: /domain (is )?for sale|buy this domain|this domain (may be|is) for sale|parked free|sedoparking|hugedomains|afternic|dan\.com|forsale\.godaddy|expireddomains|domain names? for sale|premiumdomains/i.test(where) && txt.length < 3000,
        error_page: /page cannot be displayed|contact your (service|hosting) provider|website (is )?(temporarily )?unavailable|site not found|welcome to nginx|apache2? .*default page|error establishing a database connection|(re)?connect ?your ?domain|domain (is )?not connected/i.test(where) && txt.length < 1500,
      };
    }, [name || '', phone || '', GENERIC.source]);
    Object.assign(m, { status, load_ms: loadMs, used_http: usedHttp, tls_error: tlsError });
    m.page_kind = pageKind(m);
    return m;
  } finally {
    await ctx.close();
  }
}

(async () => {
  const proxy = process.env.HTTPS_PROXY ? { server: process.env.HTTPS_PROXY } : undefined;
  const browser = await chromium.launch({ proxy });
  let i = 0;
  async function worker() {
    while (i < sites.length) {
      const s = sites[i++];
      const url = s.url.startsWith('http') ? s.url : 'https://' + s.url;
      const rec = { id: s.id, url, started_at: new Date().toISOString(), attempts: [],
        desktop: null, mobile: null, error: null, error_kind: null };
      for (const kind of ['desktop', 'mobile']) {
        let last = null;
        for (let attempt = 1; attempt <= 3 && !rec[kind]; attempt++) {
          try {
            const m = await render(browser, kind, url, s.name, s.phone);
            rec.attempts.push({ viewport: kind, page_kind: m.page_kind, status: m.status, at: new Date().toISOString() });
            last = m;
            if (KEEP.has(m.page_kind)) rec[kind] = m;
          } catch (e) {
            rec.error = e.message.split('\n')[0].slice(0, 200);
            rec.error_kind = kindOf(rec.error);
            rec.attempts.push({ viewport: kind, error_kind: rec.error_kind, at: new Date().toISOString() });
            if (rec.error_kind === 'dns') break; // no point retrying a missing domain
          }
          if (!rec[kind] && attempt < 3) await new Promise(r => setTimeout(r, 2000 * attempt));
        }
        if (!rec[kind] && last) {
          // Rendered something, but not the site itself (challenge, 5xx, blank).
          rec.error = `${last.page_kind} (HTTP ${last.status})`;
          rec.error_kind = last.page_kind === 'upstream_error' && last.text_len < 200
            ? 'tls_or_upstream' : last.page_kind;
        }
        if (rec.error_kind === 'dns') break;
      }
      // One viewport failed but the other rendered: transient upstream
      // failures are common, so give the failed viewport one late retry.
      for (const kind of ['desktop', 'mobile']) {
        const other = kind === 'desktop' ? 'mobile' : 'desktop';
        if (!rec[kind] && rec[other] && rec[other].page_kind === 'ok') {
          await new Promise(r => setTimeout(r, 3000));
          try {
            const m = await render(browser, kind, url, s.name, s.phone);
            rec.attempts.push({ viewport: kind, page_kind: m.page_kind, status: m.status, at: new Date().toISOString(), late: true });
            if (KEEP.has(m.page_kind)) rec[kind] = m;
          } catch (e) {
            rec.attempts.push({ viewport: kind, error_kind: kindOf(e.message), at: new Date().toISOString(), late: true });
          }
        }
      }
      if (rec.desktop && rec.mobile) { rec.error = null; rec.error_kind = null; }
      out.write(JSON.stringify(rec) + '\n');
    }
  }
  await Promise.all(Array.from({ length: conc }, worker));
  await browser.close();
  out.end();
})();
