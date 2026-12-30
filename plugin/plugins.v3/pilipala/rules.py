"""Pure intake decisions. A release number becomes a default episode only with evidence."""
import re
import unicodedata
from collections import defaultdict
from datetime import date
from typing import NamedTuple, Optional


class File(NamedTuple):
    path: str
    size: int
    mtime: str


class Verdict(NamedTuple):
    path: str
    action: str
    kind: str = ""
    media_id: int = 0
    root: str = ""
    season: Optional[int] = None
    episodes: tuple = ()
    dest: str = ""
    label: str = ""
    reason: str = ""


class _Hold(Exception):
    pass


def _require(ok, why):
    if not ok:
        raise _Hold(why)


_FULLWIDTH = str.maketrans(':/\\?*"<>|', '：／＼？＊＂＜＞｜')


def _fold_path(text):
    # NFKC must not turn an in-name fullwidth slash into a directory separator.
    return "/".join(unicodedata.normalize("NFKC", p).replace("/", "／") for p in text.split("/"))


def _normal(text):
    return _fold_path(text).translate(str.maketrans("【】", "[]")).casefold()


def _safe(path, source=False):
    for part in path.split("/"):
        name = _normal(part)
        if source:
            name = re.sub(r"(?<!\S)#(?=\d{1,4}\b)", "", name)
        _require(name and not name.startswith(".") and name == name.strip() and not name.endswith(".")
                 and name not in {"@recycle", "@eadir", "extrafanart", "／", "\\"} and len(part.encode()) <= 255
                 and not re.search(r'[\\?:*"<>|]', part)
                 and not re.search(r'[\x00-\x1f\x7f-\x9f#]|%[\da-f]{2}', name)
                 and not any(unicodedata.category(x) == "Cf" for x in name),
                 "路径包含不安全的名称或超长字段。")


def _int(value, minimum=1):
    return type(value) is int and value >= minimum


def _word(pattern, text):
    return re.search(r"(?<![a-z0-9])(?:" + pattern + r")(?=v\d+|[^a-z]|$)", text)


# Only complete tokens can describe a file. "The Interview" and "CM騒動" are
# episode titles. A dedicated folder, [Interview], NCED2 or "- Trailer" is evidence.
_MARKERS = (
    ("ignore", r"bdmenu|(?:top *)?menu|(?:tv *)?cm(?: *collection)?|sample|scans?|菜单|菜單|样片|樣片|广告片|廣告片|\d+s *cm"),
    ("trailers", r"pv|trailers?|teasers?|promos?|(?:tv *)?spot|预告片?|預告片?|予告編?|先行映像|先导片|先導片"),
    ("featurettes", r"nc *(?:op|ed)(?: *[&+] *nc *(?:op|ed))*|creditless *(?:opening|ending|op|ed)|无字幕片[头尾]"),
    ("interviews", r"interviews?|(?:声优|聲優)?(?:访谈|訪談)"),
    ("behind the scenes", r"behind *the *scenes|making *of|幕[后後](?:制作|製作)?"),
    ("extras", r"bonus|extras?|featurettes?|op|ed|mv|花絮|主题曲|主題曲"),
)


_FIELD_MARKERS = (
    ("trailers", r"previews?|先行 *pv|宣[传傳]片|pv集"),
    ("featurettes", r"ノンクレジット *(?:op|ed)|片[头頭尾]曲?"),
    ("extras", r"bonus *videos?"),
    ("unresolved", r"(?:映像)?特典(?:映像|动画|動画)?|pv *[+&] *cm|cm *[+&] *pv"),
)
_FRAMES = r"(?<!\d)\d{1,3}(?:\.\d+)?\s*(?:fps|帧|幀)(?![a-z0-9])"
_PIXELS = re.compile(r"(?<![a-z0-9])(?:\d{3,4}[pi]|\d{3,5}x\d{3,5})(?![a-z0-9])")
_TECH = re.compile(_FRAMES + "|" + _PIXELS.pattern + r"|(?<![a-z0-9])(?:\d+bit|\d+min|4k|hd|"
                   r"web(?:[. _-]?dl|rip)?|bd(?:rip)?|blu[. _-]?ray|[hx]\.?26[45]|av1|hevc|avc|jp|"
                   r"(?:aac|flac|dts|ddp?|ac-?3|opus)(?:x\d+|[. _-]?\d\.\d)?)(?![a-z0-9])")
_MARKED_NUMBER = r"(?: *(?:ep?)? *\d+s?(?: +\d+)?)?(?: *v\d+)?"


def _marker(value, field=False):
    value = re.sub(r"[(). _-]+", " ", _TECH.sub(" ", value)).strip()
    value = re.sub(r"^(?:剧场版|劇場版)\s*", "", value)
    for label, pattern in (_MARKERS + _FIELD_MARKERS if field else _MARKERS):
        if re.fullmatch(r"(?:" + pattern + ")" + _MARKED_NUMBER, value):
            return label
    return ""


def _purpose(text):
    directory, _, leaf = text.rpartition("/")
    tags = re.findall(r"\[([^]]+)\]", leaf)
    labels = [_marker(v, field=True) for v in tags + directory.split("/")]
    # In [NCED_EP05], EP05 says which episode owns the ending.
    numbered = re.sub(r"\[([^]]+)\]", lambda m: _blank(m) if _marker(m[1]) else m[0], leaf)
    explicit = _EXPLICIT.search(numbered) or _CHAPTER.search(numbered)
    number = explicit or _BARE.search(_NO_NUMBER.sub(_blank, _SEASON.sub(_blank, numbered)))
    plain = re.sub(r"\[[^]]*\]", _blank, leaf)
    if not explicit and _marker(plain):
        number = None
    if number:
        labels.append(_marker(_SEASON.sub(" ", plain[:number.start()])))
    tail = plain[number.end():].strip() if number else plain
    label = _marker(tail)
    if label and number and tail == "menu":
        label = ""
    if label and number and tail in {"trailer", "interview", "cm", "pv", "op", "ed"}:
        raise _Hold("附加标记可能是集名，请核实。")
    if not label and number and _TECH.search(tail):
        leading = re.split(r"[. _()-]+", tail.strip(" ._-()"), maxsplit=1)[0]
        _require(not _marker(leading), "附加标记和技术参数混在一起，请核实。")
    labels.insert(0, label)
    if "ignore" in labels:
        _require(not number, "菜单、样片或广告与集号并存，请核实。")
        return "ignore"
    distinct = set(labels) - {"", "extras"}
    _require(len(distinct) <= 1, "附加标记不一致。")
    if distinct:
        return distinct.pop()
    if "extras" in labels:
        return "extras"
    _require(not re.search(r"(?<![^\W_])(?:nc[. _-]*(?:op|ed)|(?:pv|op|ed|cm)\d+)(?:v?\d+)?(?![^\W_])", leaf),
             "附加标记不明确。")
    return ""


