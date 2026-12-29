// STRM can be a literal path or already escaped. Decode one segment at a time.
function download(path, prefix) {
    const base = 'http://127.0.0.1:9003/d/';
    if (!prefix.startsWith(base) || prefix === base || !prefix.endsWith('/') || !path.startsWith(prefix)) return;
    const parts = path.slice(base.length).split('/').map(p => decodeURIComponent(p));
    if (parts.some(p => !p || p === '.' || p === '..' ||
        /[\x00-\x1f\x7f-\x9f\u2028\u2029\\/?#]|%[0-9a-f]{2}/i.test(p))) return;
    return base + parts.map(p => encodeURIComponent(p).replace(/[!'()*]/g,
        c => '%' + c.charCodeAt(0).toString(16).toUpperCase())).join('/');
}

function link(value, cdn) {
    const m = /^https:\/\/([a-z0-9.-]+)(\/[^\s\\#]*)$/i.exec(value);
    if (!m || m[1] !== cdn) return;
    const expiry = /[?&]Expires=([^&]*)/i.exec(value);
    if (expiry && !(/^\d+$/.test(expiry[1]) && Number(expiry[1]) > Date.now()/1000)) return;
    const duration = /[?&]x-oss-expires=([^&]*)/i.exec(value);
    const signed = /[?&]x-oss-date=(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)Z(?:&|$)/i.exec(value);
    if (duration || signed) {
        if (!signed || !duration || !/^\d+$/.test(duration[1])) return;
        const start = Date.UTC(+signed[1], signed[2]-1, +signed[3], +signed[4], +signed[5], +signed[6]);
        if (start + Number(duration[1])*1000 <= Date.now()) return;
    }
    return value;
}

function nativeRequest(r) {
    return r.internalRedirect('/_native' + r.uri + (r.variables.args ? '?' + r.variables.args : ''));
}

function field(data, name) {
    const keys = Object.keys(data).filter(k => k.toLowerCase() === name);
    if (keys.length > 1) return false;
    return keys.length ? data[keys[0]] : null;
}

function subtitle(r, sources) {
    const m = /^\/Videos\/([\da-f-]+)\/([\w-]+)\/Subtitles\/(\d+)\/((\d+\/)?Stream\.\w+|subtitles\.m3u8)\/?$/i.exec(r.uri);
    if (!m) return r.return(403);
    // Jellyfin 12.4 lets query selectors override the IDs and index in the route.
    const matches = ['itemid', 'mediasourceid', 'index'].every((name, i) => {
        const value = field(r.args, name);
        return value == null || (typeof value === 'string' && value.toLowerCase() === m[i + 1].toLowerCase());
    });
    const source = sources.filter(s => s.Id.toLowerCase() === m[2].toLowerCase());
    if (!matches || source.length !== 1) return r.return(403);
    const tracks = (source[0].MediaStreams || []).filter(t => t.Index === Number(m[3]));
    if (tracks.length !== 1 || tracks[0].Type !== 'Subtitle' || tracks[0].IsExternal !== true) return r.return(403);
    return nativeRequest(r);
}

function info(r) {
    if (r.method !== 'GET' && r.method !== 'POST') return nativeRequest(r);
    return redirect(r, true);
}

async function redirect(r, playback) {
    if (!playback && r.method !== 'GET' && r.method !== 'HEAD') return r.return(405);
    const id = r.uri.split('/')[2];
    if (!/^[a-f0-9-]+$/i.test(id)) return r.return(400);
    try {
        const query = r.variables.args || '';
        const me = await r.subrequest('/_check/Users/Me', query);
        if (me.status !== 200) return r.return(me.status >= 400 ? me.status : 502);
        const user = JSON.parse(me.responseText);
        const policy = user.Policy;
        if (!policy || policy.IsDisabled || policy.EnableMediaPlayback !== true) return r.return(403);
        const detail = await r.subrequest('/_check/Items/' + id, query);
        if (detail.status !== 200) return r.return(detail.status >= 400 ? detail.status : 502);
        const item = JSON.parse(detail.responseText);
        if (item.Id !== id.replace(/-/g, '').toLowerCase() || item.PlayAccess === 'None') return r.return(403);
        const sources = item.MediaSources || [];
        if (/^\/Videos\/[^/]+\/[^/]+\/Subtitles\//i.test(r.uri)) return subtitle(r, sources);
        let body = {};
        if (playback && r.method === 'POST' && r.requestText) {
            try { body = JSON.parse(r.requestText); } catch (_) { return r.return(400); }
            if (!body || Array.isArray(body) || typeof body !== 'object') return r.return(400);
            const uid = field(body, 'userid');
            if (uid != null && String(uid).replace(/-/g, '').toLowerCase() !== user.Id) return r.return(403);
        }
        const key = field(r.args, 'mediasourceid');
        const wanted = key == null ? field(body, 'mediasourceid') : key;
        if (wanted != null && (typeof wanted !== 'string' || (!playback && !wanted.trim()))) return r.return(400);
        const selected = wanted && wanted.trim() ? sources.filter(s => s.Id.toLowerCase() === wanted.toLowerCase()) : sources;
        if (playback) {
            r.headersOut['Content-Type'] = 'application/json';
            if (!selected.length && sources.length)
                return r.return(200, '{"MediaSources":[],"ErrorCode":"NoCompatibleStream"}');
            if (!selected.some(s => (s.MediaStreams || []).some(m => m.Type === 'Video')))
                return nativeRequest(r);
            selected.forEach(s => { s.SupportsTranscoding = false; });
            return r.return(200, JSON.stringify({MediaSources: selected, PlaySessionId: r.variables.request_id}));
        }
        if (selected.length !== 1) return r.return(404);
        const url = download(selected[0].Path, r.variables.library);
        if (!url) return r.return(502);
        const reply = await ngx.fetch(url, {headers: {'User-Agent': r.variables.player}});
        if (reply.status !== 302) return r.return(reply.status >= 400 ? reply.status : 502);
        const safe = link(reply.headers.get('Location'), r.variables.to_cdn);
        if (safe) return r.return(302, safe);
    } catch (_) {
        // Do not log the exception. It can contain a credential or a signed URL.
    }
    r.return(502);
}

export default {redirect, info};
