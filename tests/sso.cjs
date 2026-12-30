// No browser profile, credentials, network or external test packages.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const script = readFileSync(__dirname + '/../gateway/sso.js', 'utf8');

async function run({ native, frame, user, mode = 'auto', search = '', finish = '0', marks = {},
                     hash = '#/login', refused = false, broken = false, mismatch = false } = {}) {
    const calls = [];
    const location = { hash, search, replace(path) { calls.push(path); } };
    const api = {
        serverId: () => 'server',
        getCurrentUserId: () => user,
        onAuthenticated: broken ? undefined : async (self, result) => {
            assert.equal(self, api);
            user = result.User.Id;
            calls.push('callback');
        }
    };
    const window = { ApiClient: api, addEventListener() {} };
    window.top = frame ? {} : window;
    if (native) window.NativeShell = { AppHost: {} };
    const disclaimer = {
        children: [],
        prepend(node) { this.children.unshift(node); calls.push('notice'); },
        before(node) { this.previousElementSibling = node; calls.push('notice'); }
    };
    const listeners = {};
    const document = {
        addEventListener(type, handler) { listeners[type] = handler; },
        currentScript: { dataset: { auto: mode, finish } },
        querySelector: selector => selector === '.loginDisclaimer' ? disclaimer : null,
        createElement: () => ({ setAttribute(name, value) { this[name] = value; } }),
        body: { prepend: () => calls.push('notice') }
    };
    const sessionStorage = {
        getItem: k => marks[k] || null, setItem: (k,v) => { marks[k] = String(v); },
        removeItem: k => { delete marks[k]; }
    };
    const fetch = async (url, options) => {
        calls.push(url);
        assert.equal(options.method, 'POST');
        assert.equal(options.headers['X-Media-SSO'], '1');
        return { ok: !refused, json: async () => ({
            user: mismatch ? 'other' : 'viewer', server: 'server', purpose: 'pair', auth: { User: { Id: 'viewer' } }
        }) };
    };
    await runInNewContext(script, { window, location, document, fetch, sessionStorage,
        URLSearchParams, AbortSignal, setTimeout, clearTimeout, Date });
    return { calls, hash: location.hash, click: listeners.click, disclaimer };
}

(async () => {
    for (const cfg of [{ native: true }, { frame: true }, { native: true, finish: '1' },
                        { user: 'viewer' }, { mode: 'manual' }, { search: '?password=1' }]) {
        assert.deepEqual((await run(cfg)).calls, []);
    }
    const { click } = await run({ mode: 'manual' });
    const link = { target: '_blank' };
    click({ target: { closest: selector => selector === '.loginDisclaimer a[href="/sso/login"]' ? link : null } });
    assert.equal(link.target, '_self');

    const { disclaimer } = await run({ search: '?password=1&reason=denied' });
    // Jellyfin fills in the disclaimer asynchronously, replacing all its children.
    disclaimer.children.length = 0;
    const notice = disclaimer.previousElementSibling;
    assert.ok(notice, 'The denial must survive a disclaimer refresh');
    assert.equal(notice.className, 'sso-notice');
    assert.equal(notice.role, 'alert');
    assert.equal(notice.textContent, '当前账号没有观看资格。');

    const marks = {};
    assert.deepEqual((await run({ marks })).calls, ['/sso/login']);
    assert.deepEqual((await run({ marks })).calls, []);
    const success = await run({ finish: '1' });
    assert.deepEqual(success.calls, ['/sso/finish', 'callback', '/sso/ack']);
    assert.equal(success.hash, '#/quickconnect');
    assert.deepEqual((await run({ finish: '1', user: 'viewer' })).calls, ['/sso/finish']);
    const wrong = await run({ finish: '1', user: 'viewer', mismatch: true });
    assert.deepEqual(wrong.calls, ['/sso/finish', 'notice']);
    for (const cfg of [{ refused: true }, { broken: true }]) {
        const storage = {};
        const failed = await run({ ...cfg, finish: '1', marks: storage });
        assert.ok(!failed.calls.includes('callback') && !failed.calls.includes('/sso/login'));
        assert.deepEqual((await run({ marks: storage })).calls, []);
    }
    console.log('SSO browser guards and callback passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
