// Only the configured OpenList path may be fetched. Never follow its redirect here.
function allowed(path, prefix) {
    if (!/^http:\/\/[\d.]+:\d+\/d\/.+\/$/.test(prefix) || !path.startsWith(prefix)) return false;
    const relative = path.slice(prefix.length);
    return !/[?#\\\s]|%(?:2f|5c|25(?:2e|2f|5c))/i.test(relative)
        && decodeURIComponent(relative).split('/').every(p => p && p !== '.' && p !== '..' && !/[\x00-\x1f\\]/.test(p));
}

function link(value, from, to) {
    const m = /^https:\/\/([a-z0-9.-]+)(\/[^\s\\#]*)$/i.exec(value);
    if (!m || (m[1] !== from && m[1] !== to)) return;
    const expiry = /[?&]Expires=([^&]*)/i.exec(value);
    if (expiry && !(/^\d+$/.test(expiry[1]) && Number(expiry[1]) > Date.now()/1000)) return;
    const duration = /[?&]x-oss-expires=([^&]*)/i.exec(value);
    const signed = /[?&]x-oss-date=(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z(?:&|$)/i.exec(value);
    if (duration || signed) {
        if (!signed || !duration || !/^\d+$/.test(duration[1])) return;
        const start = Date.UTC(+signed[1], signed[2]-1, +signed[3], +signed[4], +signed[5], +signed[6]);
        if (start + Number(duration[1])*1000 <= Date.now()) return;
    }
    return 'https://' + to + m[2];
}

async function redirect(r) {
    if (r.method !== 'GET' && r.method !== 'HEAD') return r.return(405);
    const id = r.uri.split('/')[2];
    if (!/^[a-f0-9-]+$/i.test(id)) return r.return(400);
    try {
        const query = r.variables.args || '';
        const me = await r.subrequest('/_check/Users/Me', query);
        if (me.status !== 200) return r.return(me.status >= 400 ? me.status : 502);
        const policy = JSON.parse(me.responseText).Policy;
        if (!policy || policy.IsDisabled || policy.EnableMediaPlayback !== true) return r.return(403);
        const detail = await r.subrequest('/_check/Items/' + id, query);
        if (detail.status !== 200) return r.return(detail.status >= 400 ? detail.status : 502);
        const item = JSON.parse(detail.responseText);
        if (item.Id !== id.replace(/-/g, '').toLowerCase() || item.PlayAccess === 'None') return r.return(403);
        const keys = Object.keys(r.args).filter(k => k.toLowerCase() === 'mediasourceid');
        const wanted = keys.length ? r.args[keys[0]] : null;
        if (keys.length > 1 || (keys.length && (typeof wanted !== 'string' || !wanted))) return r.return(400);
        const sources = item.MediaSources || [];
        const selected = wanted ? sources.filter(s => s.Id === wanted) : sources;
        if (selected.length !== 1) return r.return(404);
        const url = selected[0].Path;
        if (!url || !allowed(url, r.variables.library)) return r.return(502);
        const reply = await ngx.fetch(url, {headers: {'User-Agent': r.variables.player}});
        if (reply.status !== 302) return r.return(reply.status >= 400 ? reply.status : 502);
        const safe = link(reply.headers.get('Location'), r.variables.from_cdn, r.variables.to_cdn);
        if (safe) return r.return(302, safe);
    } catch (_) {
        // Do not log the exception. It can contain a credential or a signed URL.
    }
    r.return(502);
}

export default {redirect};
