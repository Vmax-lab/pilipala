// Offline contract for Jellyfin's lazy backgrounds. Run with Playwright and Chromium.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');

const root = 'https://media.example.invalid';
const original = root + '/Items/abc/Images/Backdrop/0?fillWidth=223&fillHeight=125&tag=a&quality=96';

test('only visible wide resume cards request larger images and retain the original on failure', async t => {
    const browser = await chromium.launch();
    t.after(() => browser.close());
    for (const [width, dpr, target] of [[1440, 1, 1280], [390, 3, 960]]) {
        const page = await browser.newPage({viewport: {width, height: 700}, deviceScaleFactor: dpr});
        page.setDefaultTimeout(4000);
        const requested = [];
        const card = id => `<div class="card" data-mediatype="Video" data-positionticks="123">
            <div class="cardImageContainer" id="${id}"></div></div>`;
        await page.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.pathname === '/web/') return route.fulfill({contentType: 'text/html', body: `
                <style>.cardImageContainer { width: 320px; height: 180px }
                    .wide { --frame: 320px } #later { margin-top: 200vh }</style>
                <div id="homeTab" class="is-active">
                    ${card('other')}
                    <div class="wide">${card('first')}${card('later')}</div>
                </div>`});
            if (url.href === original) return route.fulfill({contentType: 'image/svg+xml',
                body: '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'});
            if (url.pathname.startsWith('/Items/')) requested.push(url);
            return route.fulfill({status: 404});
        });
        await page.goto(root + '/web/#/home');
        await page.addScriptTag({type: 'module', path: path.join(__dirname, '../gateway/resume.js')});
        const failed = page.waitForResponse(r => r.status() === 404 && r.url().includes('/Items/'));
        const native = 'url("' + original + '")';
        await page.locator('.cardImageContainer').evaluateAll((els, value) => {
            for (const el of els) el.style.backgroundImage = value;
        }, native);
        await failed;
        const expected = new URL(original);
        expected.searchParams.set('fillWidth', target);
        expected.searchParams.set('fillHeight', Math.round(target * 125 / 223));
        const background = id => page.locator(id).evaluate(el => el.style.backgroundImage);
        assert.deepEqual(requested, [expected]);
        assert.equal(await background('#first'), 'url("' + expected.href + '"), ' + native);
        assert.equal(await background('#other'), native);
        assert.equal(await background('#later'), native);
        await page.locator('#later').scrollIntoViewIfNeeded();
        await page.waitForFunction(() => document.querySelector('#later').style.backgroundImage.includes('), url('));
        await page.close();
    }
});
