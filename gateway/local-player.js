// Jellyfin Web owns navigation, version selection and account state.
(() => {
    const mac = /^Mac/.test(navigator.platform);
    if (window !== window.top || 'NativeShell' in window ||
        (!mac && !/^Win/.test(navigator.platform)) || (mac && navigator.maxTouchPoints) ||
        navigator.userAgentData?.mobile || matchMedia('(pointer: coarse)').matches ||
        /Android|Mobile|iPhone|iPad|Tablet|Touch|Smart[- ]?TV|Tizen|WebOS|TV Safari|Xbox/i.test(navigator.userAgent)) return;

    const hex = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);
    const players = {
        IINA: {site: 'https://iina.io/', playlist: true, open: (url, seconds, sid) =>
            'iina://weblink?url=' + encodeURIComponent(url) + '&mpv_start=' + seconds + '&mpv_sid=' + sid},
        Plezy: {site: 'https://plezy.app/', client: true, open: (server, id) =>
            'plezy://play?server=' + server + '&id=' + id},
        PotPlayer: {site: 'https://potplayer.tv/', open: url => 'potplayer://' + encodeURIComponent(url)},
        mpv: {site: 'https://mpv.io/installation/', playlist: true, open: url => 'mpv://' + encodeURIComponent(url)}
    };
    const defaults = mac ? ['Plezy', 'IINA', 'mpv'] : ['PotPlayer', 'mpv'];
    const note = name => players[name]?.client ?
        '第一次用要先在 Plezy 里登录本站，进度会自动同步。版本和字幕在 Plezy 里选。' :
        '本机播放进度不会自动同步。';
    // Mac choices saved while IINA was the default are asked for once more.
    const storage = mac ? 'pilipala.mac-player' : 'pilipala.local-player';
    function preference() {
        try {
            const value = JSON.parse(localStorage.getItem(storage));
            if (defaults.includes(value?.name)) return value;
        } catch (_) { /* Storage can be disabled. */ }
    }

    function node(tag, className, text) {
        const el = document.createElement(tag);
        el.className = className;
        if (text) el.textContent = text;
        if (tag === 'button') el.type = 'button';
        return el;
    }

    function settings(current, onOpen) {
        const dialog = node('dialog', 'local-picker');
        dialog.setAttribute('aria-label', '本机播放');
        const label = node('label', '', '播放器');
        const select = node('select', 'emby-select');
        select.setAttribute('aria-label', '播放器');
        for (const name of defaults) select.add(new Option(name, name));
        select.value = current?.name || defaults[0];
        label.append(select);
        const always = node('label', 'local-option');
        const checkbox = node('input', '');
        checkbox.type = 'checkbox';
        checkbox.checked = current?.always === true;
        always.append(checkbox, '以后点播放都用它打开');
        const cancel = node('button', 'emby-button button-flat', '取消');
        const open = node('button', 'emby-button raised button-submit', '打开');
        cancel.onclick = () => dialog.close();
        open.onclick = () => {
            const value = {name:select.value, always:checkbox.checked};
            try { localStorage.setItem(storage, JSON.stringify(value)); } catch (_) { /* This launch only. */ }
            dialog.close();
            onOpen(value.name);
        };
        const hint = node('p', '', note(select.value));
        select.onchange = () => { hint.textContent = note(select.value); };
        dialog.append(label, always, hint, cancel, open);
        dialog.onclose = () => dialog.remove();
        document.body.append(dialog);
        dialog.showModal();
        return dialog;
    }

    function timestamp(seconds) {
        const minutes = Math.floor(seconds / 60);
        return minutes + ':' + String(Math.floor(seconds % 60)).padStart(2, '0');
    }

    // Same choice as Jellyfin's play button: next up for a show, first unwatched for a season.
    async function episode(api, viewer, item) {
        const query = {UserId:viewer, Fields:'MediaSources'};
        const season = item.Type === 'Season';
        if (!season) {
            const next = await api.getNextUpEpisodes({...query, SeriesId:item.Id});
            if (next.Items[0]) return next.Items[0];
        }
        const all = await api.getEpisodes(season ? item.SeriesId : item.Id, {...query,
            IsVirtualUnaired:false, IsMissing:false, ...(season ? {SeasonId:item.Id} : {limit:100})});
        return all.Items.find(e => !e.UserData?.Played) || all.Items[0];
    }

    function attach(page, play, api, viewer, item, signal) {
        const direct = ['Movie', 'Episode'].includes(item.Type);
        let target = item;
        const controls = node('span', 'local-controls');
        const launch = node('button', 'emby-button button-flat detailButton local-launch');
        const icon = node('span', 'material-icons detailButton-icon open_in_new');
        icon.setAttribute('aria-hidden', 'true');
        launch.append(icon, '本机播放');
        const choose = node('button', 'emby-button button-flat detailButton local-choose');
        choose.setAttribute('aria-label', '选择播放器');
        choose.title = '选择播放器';
        choose.append(node('span', 'material-icons expand_more'));
        controls.append(launch, choose);
        play.after(controls);
        const status = node('div', 'local-status');
        status.setAttribute('role', 'status');
        // Keep the action row's width independent of long fallback messages.
        (play.closest('.detailRibbon') || play.parentElement).after(status);

        let dialog, timeout, pending, away, active;
        function valid() {
            return !signal.aborted && window.ApiClient === api && api.getCurrentUserId() === viewer;
        }

        function returned() {
            if (!active || !away || document.hidden || !valid()) return;
            const player = active;
            active = null;
            // A protocol confirmation can briefly blur the browser even if no app is installed.
            if (performance.now() - away > 1500) clearTimeout(timeout);
            away = 0;
            status.querySelector('.local-help')?.remove();
            if (player.client) return;
            const done = node('button', 'emby-button button-flat', '标为已看完');
            done.onclick = async () => {
                if (!valid()) return;
                done.disabled = true;
                try {
                    await api.markPlayed(viewer, target.Id);
                    done.textContent = '已看完';
                } catch (_) {
                    done.disabled = false;
                    done.textContent = '重试标为已看完';
                }
            };
            status.prepend(done);
        }
        window.addEventListener('blur', () => { away = performance.now(); }, {signal});
        window.addEventListener('focus', returned, {signal});
        document.addEventListener('visibilitychange', () => {
            if (document.hidden) away = performance.now();
            else returned();
        }, {signal});

        function handoff(name, href, result) {
            const player = players[name];
            if (!direct) {
                const two = n => String(n ?? 0).padStart(2, '0');
                status.append('S' + two(target.ParentIndexNumber) + 'E' + two(target.IndexNumber) + ' ' + target.Name);
            }
            if (!player.client) {
                const {start, subtitle} = result;
                if (name === 'IINA' && result.dolby) status.append('这个版本只有杜比视界画面，IINA 里颜色会偏绿偏紫，可改用 Plezy。');
                if (name !== 'IINA' && start > 0) status.append('上次看到 ' + timestamp(start));
                if (!player.playlist && subtitle?.startsWith('/local-player/')) {
                    const link = node('a', 'button-link', '下载所选字幕');
                    link.href = subtitle;
                    link.download = subtitle.split('/').pop();
                    status.append(link);
                }
            }
            away = 0;
            active = player;
            timeout = setTimeout(() => {
                if (away || !valid()) return;
                const help = node('span', 'local-help', '若未打开，请允许浏览器启动应用，或');
                const site = node('a', 'button-link', '到官网下载 ' + name);
                site.href = player.site;
                site.rel = 'noopener noreferrer';
                site.target = '_blank';
                help.append(site);
                status.append(help);
            }, 3500);
            const link = node('a', '');
            link.href = href;
            link.hidden = true;
            document.body.append(link);
            link.click();
            link.remove();
        }

        async function open(name) {
            if (pending || !valid()) return;
            active = null;
            clearTimeout(timeout);
            status.replaceChildren();
            pending = true;
            launch.disabled = choose.disabled = true;
            try {
                if (!direct) {
                    const found = await episode(api, viewer, item);
                    if (!valid()) return;
                    if (!found) { status.textContent = '这里还没有可以播放的剧集。'; return; }
                    target = found;
                }
                const player = players[name];
                if (player.client) {
                    const server = api.serverId?.();
                    if (!hex(server) || !hex(target.Id)) throw Error();
                    if (valid()) handoff(name, player.open(server, target.Id));
                    return;
                }
                // Shows have no version or subtitle selectors of their own.
                const versions = target.MediaSources || [];
                const selected = direct && page.querySelector('.selectSource')?.value;
                const source = selected || ((!direct || versions.length === 1) && versions[0]?.Id);
                if (!source) throw Error();
                const subtitle = direct ? Number(page.querySelector('.selectSubtitles')?.value ?? -1) :
                    versions[0].DefaultSubtitleStreamIndex ?? -1;
                const headers = {'Content-Type': 'application/json'};
                api.setRequestHeaders(headers);
                const response = await fetch('/local-player/issue', {
                    method: 'POST', credentials: 'omit', cache: 'no-store', redirect: 'error', headers,
                    body: JSON.stringify({item:target.Id, source, subtitle}), signal
                });
                if (!response.ok) throw Error();
                const result = await response.json();
                const path = player.playlist ? result.playlist : result.video;
                if (!path?.startsWith('/local-player/') || !Number.isFinite(result.start) ||
                    (result.sid !== 'auto' && !Number.isInteger(result.sid))) throw Error();
                if (valid()) handoff(name, player.open(location.origin + path, result.start, result.sid), result);
            } catch (_) {
                if (valid()) status.textContent = '无法获取播放链接，请检查登录状态和播放权限。';
            } finally {
                pending = false;
                launch.disabled = choose.disabled = false;
            }
        }

        choose.onclick = () => { dialog = settings(preference(), open); };
        launch.onclick = () => {
            const current = preference();
            if (current) open(current.name);
            else choose.click();
        };
        play.addEventListener('click', event => {
            const current = preference();
            if (current?.always !== true || !valid()) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            open(current.name);
        }, {capture:true, signal});
        signal.addEventListener('abort', () => {
            clearTimeout(timeout);
            dialog?.close();
            controls.remove();
            status.remove();
        });
    }

    let view;
    function refresh() {
        const params = /^#\/details\?(.+)$/.exec(location.hash);
        const query = new URLSearchParams(params?.[1]);
        const id = query.get('id');
        const page = params && document.querySelector('.itemDetailPage:not(.hide)');
        const play = page?.querySelector('.mainDetailButtons .btnPlay:not(.hide)');
        const api = window.ApiClient;
        const viewer = play && api?.getCurrentUserId();
        if (view && view.play === play && view.id === id && view.viewer === viewer) return;
        view?.controller.abort();
        view = null;
        if (!viewer || !hex(id) || 'NativeShell' in window ||
            document.documentElement.classList.contains('layout-tv') ||
            (query.has('serverId') && query.get('serverId') !== api.serverId())) return;

        const controller = new AbortController();
        view = {play, id, viewer, controller};
        api.getItem(viewer, id).then(item => {
            if (!controller.signal.aborted && item.Id === id && ['Movie', 'Episode', 'Series', 'Season'].includes(item.Type))
                attach(page, play, api, viewer, item, controller.signal);
        }).catch(() => { /* Leave Jellyfin's play button untouched. */ });
    }
    // Jellyfin caches detail pages and populates their buttons after viewshow.
    const observer = new MutationObserver(refresh);
    function navigate() {
        observer.disconnect();
        if (location.hash.startsWith('#/details?'))
            observer.observe(document.body, {subtree:true, childList:true, attributes:true, attributeFilter:['class']});
        refresh();
    }
    window.addEventListener('hashchange', navigate);
    document.addEventListener('viewshow', navigate, true);
    navigate();
})();
