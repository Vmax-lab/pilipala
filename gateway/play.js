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
    const m = /^https:\/\/([a-z0-9.-]+)\/[^\s\\#\x00-\x1f\x7f]*$/i.exec(value);
    if (!m || m[0] !== value) return;
    const host = m[1].toLowerCase();
    const extra = (process.env.CDN_ALSO || '').toLowerCase().split(' ');
    if (host !== cdn.toLowerCase() && !extra.includes(host)) return;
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

// Jellyfin also follows the loopback redirect directly while probing cold media.
function checkRedirect(r) {
    if (r.status >= 300 && r.status < 400 &&
        (r.status !== 302 || !link(r.headersOut.Location, r.variables.to_cdn))) {
        delete r.headersOut.Location;
        r.status = 502;
    }
}

function nativeRequest(r) {
    return r.internalRedirect('/_native' + r.uri + (r.variables.args ? '?' + r.variables.args : ''));
}

function field(data, name) {
    const keys = Object.keys(data).filter(k => k.toLowerCase() === name);
    if (keys.length > 1) return false;
    return keys.length ? data[keys[0]] : null;
}

function localText(t) {
    if (t.Type !== 'Subtitle' || t.IsExternal !== true || t.IsTextSubtitleStream !== true ||
        typeof t.Path !== 'string' || !t.Path.startsWith('/library/') || /\.\.|\/\.?\/|[\x00-\x1f\\]/.test(t.Path)) return;
    const ext = /\.(srt|ass|ssa|vtt)$/i.exec(t.Path);
    const codec = String(t.Codec).toLowerCase().replace('subrip', 'srt').replace('webvtt', 'vtt');
    if (ext && ext[1].toLowerCase() === codec) return codec;
}

function subtitle(r, sources) {
    const m = /^\/Videos\/([\da-f-]+)\/([\w-]+)\/Subtitles\/(\d+)\/(?:(?:(\d+)\/)?Stream\.(\w+)|subtitles\.m3u8)\/?$/i.exec(r.uri);
    if (!m) return r.return(403);
    // Jellyfin 12.4 lets query selectors override the IDs and index in the route.
    const matches = ['itemid', 'mediasourceid', 'index'].every((name, i) => {
        const value = field(r.args, name);
        return value == null || (typeof value === 'string' && value.toLowerCase() === m[i + 1].toLowerCase());
    });
    const source = sources.filter(s => s.Id.toLowerCase() === m[2].toLowerCase());
    if (!matches || source.length !== 1) return r.return(403);
    const tracks = (source[0].MediaStreams || []).filter(t => t.Index === Number(m[3]));
    const ext = tracks.length === 1 && localText(tracks[0]);
    const format = (m[5] || '').toLowerCase();
    const override = field(r.args, 'format');
    if (!ext || (override != null && override !== format)) return r.return(403);
    r.variables.sidecar = tracks[0].Path;
    // Jellyfin returns matching formats unchanged, even for a seek. A VTT time map needs conversion.
    if ((ext === format || (ext === 'ssa' && format === 'ass')) &&
        (format !== 'vtt' || field(r.args, 'addvtttimemap') == null)) return r.internalRedirect('/_sidecar.' + format);
    const whole = format && !Number(m[4] || 0) && Object.keys(r.args).every(k =>
        /^(apikey|itemid|mediasourceid|index|format)$/i.test(k) ||
        (/^(start|end)positionticks$/i.test(k) && r.args[k] === '0'));
    if (whole) r.variables.subtitle_key = [m[1].replace(/-/g, ''), m[2], tracks[0].Index, format].join(':').toLowerCase();
    return r.internalRedirect('/_subtitle' + r.uri + (r.variables.args ? '?' + r.variables.args : ''));
}

// Only after Jellyfin has checked the user and item. Never reuse credentials for upstream downloads.
function subtitleToken(r) {
    const auth = r.headersIn.Authorization || '';
    // Swiftfin's SDK sends unquoted fields in arbitrary order. Web quotes each field.
    const token = /^MediaBrowser (?:\w+=(?:"[^"]*"|[^",]*),\s*)*Token=("?)([a-f0-9]{32})\1(?:,|$)/i.exec(auth);
    if (token) return token[2];
    const key = field(r.args, 'apikey');
    return typeof key === 'string' && /^[a-f0-9]{32}$/i.test(key) ? key : '';
}