def _title_text(stem, candidate):
    def normalized(names):
        return {" ".join(_normal(name.replace("/", "／")).split()) for name in names if name}

    official = normalized([candidate["title"], *candidate.get("names", [])])
    exact = official | normalized(candidate.get("aliases", []))
    # Old recordings stored translated names together with aliases.
    bases = official if candidate.get("names") else exact
    tokens = re.compile(r"[a-z0-9]+|[^\W_]")
    roots = {tuple(tokens.findall(n)) for n in bases}
    formal = {tuple(tokens.findall(n)) for n in official}
    # A localized bilingual name may print the separator as × instead of a spaced x.
    formal.update(tuple(tokens.findall(n.replace("×", " x "))) for n in official if "×" in n)
    widths = {len(words) for words in formal if words}

    def complete(words):
        return words in formal or any(words[:i] in formal and words[i:] in formal
                                      for i in widths if i < len(words))

    patterns = []
    for name in sorted(exact, key=lambda n: (-len(n), n)):
        parts = [re.escape(x) for x in tokens.findall(name)]
        if parts:
            patterns.append(r"\s+".join(map(re.escape, name.split())))
            patterns.append(r"(?:[^\w/]|_)*".join(parts))
    spans = {}
    pending = []

    def mark(match):
        spans[match.span()] = " ".join(match[0].split()) in exact
        found = list(tokens.finditer(match[0]))
        words = tuple(part[0] for part in found)
        if candidate.get("kind") == "episode" and not complete(words):
            # Keep a season attached to a title alias. An unnumbered arc needs a mapping.
            for cut in range(len(words) - 1, 0, -1):
                if words[:cut] in roots or complete(words[:cut]):
                    start = found[cut].start()
                    if not _SEASON.fullmatch(match[0][start:found[-1].end()]):
                        pending.append((match.start() + start, match.start() + found[-1].end()))
                    return " " * start + match[0][start:]
        return _blank(match)

    if patterns:
        pattern = r"(?<![^\W_])(?:" + "|".join(patterns) + r")(?=[\W_]|$|第|s\d{1,3}e\d)"
        stem = re.sub(pattern, mark, stem)
    return stem, spans, pending


def _encloses(spans, other):
    if tuple(spans) == other:
        return True  # Identical title evidence still needs a distinguishing year or ID.
    for a, b in other:
        if not any(literal and start <= a and b <= end and (start, end) != (a, b)
                   for (start, end), literal in spans.items()):
            return False
    return True


def _titles(stem, candidates, override):
    """A literal enclosing title may disambiguate a suffix. Never fall back after a year conflict."""
    matches = [(c, *_title_text(stem, c)) for c in candidates]
    if not override:
        # A movie may match just one translation. Keep longer and crossing titles as contrary evidence.
        series = [spans.keys() for c, _, spans, _ in matches if c.get("kind") == "episode"]
        matches = [(c, text, spans, pending) for c, text, spans, pending in matches
                   if not (c.get("kind") == "movie" and any(spans.keys() <= s for s in series)
                           and (_SEASON.search(text) or _EXPLICIT.search(text) or _CHAPTER.search(text)))]
    ranges = {tuple(spans) for _, _, spans, _ in matches if spans}
    for candidate, text, spans, pending in matches:
        if override or (spans and all(_encloses(spans, other) for other in ranges)):
            yield candidate, text, pending


_ID = re.compile(r"(?<![a-z])tmdb(?:id)?[ =_-]+(\d+)\b")
_YEAR = re.compile(r"(?<![a-z0-9])((?:19|20)\d\d)(?![a-z0-9])")
_DIGITS = "零一二三四五六七八九"
_NUM = r"[\d零〇一二两三四五六七八九十百]+"
_SEASON = re.compile(r"(?<![a-z0-9])s(?:eason)?[ ._-]*(\d{1,3})(?!\d)|第 *(" + _NUM +
                     r") *[季期]|(?<!\d)(\d{1,3})(?:st|nd|rd|th)[. _-]+season\b|(?<!\w)(\d{1,2})(?=x\d{1,3}\b)")
_SEASONS = re.compile(r"(?<![a-z0-9])s(\d{1,3})[-~]s(\d{1,3})(?!\d)")
_BUNDLE = re.compile(_SEASONS.pattern + r"|\[\d+[-~]\d+[^]]*\]")
_SEGMENT = re.compile(r"(?<![a-z0-9])(?:i{2,3}|iv|vi{0,3}|(?:the[ ._-]*)?final[ ._-]*season|(?:part|cour|pt)[. _-]*(?:\d+|[iv]+)"
                      r"|\d+(?:st|nd|rd|th)[. _-]*cour|track)(?![a-z0-9])|最终季|最終季|完结季|[上下后後前]半|"
                      r"クール|新篇|续篇|第" + _NUM + r"部")
_SPECIAL = r"(?<![a-z])(?:ova|oad|ona|specials?|sps?|iv)(?=ep?\d+|v\d+|[^a-z]|$)|" \
           r"(?<![^\W_])(?:特[别別](?:篇|編|节目|節目)?|特典|[总總]集篇|番外篇?|完结篇|[前后後]篇|序章|recap)(?![^\W_])"


