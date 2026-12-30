import play from './play.js';

const lifetime = 12 * 60 * 60;
const route = /^\/local-player\/([a-f0-9]{32})\/([\w-]{1,128})\/(\d{10})\/([a-f0-9]{32})\/([a-f0-9]{64})\/(video(?:\.[a-z0-9]{1,8})?|subtitle-\d+\.(?:srt|ass|ssa|vtt))$/;

function assets() {
    if (process.env.LOCAL_PLAYER !== 'on' || !/^[a-f0-9]{64}$/i.test(process.env.LOCAL_PLAYER_KEY || '')) return '';
    return '<link rel="stylesheet" href="/local-player.css"><script defer src="/local-player.js"></script>';
}

function signingKey() {
    return crypto.subtle.importKey('raw', Buffer.from(process.env.LOCAL_PLAYER_KEY, 'hex'),
        {name: 'HMAC', hash: 'SHA-256'}, false, ['sign', 'verify']);
}

async function signed(key, scope, file) {
    const mac = await crypto.subtle.sign('HMAC', key, Buffer.from(scope + '/' + file));
    return '/local-player/' + scope + '/' + Buffer.from(mac).toString('hex') + '/' + file;
}

async function select(r, item, source, auth) {
    r.variables.player_auth = auth;
    const access = await play.authorize(r, item, '/_player_check', '');
    if (!access) return;
    const media = access.item;
    const matches = (media.MediaSources || []).filter(s => s.Id === source);
    if (!access.user.Id || !['Movie', 'Episode'].includes(media.Type) || matches.length !== 1 ||
        !matches[0].Path || !play.download(matches[0].Path, r.variables.library)) return r.return(403);
    return {user: access.user.Id, version: matches[0], ticks: (media.UserData || {}).PlaybackPositionTicks};
}

function sidecar(version, index) {
    if (!Number.isInteger(index) || index < 0) return;
    const tracks = (version.MediaStreams || []).filter(t => t.Index === index);
    const ext = tracks.length === 1 && play.localText(tracks[0]);
    if (ext) return {index, path: tracks[0].Path, file: 'subtitle-' + index + '.' + ext, ext};
}

async function issue(r) {
    if (r.method !== 'POST') return r.return(405);
    const auth = r.headersIn.Authorization;
    if (!auth) return r.return(401);
    let data;
    try { data = JSON.parse(r.requestText); } catch (_) { return r.return(400); }
    if (!data || typeof data.item !== 'string' || !/^[a-f0-9]{32}$/.test(data.item) ||
        typeof data.source !== 'string' || !/^[\w-]{1,128}$/.test(data.source)) return r.return(400);
    const access = await select(r, data.item, data.source, auth);
    if (!access) return;

    const nonce = r.variables.request_id;
    const expires = Math.floor(Date.now() / 1000) + lifetime;
    const scope = [data.item, data.source, expires, nonce].join('/');
    const path = access.version.Path;
    const ext = /\.[a-z0-9]{1,8}$/i.exec(path);
    const file = 'video' + (ext ? ext[0].toLowerCase() : '');
    const sub = sidecar(access.version, data.subtitle);
    const key = await signingKey();
    const result = {
        video: await signed(key, scope, file),
        subtitle: sub ? await signed(key, scope, sub.file) : null,
        start: Number.isSafeInteger(access.ticks) && access.ticks > 0 ? access.ticks / 10000000 : 0
    };
    // Only nginx retains the session for fresh Jellyfin checks. No disk state or eviction.
    const record = JSON.stringify({auth, user: access.user, scope, path, file, sub});
    if (!ngx.shared.player_sessions.add(nonce, record)) return r.return(503);
    r.headersOut['Content-Type'] = 'application/json';
    return r.return(200, JSON.stringify(result));
}

async function redeem(r) {
    if (r.method !== 'GET' && r.method !== 'HEAD') return r.return(405);
    const match = route.exec(r.uri);
    if (!match) return r.return(403);
    const item = match[1], source = match[2], expires = match[3];
    const nonce = match[4], sig = match[5], file = match[6];
    if (Number(expires) <= Date.now() / 1000) return r.return(403);
    const scope = [item, source, expires, nonce].join('/');
    const valid = await crypto.subtle.verify('HMAC', await signingKey(), Buffer.from(sig, 'hex'),
        Buffer.from(scope + '/' + file));
    if (!valid) return r.return(403);

    const saved = ngx.shared.player_sessions.get(nonce);
    if (!saved) return r.return(403);
    const record = JSON.parse(saved);
    if (record.scope !== scope) return r.return(403);
    const access = await select(r, item, source, record.auth);
    if (!access) return;
    if (access.user !== record.user || access.version.Path !== record.path) return r.return(403);
    if (file === record.file) return play.direct(r, record.path);
    const sub = record.sub && sidecar(access.version, record.sub.index);
    if (!sub || sub.file !== file || sub.path !== record.sub.path) return r.return(403);
    r.variables.sidecar = sub.path;
    return r.internalRedirect('/_sidecar.' + sub.ext);
}

async function handle(r) {
    if (r.variables.request_uri !== r.uri) return r.return(403);
    try {
        if (r.uri === '/local-player/issue') return await issue(r);
        return await redeem(r);
    } catch (_) {
        // Errors can include credentials and temporary links.
        return r.return(502);
    }
}

export default {assets, handle};