function clientSource(s, id, token, formats) {
    // Web and Desktop open Http paths verbatim. File selects the authenticated static stream.
    if (s.Protocol === 'Http') {
        s.Protocol = 'File';
        // Shim tests this flag before requesting the same static stream, even with remux disabled.
        s.SupportsDirectPlay = s.SupportsDirectStream = true;
    }
    delete s.Path;
    delete s.EncoderPath;
    s.RequiredHttpHeaders = {};
    s.SupportsTranscoding = false;
    delete s.TranscodingUrl;
    (s.MediaStreams || []).forEach(t => {
        const external = localText(t);
        delete t.Path;
        delete t.DeliveryUrl;
        if (t.Type !== 'Subtitle') return;
        delete t.DeliveryMethod;
        if (t.IsExternal === false) t.DeliveryMethod = 'Embed';
        if (!external || !token || typeof s.Id !== 'string' || !/^[\w-]+$/.test(s.Id) || !Number.isInteger(t.Index) || t.Index < 0) return;
        let format = external;
        if (formats.length && !formats.includes(format)) {
            if (format === 'ssa' && formats.includes('ass')) format = 'ass';
            else if (formats.includes('vtt')) format = 'vtt';
            else if (formats.includes('srt')) format = 'srt';
            else return;
        }
        t.DeliveryMethod = 'External';
        t.IsExternalUrl = false;
        t.DeliveryUrl = '/Videos/' + id + '/' + s.Id + '/Subtitles/' + t.Index + '/0/Stream.' + format + '?ApiKey=' + token;
    });
}

async function authorize(r, id, base, query) {
    const me = await r.subrequest(base + '/Users/Me', query);
    if (me.status !== 200) return r.return(me.status >= 400 ? me.status : 502);
    const user = JSON.parse(me.responseText);
    const policy = user.Policy;
    if (!policy || policy.IsDisabled || policy.EnableMediaPlayback !== true) return r.return(403);
    const detail = await r.subrequest(base + '/Items/' + id, query);
    if (detail.status !== 200) return r.return(detail.status >= 400 ? detail.status : 502);
    const item = JSON.parse(detail.responseText);
    if (item.Id !== id.replace(/-/g, '').toLowerCase() || item.PlayAccess === 'None') return r.return(403);
    return {user, item};
}

async function direct(r, path) {
    const url = download(path, r.variables.library);
    if (!url) return r.return(502);
    const reply = await ngx.fetch(url, {headers: {'User-Agent': r.variables.player}});
    if (reply.status !== 302) return r.return(reply.status >= 400 ? reply.status : 502);
    const safe = link(reply.headers.get('Location'), r.variables.to_cdn);
    if (safe) return r.return(302, safe);
    return r.return(502);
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
        const access = await authorize(r, id, '/_check', query);
        if (!access) return;
        const user = access.user;
        const item = access.item;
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
            const none = '{"MediaSources":[],"ErrorCode":"NoCompatibleStream"}';
            const ids = selected.map(s => s.Id.toLowerCase());
            if ((!ids.length && (sources.length || (wanted && wanted.trim()))) ||
                ids.some((id, i) => !id || ids.indexOf(id) !== i)) return r.return(200, none);
            let result = {MediaSources: selected, PlaySessionId: r.variables.request_id};
            if (!selected.length || !selected.every(s => (s.MediaStreams || []).some(m => m.Type === 'Video'))) {
                const cold = await r.subrequest('/_native' + r.uri, {method: r.method, args: query});
                if (cold.status !== 200) return r.return(cold.status >= 400 ? cold.status : 502);
                result = JSON.parse(cold.responseText);
                // Native GET can return every version, even for a specific MediaSourceId.
                if (result.MediaSources && ids.length) {
                    const rows = result.MediaSources.filter(s => ids.includes(s.Id.toLowerCase()));
                    const got = rows.map(s => s.Id.toLowerCase());
                    if (!got.length || got.some((id, i) => got.indexOf(id) !== i)) return r.return(200, none);
                    result.MediaSources = rows;
                }
            }
            const token = subtitleToken(r);
            const profiles = (body.DeviceProfile || {}).SubtitleProfiles || [];
            const formats = profiles.filter(p => p.Method === 'External').map(p => p.Format === 'subrip' ? 'srt' : p.Format);
            (result.MediaSources || []).forEach(s => clientSource(s, item.Id, token, formats));
            return r.return(200, JSON.stringify(result));
        }
        if (selected.length !== 1) return r.return(404);
        return await direct(r, selected[0].Path);
    } catch (_) {
        // Do not log the exception. It can contain a credential or a signed URL.
    }
    r.return(502);
}

export default {redirect, info, checkRedirect, authorize, direct, download, localText};