def _number(text):
    text = text.replace("〇", "零").replace("两", "二")
    if text.isdecimal():
        return int(text)
    for unit, factor in (("百", 100), ("十", 10)):
        if unit in text:
            left, right = text.split(unit)
            return (_number(left) if left else 1) * factor + (_number(right) if right else 0)
    return int("".join(str(_DIGITS.index(c)) for c in text))


def _season_numbers(text):
    return {_number(next(x for x in m.groups() if x)) for m in _SEASON.finditer(text)}


def _check_season_names(candidate, season):
    if not season:
        return
    for key, titles in (candidate.get("season_names") or {}).items():
        actual = int(key)
        if actual <= 0:
            continue
        if isinstance(titles, str):
            titles = [titles]
        for title in titles or ():
            for named in _season_numbers(_normal(title or "")):
                if actual != named and season in (actual, named):
                    raise _Hold("TMDB 的季号和片名里的季号对不上，请选一次")


def _season(text):
    directory, _, stem = text.rpartition("/")
    _require(not _BUNDLE.search(stem), "整季合集或范围不明确。")
    text = _BUNDLE.sub(" ", directory) + "/" + stem
    numbers = _season_numbers(text)
    _require(len(numbers) <= 1, "文件与目录的季号冲突。")
    season = next(iter(numbers), None)
    for first, last in _SEASONS.findall(directory):
        _require(season is not None and int(first) <= season <= int(last), "多季合集里缺少唯一的季号。")
    return season


def _identity(c):
    return c["kind"], c["media_id"]


def search_year(stem, title):
    """Exclude the search title, TMDB IDs and episode numbers before narrowing a broad query."""
    text, _, _ = _title_text(_normal(stem), {"title": title})
    years = set(_YEAR.findall(_outside_episodes(_ID.sub(_blank, text))))
    return int(years.pop()) if len(years) == 1 else None


def _named_arc(candidate, text, spans, season, mp):
    """An alias may add an arc. Require its full season name and an independent SxxExx on the file."""
    leaf = text.rsplit("/", 1)[-1]
    code = re.search(r"(?<![a-z0-9])s(\d{1,3})e(\d{1,4})(?![a-z0-9])", leaf)
    if (not season or not code or int(code[1]) != season or 16 not in candidate.get("genre_ids", ())
            or not mp or mp.get("season") != season or tuple(mp.get("episodes") or ()) != (int(code[2]),)):
        return

    def words(name):
        return re.sub(r"[. _-]+", " ", _normal(name)).strip()

    aliases = defaultdict(set)
    for key, labels in (candidate.get("season_names") or {}).items():
        for label in [labels] if isinstance(labels, str) else labels or ():
            if label:
                aliases[words(label)].add(key)
    for start, end in spans:
        arc = words(text[start:end])
        if (not re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*", arc) or aliases[arc] != {str(season)}
                or _SEGMENT.search(arc) or re.search(_SPECIAL, arc) or _purpose(arc)):
            return
        text = text[:start] + " " * (end-start) + text[end:]
    return text


def _candidates(stem, entry, override):
    _require(not entry.get("retry"), "上游资料未取全，请稍后重试。")
    tags = set(map(int, _ID.findall(stem)))
    _require(len(tags) <= 1, "作品编号冲突。")
    found = []
    for candidate, text, pending in _titles(stem, entry["candidates"], override):
        kind, mid = _identity(candidate)
        if (tags and mid not in tags) or (override and mid != override["media_id"]):
            continue
        if override and override["kind"] != "extra" and kind != override["kind"]:
            continue
        text = _ID.sub(_blank, text)
        season = _season(text)
        if pending and not override:
            verified = _named_arc(candidate, text, pending, season, entry.get("mp"))
            if verified is not None:
                text, pending = verified, []
        years = set(map(int, _YEAR.findall(_outside_episodes(text))))
        allowed = {candidate["year"], candidate.get("season_years", {}).get(str(season))}
        # The complete catalog title may contain a number that the host parsed as a year.
        if years - allowed or (not override and entry.get("search_year") and entry["search_year"] not in years):
            continue
        found.append((candidate, text, season, bool(pending)))
    return found


def _choose(stem, entry, override, memory, extension):
    _require(not entry.get("error") or override, "上游资料未取全或同名候选过多，请核对。")
    found = _candidates(stem, entry, override)
    if len(found) > 1 and memory and not override:
        # Only an exact scope can disambiguate. Validate the IDs and air date in _resolve.
        found = [row for row in found if row[0]["kind"] == "episode" and
                 _in_scope(row[0], _release(stem, row[1]), extension, memory)]
    _require(len(found) == 1, "作品、标题或年份尚未唯一确定。")
    candidate, text, season, pending = found[0]
    kind, mid = _identity(candidate)
    _require(kind in ("episode", "movie") and _int(mid) and _int(candidate["year"], 1888),
             "候选类型、编号或首年不完整。")
    _safe(candidate["title"].translate(_FULLWIDTH))
    if entry.get("mp") and not override:
        _require(_identity(entry["mp"]) == (kind, mid), "整理器识别的作品与候选冲突。")
    return candidate, text, season, pending


def _location(candidate, title):
    movie = candidate["kind"] == "movie"
    genres = candidate.get("genre_ids")
    _require(movie or (isinstance(genres, list) and genres and all(_int(g) for g in genres)),
             "电视剧缺少完整的类型依据。")
    root = "movie" if movie else "anime" if 16 in genres else "series"
    existing = candidate.get("existing_roots", [])
    _require(isinstance(existing, list) and len(existing) <= 1 and
             (not existing or existing[0] == root or (root == "anime" and existing[0] == "series")),
             "同一作品的库归属冲突。")
    folder = candidate.get("existing_dir")
    if folder is not None:
        _require(existing and "/" not in folder and set(map(int, _ID.findall(_normal(folder)))) ==
                 {candidate["media_id"]}, "已有节目目录与作品编号不符。")
    else:
        folder = f'{title} ({candidate["year"]}) [tmdbid={candidate["media_id"]}]'
    return (existing[0] if existing else root), folder


