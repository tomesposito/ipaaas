# Errand help center · Issue #27

Built the [index](help/index.html) and [release notes](help/release-notes.html) with inline styles, local brand logos and system light and dark modes. The first New entry is dated December 21, 2026. The five task links reserve the approved paths for #28. The connector library and operator guide link to GitHub.

The marketing header and footer link to the index. On owner screens (`/`, `/jobs`, `/keys`), Help opens the fixed Pages URL in a new tab below the health panel. The URL contains no tenant data. Public access depends on enabling Pages (#23). Verification was local, with synthetic tenant data.

## Checks from the repository root

| Command | Exit code | Result |
| --- | --- | --- |
| `python3 tenant/acceptance.py` | 1 | Sandbox denied socket creation at line 65. |
| `python3 tenant/acceptance.py` | 0 | Passed on retry outside the sandbox with loopback access. |
| `python3 tenant/smoke.py` | 0 | smoke-ok |
| `grep -nF 'href="help/index.html">Help</a>' docs/index.html` | 0 | Header and footer matches. |
| `grep -n -A1 'https://tomesposito.github.io/ipaaas/help/' tenant/app.py` | 0 | Static URL, new tab and noopener confirmed. |
| `git diff --check` | 0 | Tracked diff clean. |

## Full-page Chromium captures

| Page and viewport width | Light | Dark |
| --- | --- | --- |
| index · 1280px | [index-1280-light.png](help-27-screenshots/index-1280-light.png) | [index-1280-dark.png](help-27-screenshots/index-1280-dark.png) |
| index · 390px | [index-390-light.png](help-27-screenshots/index-390-light.png) | [index-390-dark.png](help-27-screenshots/index-390-dark.png) |
| release-notes · 1280px | [release-notes-1280-light.png](help-27-screenshots/release-notes-1280-light.png) | [release-notes-1280-dark.png](help-27-screenshots/release-notes-1280-dark.png) |
| release-notes · 390px | [release-notes-390-light.png](help-27-screenshots/release-notes-390-light.png) | [release-notes-390-dark.png](help-27-screenshots/release-notes-390-dark.png) |

The command below exited 1 when the sandbox blocked Chromium startup. The same command exited 0 outside the sandbox. It checked local rendering offline, logo loading, horizontal overflow, minimum target sizes, desktop intro height, guide destinations, the return link and the New badge.

```bash
NODE_PATH=~/workspace/tools/screenshots/node_modules node <<'JS'
const {chromium} = require('playwright-core')
const fs = require('node:fs')
const assert = require('node:assert/strict')
;(async () => {
  const executablePath = fs.globSync(process.env.HOME + '/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell')[0]
  const browser = await chromium.launch({executablePath})
  for (const name of ['index','release-notes'])
  for (const width of [1280,390])
  for (const colorScheme of ['light','dark']) {
    const page = await browser.newPage({viewport:{width,height:844},colorScheme,offline:true})
    await page.goto('file://' + process.cwd() + '/docs/help/' + name + '.html')
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
      document.images[0].naturalWidth > 0 &&
      [...document.links].every(a => a.offsetHeight >= 40 && a.offsetWidth >= 40)))
    if (name === 'index') {
      assert.deepEqual(await page.locator('.guides a').evaluateAll(rows => rows.map(a => a.getAttribute('href'))),
        ['install-errand.html','add-a-key.html','create-a-job.html','approve-a-run.html','read-a-failure.html',
         'https://github.com/tomesposito/ipaaas/blob/main/docs/CONNECTORS.md','release-notes.html'])
      if (width === 1280) assert(await page.locator('h1').evaluate(h => h.offsetHeight < 45))
    } else {
      assert.equal(await page.locator('.back').getAttribute('href'),'index.html')
      assert.equal(await page.locator('h3').innerText(),'New')
    }
    await page.screenshot({path:'docs/help-27-screenshots/'+[name,width,colorScheme].join('-')+'.png',fullPage:true})
    await page.close()
  }
  await browser.close()
})().catch(e => {console.error(e); process.exit(1)})
JS
```
