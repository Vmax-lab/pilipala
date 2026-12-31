// Offline browser contract for Jellyfin's details view. Run with Playwright and Chromium.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const {test, before, after} = require('node:test');
const item = 'a'.repeat(32);
const server = '1'.repeat(32);
const root = 'https://media.example.invalid';
const video = '/local-player/' + item + '/v2/1234567890/' + 'b'.repeat(32) + '/' + 'c'.repeat(64) + '/video.mp4';
let browser;
before(async () => { browser = await chromium.launch(); });
after(async () => browser?.close());

async function fixture(t, width, platform, type = 'Movie', ua = 'Desktop', touch = false, serverId = server) {
    const page = await browser.newPage({viewport: {width, height: 700}, userAgent: ua, hasTouch: touch});
    t.after(() => page.close());
    page.setDefaultTimeout(2500);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    t.after(() => assert.deepEqual(errors, []));
    await page.addInitScript(({platform, type, item, serverId}) => {
        Object.defineProperty(navigator, 'platform', {value: platform});
        window.opened = [];
        window.watched = [];
        window.asked = [];
        window.episodes = {next: [], all: []};
        window.ApiClient = {
            getCurrentUserId: () => 'viewer', serverId: () => serverId,
            getItem: async () => ({Id: item, Type: type, SeriesId: type === 'Season' ? 'show' : undefined,
                MediaSources: ['Series', 'Season'].includes(type) ? undefined : [{Id:'v1'}, {Id:'v2'}]}),
            getNextUpEpisodes: async query => { asked.push(['next', query]); return {Items: episodes.next}; },
            getEpisodes: async (show, query) => { asked.push([show, query]); return {Items: episodes.all}; },
            setRequestHeaders: h => { h.Authorization = 'MediaBrowser fixture'; },
            markPlayed: async (...args) => watched.push(args)
        };
        document.addEventListener('click', e => {
            if (e.target.closest('.btnPlay')) opened.push('web');
            const a = e.target.closest('a');
            if (a) {
                e.preventDefault();
                opened.push(a.href);
            }
        });
    }, {platform, type, item, serverId});
    const requests = [];
    await page.route('**/*', route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== root) return route.abort();
        if (url.pathname === '/local-player/issue') {
            requests.push([request.headers().authorization, request.postDataJSON()]);
            return route.fulfill({json:{start:12.75, video, sid:3, dolby:true,
                playlist:video.replace('video.mp4','play.edl'),
                subtitle:video.replace('video.mp4','subtitle-2.srt')}});
        }
        if (/^\/local-player\.(css|js)$/.test(url.pathname))
            return route.fulfill({path:path.join(__dirname, '../gateway', url.pathname)});
        return route.fulfill({contentType:'text/html; charset=utf-8', headers:{'Content-Security-Policy':"default-src 'self'"},
            body:'<!doctype html><html><head><link rel="stylesheet" href="/local-player.css">' +
                '<script defer src="/local-player.js"></script></head><body>' +
                '<div id="itemDetailPage" class="page itemDetailPage"><div class="mainDetailButtons">' +
                '<button class="detailButton btnPlay" data-action="resume">播放</button>' +
                '<button class="detailButton btnReplay">重播</button></div>' +
                '<select class="selectSource"><option>v1</option><option>v2</option></select>' +
                '<select class="selectSubtitles"><option value="2">字幕</option></select></div></body></html>'});
    });
    await page.goto(root+'/web/#/details?id='+item+'&serverId='+serverId);
    return {page, requests, button: name => page.getByRole('button', {name, exact:true})};
}