# Keep offsets into the normalized source. Memory replaces only the release number,
# preserving its issuer, folder, alias, segment, version and extension.
class _Release(NamedTuple):
    keys: tuple
    local: tuple
    pattern: list


_AMOUNT = r"\d+(?:\.\d{1,2}(?!\d))?"
_EXPLICIT = re.compile(r"(?<![a-z])(?:ep(?:isode)?|e)[. _-]*(" + _AMOUNT +
                       r")(?:(?:[~-]e?|e)(" + _AMOUNT + r"))?(?!\d)|"
                       r"(?<![a-z0-9])\d{1,2}x(\d{1,3})(?!\d)")
_CHAPTER = re.compile(r"第(" + _AMOUNT + r"|" + _NUM + r")[集话話]")
_INTERVAL = re.compile(r"(\d+)\s*(?:[-~〜–—至到_+&,、|]|to|(?:\.\s*){2,})\s*(?:ep?|第)?\s*(\d+)")
_BARE = re.compile(r"(?<![^\W_])(" + _AMOUNT + r")(?:[-~](" + _AMOUNT +
                   r"))?(?=(?:v\d+|fin|end)\b|[\W_]|$)")
_HEIGHT = re.compile(r"360|480|540|720|1080|2160|4320")
_NO_NUMBER = re.compile(_FRAMES + "|" + _YEAR.pattern +
                        r"|\b(?:\d{3,5}x\d{3,5}|[hx][. ]?26[45]|aac|dts|ddp?|flac|av1|vol|disc|cd|repack)"
                        r"(?:[. _-]*\d(?:\.\d)?)?\b|\b[0-9a-f]{8}\b|(?<!\d)[257]\.1\b")


def _blank(match):
    return " " * len(match[0])


def _outside_episodes(text):
    # Keep offsets intact so a year in a marked episode cannot choose a remake.
    return _CHAPTER.sub(_blank, _EXPLICIT.sub(_blank, text))


def _key(raw):
    if "." in raw:
        left, right = raw.split(".")
        return str(int(left)) + "." + right
    return str(_number(raw))


def _release(stem, text):
    leaf = text.rsplit("/", 1)[-1]
    _require(not re.search(r"合集|全集|合辑|先行版|[(\[\s][上下][)\]]|(?:集|话|話)[上下]$|"
                           r"(?<![a-z])e(?:p)?\d+[a-d](?![a-z])", leaf),
             "范围或分片不明确。")
    clean = _TECH.sub(_blank, leaf)
    outside = _outside_episodes(clean)
    clean = _NO_NUMBER.sub(lambda m: _blank(m) if outside[m.start():m.end()] == m[0] else m[0], clean)
    clean = _SEGMENT.sub(_blank, clean)
    # Inspect both endpoints before the token matcher can backtrack to a single number.
    spans = list(_INTERVAL.finditer(_SEASON.sub(_blank, clean)))
    for span in spans:
        _require(int(span[2]) == int(span[1]) + 1 and
                 re.match(r"(?:v\d+|end|fin)?(?:[\W_]|$)", clean[span.end():]),
                 "编号区间不完整或超过相邻两集。")
    clean = re.sub(r"第" + _NUM + "クール", _blank, clean)
    explicit = list(_EXPLICIT.finditer(clean))
    clean = _EXPLICIT.sub(_blank, clean)
    clean = _SEASON.sub(_blank, clean)
    chapters = list(_CHAPTER.finditer(clean))
    clean = _CHAPTER.sub(_blank, clean)
    if explicit and re.search(r"(?<![a-z0-9])s0+e\d+", leaf):
        clean = re.sub(r"[总總]集篇\s+\d{1,2}(?![.\d])", _blank, clean)
    clean = re.sub(_SPECIAL, _blank, clean)
    bare = list(_BARE.finditer(clean))
    for token in bare:
        if any(_HEIGHT.fullmatch(n) for n in token.groups() if n):
            _require(re.search(r"(?:^|\s)-\s*$", leaf[:token.start()]) and _PIXELS.search(leaf[token.end():]),
                     "裸号与画质数字相同，缺少独立的发行号和画质标记。")
    others = chapters + bare
    _require(len(explicit) <= 1 and len(others) <= 1, "存在多组集号，需核对编号关系。")
    local = ()
    if explicit and others:
        local = tuple(int(n) for n in explicit[0].groups() if n)
    if not (explicit or others):
        return _Release((), (), [stem])
    match = (others or explicit)[0]
    parts = [i for i, x in enumerate(match.groups(), 1) if x is not None]
    if spans:
        _require(len(spans) == 1 and len(parts) == 2 and spans[0].span() ==
                 (match.start(parts[0]), match.end(parts[-1])), "不能只选取区间中的一集。")
    keys = tuple(_key(match[i]) for i in parts)
    start = len(stem) - len(leaf)
    pattern = [stem[:start + match.start(parts[0])], stem[start + match.end(parts[-1]):]]
    return _Release(keys, local, pattern)


def _index(candidate):
    index = {}
    for s, table in candidate["seasons"].items():
        _require(str(int(s)) == s and int(s) >= 0 and isinstance(table, dict), "季表无效。")
        for e, identity in table.items():
            _require(str(int(e)) == e and int(e) >= 0 and _int(identity) and identity not in index,
                     "单集编号重复或缺失。")
            index[identity] = (int(s), int(e))
    return index


def _validate(season, episodes):
    _require(_int(season, 0) and len(episodes) in (1, 2) and all(_int(x) for x in episodes)
             and (len(episodes) == 1 or episodes[1] == episodes[0] + 1), "只支持同季正整数集号或相邻双集。")
    return season, tuple(episodes)


