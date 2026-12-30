// Let Jellyfin own its credentials and navigation. Only remember tab-local redirect guards.
(async () => {
    if (window !== window.top || 'NativeShell' in window) return;
    // Jellyfin adds target="_blank" each time it renders the login disclaimer.
    document.addEventListener('click', event => {
        const link = event.target.closest?.('.loginDisclaimer a[href="/sso/login"]');
        if (link) link.target = '_self';
    }, true);
    const { auto, finish } = document.currentScript.dataset;
    const query = new URLSearchParams(location.search);
    const login = () => /^#\/login(?:[?/]|$)/.test(location.hash);
    const stop = () => sessionStorage.setItem('media-stop', '1');
    const notice = text => {
        const message = document.createElement('p');
        message.setAttribute('role', 'alert');
        message.className = 'sso-notice';
        message.textContent = text;
        const disclaimer = document.querySelector('.loginDisclaimer');
        if (disclaimer) disclaimer.before(message);
        else document.body.prepend(message);
    };
    async function post(action, data) {
        const response = await fetch('/sso/' + action, {
            method: 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store',
            headers: { 'Content-Type': 'application/json', 'X-Media-SSO': '1' },
            body: JSON.stringify(data), signal: AbortSignal.timeout(20000)
        });
        if (!response.ok) throw Error();
        if (action === 'finish') return response.json();
    }

    try {
        const until = Date.now() + 15000;
        let api;
        // Wait for saved credentials to be restored or the actual login route to render.
        for (;;) {
            if ('NativeShell' in window) return;
            api = window.ApiClient;
            if (api?.serverId() && (api.getCurrentUserId() || (login() && document.querySelector('.loginDisclaimer')))) break;
            if (Date.now() >= until) throw Error();
            await new Promise(resolve => setTimeout(resolve, 100));
        }
        const user = api.getCurrentUserId();
        window.addEventListener('hashchange', () => { if (login()) stop(); });
        if (user) stop();
        if (query.get('password') === '1') {
            stop();
            if (query.has('reason')) {
                const reason = query.get('reason');
                notice(reason === 'denied' ? '当前账号没有观看资格。' :
                    reason === 'pending' ? '正在同步，请稍后重试。' : '主站登录未完成，请重试或用密码登录。');
            }
            return;
        }
        if (finish !== '1') {
            const last = Number(sessionStorage.getItem('media-last'));
            if (auto !== 'auto' || user || !login() || sessionStorage.getItem('media-stop') ||
                    Date.now() - last < 60000 || typeof api.onAuthenticated !== 'function') return;
            sessionStorage.setItem('media-last', String(Date.now()));
            location.replace('/sso/login');
            return;
        }
        stop();
        if (!user && typeof api.onAuthenticated !== 'function') throw Error();
        const result = await post('finish', { existing: Boolean(user) });
        if (api.serverId() !== result.server || api.getCurrentUserId() !== user) throw Error();
        if (user && user !== result.user) {
            notice('当前观看账号与主站不同，请先退出观看账号。');
            return;
        }
        if (!user) {
            if (result.auth.User.Id !== result.user) throw Error();
            await api.onAuthenticated(api, result.auth);
            if (api.getCurrentUserId() !== result.user) throw Error();
            await post('ack', {});
        }
        location.hash = result.purpose === 'pair' ? '#/quickconnect' : '#/home';
    } catch {
        try { stop(); } catch { /* Storage may be disabled. */ }
        if (finish === '1' && !query.has('password')) location.replace('/web/?password=1&reason=failed');
    }
})();