for (const [width, platform, type, primary] of [
    [1440, 'MacIntel', 'Movie', 'IINA'], [390, 'Win32', 'Episode', 'PotPlayer'], [320, 'MacIntel', 'Episode', 'IINA']
]) test('details, choice and return at '+width, async t => {
    const {page, requests, button} = await fixture(t, width, platform, type);
    const play = button('本机播放');
    await play.waitFor();
    const fits = async () => assert.ok(await page.evaluate(() =>
        document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll('dialog[open]')].every(d => d.scrollWidth <= d.clientWidth)));
    await fits();
    for (const target of [play, button('选择播放器')]) {
        const rect = await target.boundingBox();
        assert.ok(rect.width >= 44 && rect.height >= 44);
    }
    await button('播放').click();
    await play.press('Enter');
    const dialog = page.getByRole('dialog');
    await dialog.waitFor();
    await fits();
    const always = page.getByLabel('以后点播放都用它打开');
    assert.equal(await always.isChecked(), false);
    await page.keyboard.press('Escape');
    assert.equal(requests.length, 0);
    await page.selectOption('.selectSource', 'v2');
    await play.click();
    await page.getByLabel('播放器', {exact:true}).selectOption(primary);
    await button('打开').click();
    await page.waitForFunction(() => opened.length === 2);
    assert.deepEqual(requests, [['MediaBrowser fixture', {item, source:'v2', subtitle:2}]]);
    const url = root+video, edl = url.replace('video.mp4','play.edl');
    assert.deepEqual(await page.evaluate(() => opened), ['web', primary === 'IINA' ?
        'iina://weblink?url='+encodeURIComponent(edl)+'&mpv_start=12.75&mpv_sid=3' : 'potplayer://'+encodeURIComponent(url)]);
    assert.equal(await page.getByText('这个版本只有杜比视界画面，IINA 里颜色会偏绿偏紫，可改用 Plezy。').count(), primary === 'IINA' ? 1 : 0);
    await page.evaluate(() => { window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus')); });
    await button('标为已看完').click();
    assert.deepEqual(await page.evaluate(() => watched), [['viewer', item]]);
    await fits();
    const download = page.getByRole('link', {name:'下载所选字幕'});
    if (primary === 'IINA') assert.equal(await download.count(), 0);
    else assert.ok((await download.getAttribute('href')).endsWith('.srt'));
    await page.reload();
    await play.click();
    await page.waitForFunction(() => opened.length === 1);
    await button('选择播放器').click();
    await page.getByLabel('播放器', {exact:true}).selectOption({label:'mpv'});
    await always.check();
    await button('打开').click();
    await page.waitForFunction(() => opened.length === 2);
    await page.reload();
    await play.waitFor();
    await button('播放').click();
    await page.waitForFunction(() => opened.length > 0);
    assert.deepEqual(await page.evaluate(() => opened), ['mpv://'+encodeURIComponent(edl)]);
    const link = page.getByRole('link', {name:/官网/});
    assert.equal(await link.isVisible(), false);
    if (width === 320) {
        await link.waitFor({timeout:6000});
        assert.equal(await link.getAttribute('href'), 'https://mpv.io/installation/');
        await fits();
    }
    await page.evaluate(() => { location.hash = '#/home'; });
    await play.waitFor({state:'detached'});
    await button('播放').click();
    assert.equal(await page.evaluate(() => opened.at(-1)), 'web');
});

for (const [platform, ua, touch, type] of [
    ['MacIntel', 'Mobile', true, 'Movie'], ['MacIntel', 'Safari', true, 'Movie'],
    ['Win32', 'SmartTV', false, 'Episode'], ['Win32', 'Tablet', true, 'Episode'],
    ['Linux', 'Desktop', false, 'Movie'], ['MacIntel', 'Desktop', false, 'BoxSet']
]) test('no control for '+[platform,ua,type].join(' '), async t => {
    const {page, button} = await fixture(t, 390, platform, type, ua, touch);
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.equal(await button('本机播放').count(), 0);
});

test('refused ticket keeps the browser on the details page', async t => {
    const {page, button} = await fixture(t, 320, 'Win32');
    await page.route('**/local-player/issue', route => route.fulfill({status:403}));
    await button('本机播放').click();
    await button('打开').click();
    await page.getByText(/无法获取播放链接/).waitFor();
    assert.deepEqual(await page.evaluate(() => opened), []);
    assert.ok(await button('本机播放').isEnabled());
    assert.equal(await page.getByRole('link').count(), 0);
    await button('播放').click();
    assert.deepEqual(await page.evaluate(() => opened), ['web']);
});

test('clearing the preference restores web playback after reload', async t => {
    const {page, button} = await fixture(t, 1440, 'MacIntel');
    await button('本机播放').click();
    const always = page.getByLabel('以后点播放都用它打开');
    await always.check();
    await button('打开').click();
    await page.waitForFunction(() => opened.length === 1);
    await button('选择播放器').click();
    assert.ok(await always.isChecked());
    await always.uncheck();
    await button('打开').click();
    await page.waitForFunction(() => opened.length === 2);
    await page.reload();
    await button('本机播放').waitFor();
    await button('播放').press('Enter');
    assert.deepEqual(await page.evaluate(() => opened), ['web']);
});

const episode = (letter, number, played) => ({Id: letter.repeat(32), Type: 'Episode', Name: '片段', ParentIndexNumber: 2,
    IndexNumber: number, UserData: {Played: played}, MediaSources: [{Id: 'main-' + number, DefaultSubtitleStreamIndex: 4}, {Id: 'other'}]});

for (const [type, next, all, expected] of [
    ['Series', [episode('d', 3, false)], [episode('e', 1, false)], 3],
    ['Series', [], [episode('d', 1, true), episode('e', 2, true)], 1],
    ['Season', [episode('f', 9, false)], [episode('d', 1, true), episode('e', 2, false)], 2]
]) test(type + ' opens the episode Jellyfin would play: ' + expected, async t => {
    const {page, requests, button} = await fixture(t, 390, 'MacIntel', type);
    await page.evaluate(value => { window.episodes = value; }, {next, all});
    await button('本机播放').click();
    await page.getByLabel('播放器', {exact:true}).selectOption('IINA');
    await button('打开').click();
    await page.waitForFunction(() => opened.length === 1);
    const chosen = [...next, ...all].find(e => e.IndexNumber === expected);
    assert.deepEqual(requests.map(r => r[1]), [{item: chosen.Id, source: 'main-' + expected, subtitle: 4}]);
    await page.getByText('S02E0' + expected + ' 片段').waitFor();
    const asked = await page.evaluate(() => window.asked);
    if (type === 'Season') assert.deepEqual([asked.length, asked[0][0], asked[0][1].SeasonId], [1, 'show', item]);
    else assert.equal(asked[0][1].SeriesId, item);
    await page.evaluate(() => { window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus')); });
    await button('标为已看完').click();
    assert.deepEqual(await page.evaluate(() => watched), [['viewer', chosen.Id]]);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
});

test('a show without episodes says so', async t => {
    const {page, requests, button} = await fixture(t, 320, 'MacIntel', 'Series');
    await button('本机播放').click();
    await button('打开').click();
    await page.getByText('这里还没有可以播放的剧集。').waitFor();
    assert.equal(requests.length, 0);
});

test('picker lists Plezy only on Mac, defaults to it, and updates its note', async t => {
    const mac = await fixture(t, 1440, 'MacIntel', 'Movie');
    await mac.button('本机播放').click();
    const macSelect = mac.page.getByLabel('播放器', {exact:true});
    assert.deepEqual(await macSelect.locator('option').allTextContents(), ['Plezy', 'IINA', 'mpv']);
    assert.equal(await macSelect.inputValue(), 'Plezy');
    await mac.page.getByText('第一次用要先在 Plezy 里登录本站，进度会自动同步。版本和字幕在 Plezy 里选。').waitFor();
    await macSelect.selectOption('mpv');
    await mac.page.getByText('本机播放进度不会自动同步。').waitFor();
    await macSelect.selectOption('Plezy');
    await mac.button('打开').click();
    await mac.page.waitForFunction(() => opened.length === 1);
    await mac.button('选择播放器').click();
    assert.equal(await macSelect.inputValue(), 'Plezy');
    await mac.page.getByText('第一次用要先在 Plezy 里登录本站，进度会自动同步。版本和字幕在 Plezy 里选。').waitFor();

    const win = await fixture(t, 1440, 'Win32', 'Movie');
    await win.button('本机播放').click();
    const winSelect = win.page.getByLabel('播放器', {exact:true});
    assert.deepEqual(await winSelect.locator('option').allTextContents(), ['PotPlayer', 'mpv']);
    assert.equal(await winSelect.inputValue(), 'PotPlayer');
    await win.page.getByText('本机播放进度不会自动同步。').waitFor();
});

for (const [type, next, all, expected, label] of [
    ['Movie', [], [], item, null],
    ['Episode', [], [], item, null],
    ['Series', [episode('d', 3, false)], [episode('e', 1, false)], 'd'.repeat(32), 'S02E03 片段'],
    ['Season', [episode('f', 9, false)], [episode('d', 1, true), episode('e', 2, false)], 'e'.repeat(32), 'S02E02 片段']
]) test('Plezy opens ' + type + ' directly without issuing a ticket', async t => {
    const {page, requests, button} = await fixture(t, 390, 'MacIntel', type);
    await page.evaluate(value => { window.episodes = value; }, {next, all});
    await button('本机播放').click();
    await page.getByLabel('播放器', {exact:true}).selectOption('Plezy');
    await button('打开').click();
    await page.waitForFunction(() => opened.length === 1);
    assert.equal(requests.length, 0);
    assert.deepEqual(await page.evaluate(() => opened), ['plezy://play?server=' + server + '&id=' + expected]);
    if (label) await page.getByText(label).waitFor();
    assert.equal(await page.getByText(/上次看到/).count(), 0);
    assert.equal(await page.getByText(/只有杜比视界画面/).count(), 0);
    if (type === 'Episode') {
        const help = page.getByRole('link', {name:'到官网下载 Plezy'});
        await help.waitFor({timeout:6000});
        assert.equal(await help.getAttribute('href'), 'https://plezy.app/');
    }
    await page.evaluate(() => { window.dispatchEvent(new Event('blur')); window.dispatchEvent(new Event('focus')); });
    assert.equal(await button('标为已看完').count(), 0);
});

test('Plezy handles empty shows and rejects invalid hex ids', async t => {
    const empty = await fixture(t, 320, 'MacIntel', 'Series');
    await empty.button('本机播放').click();
    await empty.page.getByLabel('播放器', {exact:true}).selectOption('Plezy');
    await empty.button('打开').click();
    await empty.page.getByText('这里还没有可以播放的剧集。').waitFor();
    assert.deepEqual(await empty.page.evaluate(() => opened), []);
    assert.equal(empty.requests.length, 0);

    const badServer = await fixture(t, 320, 'MacIntel', 'Movie', 'Desktop', false, 'not-32-hex');
    await badServer.button('本机播放').click();
    await badServer.page.getByLabel('播放器', {exact:true}).selectOption('Plezy');
    await badServer.button('打开').click();
    await badServer.page.getByText(/无法获取播放链接/).waitFor();
    assert.deepEqual(await badServer.page.evaluate(() => opened), []);
    assert.equal(badServer.requests.length, 0);

    const badEpisode = await fixture(t, 320, 'MacIntel', 'Series');
    await badEpisode.page.evaluate(() => {
        window.episodes = {next: [{Id: 'UPPER' + '0'.repeat(27), Type: 'Episode', Name: '坏编号', ParentIndexNumber: 1, IndexNumber: 1}], all: []};
    });
    await badEpisode.button('本机播放').click();
    await badEpisode.page.getByLabel('播放器', {exact:true}).selectOption('Plezy');
    await badEpisode.button('打开').click();
    await badEpisode.page.getByText(/无法获取播放链接/).waitFor();
    assert.deepEqual(await badEpisode.page.evaluate(() => opened), []);
    assert.equal(badEpisode.requests.length, 0);
});

test('a Mac choice saved before Plezy became the default is asked for again', async t => {
    for (const [platform, saved, primary] of [['MacIntel', 'IINA', 'Plezy'], ['Win32', 'mpv', 'mpv']]) {
        const {page, button} = await fixture(t, 1440, platform);
        await page.evaluate(name => localStorage.setItem('pilipala.local-player', JSON.stringify({name, always:true})), saved);
        await button('选择播放器').click();
        assert.equal(await page.getByLabel('播放器', {exact:true}).inputValue(), primary);
        assert.equal(await page.getByLabel('以后点播放都用它打开').isChecked(), platform === 'Win32');
    }
});