def _by_id(ids, index):
    _require(ids and len(ids) <= 2 and all(_int(i) and i in index for i in ids), "映射中的原单集已缺失。")
    seasons, episodes = zip(*(index[i] for i in ids))
    _require(len(set(seasons)) == 1, "合播文件跨季。")
    return _validate(seasons[0], episodes)


def _ids(candidate, season, episodes):
    _validate(season, episodes)
    table = candidate["seasons"].get(str(season), {})
    _require(all(str(e) in table for e in episodes), "默认季表里没有对应集。")
    return [table[str(e)] for e in episodes]


def _scope(c, release, extension):
    # Ignore only a revision next to the number. Keep the issuer, folders and edition.
    head, tail = release.pattern
    tail = re.sub(r"^([\]话話集)]?)[ ._-]*(?:\[v\d+\]|v\d+(?=[\W_]|$))", r"\1", tail)
    return [c["kind"], c["media_id"], c["year"], [head, tail], extension]


def _single(release):
    return (not release.local and len(release.keys) == 1 and release.keys[0].isdecimal()
            and int(release.keys[0]) > 0)


def _in_scope(candidate, release, ext, memory):
    if not _single(release):
        return False
    scope = _scope(candidate, release, ext)
    return any(rule["scope"] == scope for rule in memory)


def _date(value):
    try:
        result = date.fromisoformat(value)
        _require(result.isoformat() == value, "播出日期或核对日期不完整。")
        return result
    except (TypeError, ValueError):
        raise _Hold("播出日期或核对日期不完整。") from None


def _remembered(memory, candidate, entry, release, ext):
    if not _single(release):
        return None
    scope = _scope(candidate, release, ext)
    choices = set()
    for rule in memory:
        if rule["scope"] != scope:
            continue
        season, offset = rule["season"], rule["offset"]
        known = rule["ids"]
        _require(_int(season) and type(offset) is int and _int(rule["number"])
                 and str(rule["number"] - offset) in known, "记忆里的原号或季集缺失。")
        table = candidate["seasons"].get(str(season), {})
        _require(all(_int(i) and table.get(n) == i for n, i in known.items()),
                 "已记住的季表调换或移除了单集。")
        episode = int(release.keys[0]) - offset
        _require(episode > 0 and str(episode) in table, "按已记编法计算的集号不在这一季。")
        info = candidate.get("episode_details", {}).get(str(season), {}).get(str(episode), {})
        _require((_date(info.get("date")) - _date(entry.get("today"))).days <= 1,
                 "按已记编法对应的集尚未播出，请核对是否有插播。")
        choices.add((season, (episode,)))
    _require(len(choices) <= 1, "已有编法对这条来件的季集判断冲突。")
    return next(iter(choices), None)


def _continuous(seasons, episodes):
    # A global number is unambiguous only if every regular season shares a gapless sequence.
    regular = {int(s): table for s, table in seasons.items() if s != "0"}
    if set(regular) == {1}:
        return 1
    _require(regular and len(episodes) == 1, "多季缺少明确的季号或映射。")
    end, result = 0, None
    for season, table in sorted(regular.items()):
        numbers = [int(e) for e in table]
        _require(season <= len(regular) and numbers and min(numbers) == end + 1
                 and max(numbers) == end + len(numbers), "各季编号不连续，需确认对应季。")
        end += len(numbers)
        if str(episodes[0]) in table:
            result = season
    _require(result is not None, "连续季表里没有对应集。")
    return result


def _group(c, group, keys, index):
    table = c["groups"][group["id"]][str(group["season"])]
    ids = []
    for key in keys:
        values = table.get(key)
        _require(isinstance(values, list) and (len(values) == 1 or
                 (group.get("combined") is True and len(values) == 2)), "组内位置缺失或合播关系尚未确认。")
        ids.extend(values)
    return _by_id(ids, index)


def _resolve(candidate, entry, release, text, season, memory, extension, pending):
    index = _index(candidate)
    override = entry.get("correction")
    if override:
        pair = _validate(override["season"], override["episodes"])
        _ids(candidate, *pair)
        return pair
    keys, local, _ = release
    position = (entry.get("group") or {}).get("position")
    if position is not None:
        exceptional = (keys == (entry["group"].get("number"),) and
                       (keys[0] == "0" or not keys[0].isdecimal()))
        _require(_int(position) and (not keys or exceptional), "所选特殊位置与文件集号冲突。")
        keys = (str(position),)
    _require(keys, "缺少可核对的集号。")
    if len(keys) == 2:
        _require(all(k.isdecimal() for k in keys) and int(keys[1]) == int(keys[0]) + 1, "发行区间不是相邻双集。")
    confirmed = _remembered(memory, candidate, entry, release, extension)
    if entry.get("group") is not None:
        grouped = _group(candidate, entry["group"], keys, index)
        _require(confirmed is None or confirmed == grouped, "剧集组与已确认的发行映射冲突。")
        confirmed = grouped
    if confirmed is not None:
        _require(not local or confirmed == (season, local), "季内号和发行号指向不同集。")
        return confirmed
    _check_season_names(candidate, season)
    _require(not pending and not local and not _SEGMENT.search(text), "分段或并列编号缺少已核映射。")
    markers = _BUNDLE.sub("", text)
    if re.search(_SPECIAL, markers) or "特典" in markers.rpartition("/")[0]:
        leaf = text.rsplit("/", 1)[-1]
        _require(season is not None and _EXPLICIT.search(leaf) and
                 ((season == 0 and _SEASON.search(leaf)) or (re.search(r"[总總]集篇", leaf) and
                                  not re.search(_SPECIAL, re.sub(r"[总總]集篇", "", markers)))),
                 "特别篇的发行号需核对原单集。")
    _require(all(k.isdecimal() for k in keys), "小数集缺少已核映射。")
    episodes = tuple(map(int, keys))
    mp = entry.get("mp")
    continuous = season is None and any(int(k) > 1 for k in candidate["seasons"])
    if season is None:
        season = _continuous(candidate["seasons"], episodes)
    # A trailing release number can be returned as the season with no episode.
    if mp and _int(mp.get("season"), 2) and not continuous and tuple(mp.get("episodes") or ()) == episodes:
        _require(mp["season"] == season, "整理器识别为后续季，季号不一致。")
    if mp and 16 not in candidate["genre_ids"]:
        _require(mp.get("season") in (None, season) and tuple(mp["episodes"]) == episodes,
                 "普通剧与整理器的识别结果不一致。")
    _ids(candidate, season, episodes)
    return season, episodes


