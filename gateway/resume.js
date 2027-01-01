// Jellyfin owns lazy loading. Only upgrade a visible resume card in the theme's wide row.
const card = '#homeTab.is-active .card[data-mediatype="Video"][data-positionticks] .cardImageContainer';
function sharpen(el, size) {
    if (!el.matches(card) || !getComputedStyle(el).getPropertyValue('--frame')) return;
    // Keep the original as the bottom layer, including while the large image loads or if it fails.
    const background = el.style.backgroundImage;
    const original = /url\("(https?:\/\/[^"]+)"\)$/.exec(background);
    if (!original) return;
    const url = new URL(original[1]);
    if (url.origin !== location.origin || !/^\/Items\/[\da-f-]+\/Images\//i.test(url.pathname)) return;
    const params = url.searchParams;
    const w = Number(params.get('fillWidth')), h = Number(params.get('fillHeight'));
    const width = innerWidth >= 900 ? 1280 : Math.min(1280, Math.ceil(size * devicePixelRatio));
    if (!(w > 0 && h > 0 && width > w)) return;
    params.set('fillWidth', width);
    params.set('fillHeight', Math.round(width * h / w));
    const layers = 'url("' + url.href + '"), ' + original[0];
    if (background !== layers) el.style.backgroundImage = layers;
}

const visible = new IntersectionObserver(entries => {
    for (const entry of entries) {
        if (entry.isIntersecting && entry.intersectionRect.width > 0) {
            sharpen(entry.target, entry.boundingClientRect.width);
        }
    }
});
function scan() {
    visible.disconnect();
    document.querySelectorAll(card + '[style]').forEach(el => visible.observe(el));
}
const changes = new MutationObserver(records => {
    // Ignore the scroller's transform animation. Jellyfin adds cards, then sets their backgrounds.
    if (records.some(r => r.type === 'childList' || r.target.matches(card))) scan();
});
function navigate() {
    changes.disconnect();
    visible.disconnect();
    const home = document.getElementById('homeTab');
    if (!home || location.hash.split('?')[0] !== '#/home') return;
    changes.observe(home, {subtree:true, childList:true, attributeFilter:['style']});
    scan();
}
document.addEventListener('viewshow', navigate, true);
window.addEventListener('hashchange', navigate);
window.addEventListener('resize', navigate);
navigate();