def _version(stem, text):
    group = ""
    for name, masked in zip(stem.split("/"), text.split("/")):
        match = re.match(r"\[([^\[\]]+)\]", masked)
        if match and match[1].strip() and not re.match(r"\d|ma\d|bd|web|dvd|hevc|avc|x26|h26|ova|oad|sp\b", match[1]):
            group = name[1:match.end()-1]
            break
    tags = [group]
    for pattern, tag in ((r"bd(?:rip|remux)?|blu[. -]?ray", "BD"), (r"web(?:[. -]?(?:dl|rip))?", "WEB"),
                         (r"dvd(?:rip)?", "DVD")):
        if _word(pattern, text):
            tags.append(tag)
    _require(len(tags) <= 2, "同一文件有多个片源标记。")
    tags += [x.upper() for x in re.findall(r"\brepack\d*\b", text)]
    tags += re.findall(r"(?<![a-z])v\d+\b", text)
    if re.search(r"director['’]?s[. _-]*cut|导演版", text):
        tags.append("导演版")
    if "内封" in text and "双音轨" in text:
        tags.append("内封双音轨")
    elif "双音轨" in text or _word("dual[. _-]+audio", text):
        tags.append("双音轨")
    if _word("hdr10|hdr", text):
        tags.append(_word("hdr10|hdr", text)[0].upper())
    resolutions = set(re.findall(r"(?<!\d)(480|540|720|1080|2160|4320)p\b", text.replace("_", " ")))
    if _word("4k", text):
        resolutions.add("2160")
    _require(len(resolutions) <= 1, "清晰度标记冲突。")
    tags += [n + "p" for n in resolutions]
    return " ".join(filter(None, tags))


_LIVE = re.compile(r"真人[版剧劇]|(?<![a-z])(?:live[. _-]*action|drama)(?![a-z0-9])")
_ANIMATED = re.compile(r"动画版|動畫版|(?<![a-z])anime(?![a-z0-9])")
_EDITION = re.compile(r"(?<![a-z0-9])(?:hdr(?:10)?|uhd|dv|dvd(?:rip)?|bdremux|remux|complete)(?![a-z0-9])"
                      r"|全\d*集|年番|第" + _NUM + r"クール|[上下]半[部季]")


def _release_prefix(prefix, stem, entry):
    codes = entry.get("platforms")
    if codes:
        platform = "(?:" + "|".join(map(re.escape, codes)) + ")"
        web = r"web(?:[. _-]?dl|rip)?"
        pair = rf"(?<![^\W_])(?:{platform}[. _-]+{web}|{web}[. _-]+{platform})(?![^\W_])"
        # Blanking a title or bracket must not manufacture two adjacent release tags.
        prefix = re.sub(pair, lambda m: _blank(m) if m[0] == stem[m.start():m.end()] else m[0], prefix)
    # MP may not identify the group. Require the same terminal codec-group on file and folder.
    tail = re.search(r"(?<![a-z0-9])(?:[hx]\.?26[45]|av1|hevc|avc)-[a-z0-9][a-z0-9_-]*$", stem)
    if tail:
        prefix = re.sub(r"(?<![a-z0-9])" + re.escape(tail[0]) + r"(?= */)", _blank, prefix)
    return re.sub(r"(?<![a-z0-9])(?:ddp?|truehd)(?:[. _-]?\d\.\d)?[. _-]atmos(?![a-z0-9])", _blank, prefix)


def _check_title(path, stem, text, candidate, end, entry):
    # A type conflict counts even in a tag, alias, directory or episode title.
    conflict = _LIVE if 16 in candidate.get("genre_ids", []) else _ANIMATED
    extra = conflict.search(stem)
    if not extra and end:
        # Title matching preserves offsets. Ignore unrelated folders and bracketed metadata,
        # but keep the rest of any field in which a title was masked.
        original = _ID.sub(_blank, stem)

        def title_field(m):
            return _blank(m) if m[0] == original[m.start():m.end()] else m[0]

        text = re.sub(r"[^/]+(?=/)", title_field, text)
        text = re.sub(r"\[[^\[\]/]*\]", title_field, text)
        prefix = _release_prefix(_outside_episodes(text)[:end], stem, entry)
        for marker in (_EDITION, _SEGMENT, _SEASON, _TECH, _NO_NUMBER, _SPECIAL, _LIVE, _ANIMATED):
            prefix = re.sub(marker, _blank, prefix)
        if _marker(prefix.rsplit("/", 1)[-1]):  # NCED_EP05 names a bonus for episode 5.
            prefix = prefix[:prefix.rfind("/") + 1]
        extra = re.search(r"[^\W\d_][^\W_]*(?:[. _-][^\W_]+)*", prefix)
    if extra:
        source = _fold_path(path.rsplit(".", 1)[0])
        word = (source if len(source) == len(stem) else stem)[extra.start():extra.end()]
        raise _Hold(f"片名里还有“{word}”，请确认是不是这部")


def _video(path, stem, ext, entry, memory):
    override = entry.get("correction")
    if override is not None:
        _require(override and override["kind"] in ("episode", "movie", "extra") and _int(override["media_id"]),
                 "纠正的类型或作品编号无效。")
    candidate, text, season, pending = _choose(stem, entry, override, memory, ext)
    kind, mid = _identity(candidate)
    title = candidate["title"].translate(_FULLWIDTH)
    root, folder = _location(candidate, title)
    name = path.rsplit("/", 1)[-1]
    label = _purpose(text)
    episode = kind == "episode" and not label and not (override and override["kind"] == "extra")
    release = _release(stem, text) if episode else None
    episode_mark = _EXPLICIT.search(text) or _CHAPTER.search(text)
    known = override or (release and _in_scope(candidate, release, ext, memory))
    if not known:
        end = episode_mark.start() if episode_mark else None
        if release and release.keys:
            end = len(release.pattern[0])
        # An arc retained from a catalog alias is already checked by _resolve.
        _check_title(path, stem, text, candidate, None if pending else end, entry)
    _require(not pending or not label or override, "别名带有未核实的分段和附加标记。")
    if label == "unresolved":
        _require(override and override["kind"] == "extra", "特典或附加内容的用途待核。")
        label = "extras"
    if label == "ignore":
        return Verdict(path, "ignore", "ignore", reason="菜单、广告或样片无需整理。")
    if label or (override and override["kind"] == "extra"):
        _require(not override or override["kind"] == "extra", "附加内容不可强制归为正片。")
        if override:
            season = override.get("season")
            _require(not override.get("episodes"), "附加内容不能指定集号。")
        if season is not None:
            _require(_int(season, 0) and str(season) in candidate.get("seasons", {}), "附加内容归属季不存在。")
            folder += f"/Season {season:02d}" if root == "anime" else f"/Season {season}"
        label = label or "extras"
        return Verdict(path, "extra", "extra", mid, root, season, (), f"{folder}/{label}/{name}", label)
    leaf = text.rsplit("/", 1)[-1]
    if not known and stem.rsplit("/", 1)[-1] == leaf:
        _require(re.match(r"^[\W_]*(?:(?:ep?(?:isode)?|s(?:eason)?|ova|oad|sp|track)[. _-]*\d|第|\d)", _SEGMENT.sub(" ", leaf)),
                 "文件名未与节目目录的标题对应。")
    if kind == "movie":
        _require(override or ((entry.get("mp") or _YEAR.search(text) or _ID.search(stem))
                             and season is None and not _EXPLICIT.search(text)
                             and not _CHAPTER.search(text) and not re.search(_SPECIAL, text)),
                 "电影缺少识别依据或含剧集标记。")
        _require(not override or (override.get("season") is None and not override.get("episodes")),
                 "电影不能指定季集。")
        return Verdict(path, kind, kind, mid, root, dest=f"{folder}/{title} - {name}")
    prefix = text[:episode_mark.start()] if episode_mark else text
    _require(override or not re.search(r"剧场版|劇場版|\b(?:the[. _-]*)?movie\b", prefix),
             "剧场版须核对独立电影条目。")
    if not override and season is None and not entry.get("group") and re.search(r"[\u3400-\u9fff]篇(?![\u3400-\u9fff])", stem):
        _require(_title_text(stem, {"title": title, "names": candidate.get("names", [])})[1] or
                 _remembered(memory, candidate, entry, release, ext),
                 "篇章别名缺少对应季的依据。")
    season, episodes = _resolve(candidate, entry, release, text, season, memory, ext, pending)
    label = _version(_fold_path(path.rsplit(".", 1)[0]), text).translate(_FULLWIDTH)
    if root == "anime":
        serial = f"S{season:02d}" + "-".join(f"E{n:02d}" for n in episodes)
        suffix = f" - {label}" if label else ""
        dest = f"{folder}/Season {season:02d}/{title} {serial}{suffix}.{ext}"
    else:
        dest = f"{folder}/Season {season}/{title} - {name}"
    return Verdict(path, kind, kind, mid, root, season, episodes, dest, label)


def guard_version(verdict: Verdict, existing: bool, accept_version=False) -> Verdict:
    """The caller excludes files from the current batch when checking the library."""
    if verdict.action not in {"episode", "movie"} or existing is False or accept_version is True:
        return verdict
    subject = "这一集" if verdict.action == "episode" else "这部电影"
    return verdict._replace(action="hold", dest="", reason=subject + "已经有了，另一个版本等你决定")


def _one(file, facts, memory):
    path = file.path
    try:
        _safe(path, source=True)
        source, dot, ext = path.rpartition(".")
        stem, suffix = _normal(source), ext.casefold()
        entry = facts.get(path, {})
        if (entry.get("correction") or {}).get("kind") == "ignore":
            return Verdict(path, "ignore", "ignore", reason="管理员选择忽略。")
        if suffix in {"ass", "ssa", "srt", "vtt"}:
            _require(re.search(r"[._-](?:chs|cht|zh|ja|jpn|en)(?:[._-]|$)", stem),
                     "字幕缺少明确的片源或轨道。")
            return Verdict(path, "ignore", "ignore", reason="保留原字幕，按来源另行配对。")
        _require(suffix not in {"sup", "idx", "sub"}, "图片字幕待配对。")
        if suffix in {"part", "tmp", "crdownload", "ttf", "otf", "ttc", "jpg", "png", "bdmv"} or (
                suffix == "zip" and _word(r"fonts?", stem)) or (
                (suffix == "m2ts" or not entry.get("candidates")) and _purpose(stem) == "ignore"):
            return Verdict(path, "ignore", "ignore", reason="未完成或无需整理。")
        _require(not {"bdmv", "video_ts"}.intersection(stem.split("/")[:-1]), "原盘目录不按单集处理。")
        _require(dot and suffix in {"mkv", "mp4", "m4v", "avi", "ts", "mov", "wmv", "flv", "webm"},
                 "原盘或未识别文件，请核对。")
        row = _video(path, stem, ext, entry, memory)
        if row.action == "ignore":
            return row
        _safe(row.dest)
        return guard_version(row, entry.get("late_version", False),
                             (entry.get("correction") or {}).get("accept_version", False))
    except _Hold as error:
        return Verdict(path, "hold", reason=str(error))
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        return Verdict(path, "hold", reason="季集表或输入资料不完整。")


def _codec(path):
    tags = re.findall(r"(?<![a-z0-9])(?:x26[45]|h[. ]?26[45]|av1|hevc|avc|aac|flac|dts|opus)(?![a-z0-9])",
                      _normal(path))
    return " ".join(sorted({"AVC" if t.endswith("264") else "HEVC" if t.endswith("265") else t.upper()
                            for t in tags}))


def _slot(row):
    return row.root, _normal(row.dest.rsplit(".", 1)[0])


def _unique(rows):
    # Two extensions can still create the same STRM. Expand labels only on a collision.
    names, episodes = defaultdict(list), defaultdict(list)
    for i, row in enumerate(rows):
        if row.dest:
            names[_slot(row)].append(i)
            for episode in row.episodes or ((None,) if row.action == "movie" else ()):
                episodes[row.kind, row.media_id, row.season, episode].append(i)
    blocked = set()
    for indices in names.values():
        if len(indices) < 2:
            continue
        for i in indices:
            row = rows[i]
            tag = _codec(row.path) if row.root == "anime" and row.action == "episode" else ""
            if not tag:
                blocked.update(indices)
                break
            base, ext = row.dest.rsplit(".", 1)
            try:
                dest = base + (" " if row.label else " - ") + tag + "." + ext
                _safe(dest)
                rows[i] = row._replace(dest=dest, label=(row.label + " " + tag).strip())
            except _Hold:
                blocked.update(indices)
    names.clear()
    for i, row in enumerate(rows):
        if row.dest:
            names[_slot(row)].append(i)
    for indices in names.values():
        if len(indices) > 1:
            blocked.update(indices)
    for indices in episodes.values():
        if len(indices) > 1 and (any(not rows[i].label for i in indices) or
                                 len({rows[i].episodes for i in indices}) > 1):
            blocked.update(indices)
    for i in blocked:
        rows[i] = Verdict(rows[i].path, "hold", reason="同集版本、合播范围或本地文件名冲突。")
    return rows


def judge(files: list[File], facts: dict, memory: list[dict]) -> list[Verdict]:
    """One result per input, retaining input order. No storage or network access."""
    return _unique([_one(file, facts, memory) for file in files])


def _source(file, facts, memory=()):
    _safe(file.path, source=True)
    source, ext = file.path.rsplit(".", 1)
    stem = _normal(source)
    entry = facts[file.path]
    candidate, text, season, _ = _choose(stem, entry, entry.get("correction"), memory, ext)
    _require(candidate["kind"] == "episode" and not _purpose(text), "不是剧集。")
    return candidate, _release(stem, text), ext, text, season


def _eligible(entry, release, text, season):
    choice = entry.get("correction") or {}
    return (not entry.get("late_version") and not choice.get("accept_version") and
            season != 0 and choice.get("season") != 0 and _single(release) and
            not re.search(_SPECIAL, _BUNDLE.sub("", text)))


def _reading(file, facts):
    """The page may show a shared source number before a same-title choice is made."""
    _safe(file.path, source=True)
    stem = _normal(file.path.rsplit(".", 1)[0])
    entry = facts[file.path]
    options = set()
    for candidate, text, season, _ in _candidates(stem, entry, entry.get("correction")):
        if candidate["kind"] == "episode" and not _purpose(text):
            release = _release(stem, text)
            options.add(("-".join(release.keys), _eligible(entry, release, text, season)))
    return options.pop() if len(options) == 1 else ("", False)


def source_number(file: File, facts: dict) -> str:
    try:
        return _reading(file, facts)[0]
    except (_Hold, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return ""


def rememberable(file: File, facts: dict) -> bool:
    """Whether to offer the checkbox. A selected verdict is still required for memory_for."""
    try:
        return _reading(file, facts)[1]
    except (_Hold, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return False


def matches(file: File, facts: dict, rule: dict) -> bool:
    """For the preview list only. judge still checks dates, IDs, collisions and conflicts."""
    try:
        candidate, release, ext, _, _ = _source(file, facts, [rule])
        return _in_scope(candidate, release, ext, [rule])
    except (_Hold, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return False


def memory_for(file: File, facts: dict, verdict: Verdict):
    """Snapshot the entire confirmed season. The caller activates it after verifying the move."""
    if (verdict.action != "episode" or file.path != verdict.path or not _int(verdict.season)
            or len(verdict.episodes) != 1):
        return None
    try:
        entry = facts[file.path]
        candidate, release, ext, text, season = _source(file, facts)
        if not _eligible(entry, release, text, season):
            return None
        _require(_identity(candidate) == (verdict.kind, verdict.media_id), "作品不符。")
        _index(candidate)
        _ids(candidate, verdict.season, verdict.episodes)
        number = int(release.keys[0])
        return dict(scope=_scope(candidate, release, ext), number=number, season=verdict.season,
                    offset=number - verdict.episodes[0], ids=dict(candidate["seasons"][str(verdict.season)]),
                    title=candidate["title"], label=verdict.label)
    except (_Hold, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return None


def memory_preview(rule: dict) -> dict:
    """Describe the checked range without filling gaps or predicting an unverified landing."""
    offset, season, number = rule["offset"], rule["season"], rule["number"]
    intervals = []
    for n in sorted(int(k) for k in rule["ids"]):
        if n <= 0 or n + offset <= 0:
            continue
        if intervals and n == intervals[-1][1] + 1:
            intervals[-1][1] = n
        else:
            intervals.append([n, n])
    ranges = []
    for start, end in intervals:
        source, target = f"原号 {start + offset}", f"S{season:02d}E{start:02d}"
        if start != end:
            source += f" 至 {end + offset}"
            target += f" 至 E{end:02d}"
        ranges.append(f"{source} → {target}")
    head = f'{rule["label"]}《{rule["title"]}》'
    following = number + 1 - offset
    target = f"原号 {number+1} → S{season:02d}E{following:02d}"
    if str(following) not in rule["ids"]:
        target += "，尚未列入本季，届时再核"
    return {"scope": head + "，" + "，".join(ranges), "next": target}
