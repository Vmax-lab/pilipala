"""离线归档回归。路径和候选使用虚构片名，发行映射与答案分别维护。"""
import csv
import json
import re
import runpy
from collections import Counter
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
rules = runpy.run_path(str(HERE.parents[2] / "plugin/plugins.v3/pilipala/rules.py"))
File, judge, memory_for = (rules[k] for k in ("File", "judge", "memory_for"))


def file(path):
    return File(path, 123456, "2026-11-01")


def tv(number, title, year, counts, aliases=(), genre=16, country="JP"):
    return dict(kind="episode", media_id=number, title=title, year=year, aliases=list(aliases),
                genre_ids=[genre], countries=[country],
                seasons={str(s): {str(e): number * 100000 + 1000 * s + e for e in range(1, count + 1)}
                         for s, count in enumerate(counts) if count})


def movie(number, title, year):
    return dict(kind="movie", media_id=number, title=title, year=year)


A = tv(900001, "云灯环线", 2013, [37, 25, 12, 22, 28], ["Cloud Loop", "雲灯環線"])
A["season_years"] = {"1": 2013, "2": 2017, "3": 2018, "4": 2020}


def run(path, candidates=(A,), memory=(), **evidence):
    entry = dict(candidates=list(candidates), **evidence)
    return judge([file(path)], {path: entry}, list(memory))[0]


def test_anime_protect():
    for name in ("S04E29", "S02E12-E13", "S01E00", "12.5", "OVA 01", "II - 03",
                 "Final Season EP02", "S03 Part 2 - 01", "S02E01 [34]", "S02E03 Special",
                 "SP01", "S05E01", "番外", "Season 2/云灯环线 S03E01"):
        row = run(f"云灯环线 {name}.mkv")
        assert row.action == "hold" and row.reason and not row.dest, row
    assert run("云灯环线 S00E07 OVA.mkv").season == 0
    assert run("云灯环线 S03E06 总集篇.mkv").episodes == (6,)
    assert run("云灯环线 S02E01 - Trailer.mkv").label == "trailers"
    assert run("云灯环线 S02E01 - CM 15s.mkv").action == "ignore"


def test_anime_versions():
    stems = ["1080p.BluRay.x265.FLAC", "1080p.WEB-DL", "v2.1080p.WEB-DL",
             "2160p.WEB-DL.HDR10", "Director’s Cut [BDRip]", "[简繁日内封][双音轨]"]
    sources = [file("云灯环线 S02E03 " + stem + ".mkv") for stem in stems]
    facts = {s.path: {"candidates": [A]} for s in sources}
    rows = judge(sources, facts, [])
    assert [r.label for r in rows] == ["BD 1080p", "WEB 1080p", "WEB v2 1080p",
                                       "WEB HDR10 2160p", "BD 导演版", "内封双音轨"], rows
    assert rows[0].dest == "云灯环线 (2013) [tmdbid=900001]/Season 02/云灯环线 S02E03 - BD 1080p.mkv"
    assert judge(sources[::-1], facts, [])[::-1] == rows
    other = file("云灯环线 S02E03 1080p.WEB-DL.mp4")
    facts[other.path] = {"candidates": [A]}
    assert all(r.action == "hold" for r in judge([sources[1], other], facts, []))


CATALOG = [
    A, movie(900005, "斑斓市 第1章", 2008), movie(900006, "镜树传 第2话", 2019),
    movie(900007, "逐影灯 剧场版 第2章", 2025), movie(900008, "海角环线 The Movie", 2020),
    tv(900009, "星屿纪", 1998, [0, 13]), tv(900010, "星屿纪", 2025, [0, 13, 12], ["潮汐来信", "青潮篇"]),
    tv(900011, "星屿纪 外传 潮汐来信", 2025, [0, 12]), tv(900012, "苍灯记", 2022, [0, 36]),
    tv(900013, "逆风之庭", 2024, [0, 12]), tv(900014, "潮砂录", 2024, [3, 10]),
    tv(900015, "云堤录", 2022, [0, 120, 24], country="CN"),
    tv(900016, "赤穹志", 2025, [0, 12, 12], country="CN"),
    tv(900017, "浮岛游记", 2021, [0, 24], country="CN"),
    tv(900005, "南窗长街", 2004, [0, 24], genre=18),
    tv(900018, "远岸事务所", 2019, [0, 12], genre=18),
    tv(900019, "漫画教室", 2020, [0, 12, 12], genre=18),
    tv(900020, "海岸线纪录片", 2018, [0, 10, 10], genre=99),
    tv(900021, "雾灯街", 2021, [0, 12], genre=18),
    tv(900022, "云堤录 真人版", 2026, [0, 12], genre=18)
]


def scenarios():
    with (HERE / "anime_cases.tsv").open(encoding="utf-8") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def lookup(path, raw_season, raw_episode, catalog):
    """Simulate complete candidate retrieval, retaining both remakes and the raw MP numbers."""
    matches = [(len(name), candidate) for candidate in catalog
               for name in [candidate["title"], *candidate.get("aliases", ())] if name in path]
    longest = max((length for length, _ in matches), default=0)
    candidates = [c for length, c in matches if length == longest]
    if "潮汐来信 -" in path:
        candidates = [c for c in candidates if "潮汐来信" in c.get("aliases", [])]
    entry = dict(candidates=candidates)
    plausible = [c for c in candidates if len(candidates) == 1 or str(c["year"]) in path]
    if len(plausible) == 1:
        item = plausible[0]
        entry["mp"] = dict(kind=item["kind"], media_id=item["media_id"], title=item["title"], year=item["year"],
                           season=None if raw_season == "-" else int(raw_season),
                           episodes=[] if raw_episode == "-" else list(map(int, raw_episode.split("-"))))
    return entry


def release_group(item, path):
    """Independently verified release schedules. No sample IDs or expected answers here."""
    seasons = item["seasons"]

    def ids(s, start=1, end=None):
        table = seasons[str(s)]
        return [table[str(i)] for i in range(start, (end or len(table)) + 1)]

    if item["media_id"] == A["media_id"]:
        if re.search(r"(?i)ova|oad", path) and not re.search(r"(?i)s00e|\+", path):
            return [*ids(0, 7, 7), *ids(0, 13, 19)]
        if "Specials/" in path:
            return ids(0)
        if "完结篇" in path or "Final Season SP" in path:
            return ids(0, 36, 37)
        if re.search(r"S04E(?:29|30)", path):
            return ids(4) + ids(0, 36, 37)
        if re.search(r"Part|后半|下半|クール|Cour", path):
            if re.search(r"(?:S03|Season 3|第三季)", path):
                return ids(3, 1 if re.search(r"\bE18|S03E19", path) else 13)
            if re.search(r"S04|Season 4|第四季|最终季|Final Season", path):
                return ids(4, 17)
        if re.search(r"\bIII\b", path):
            return ids(3)
        if re.search(r"\b(?:II|Ⅱ)\b", path) or "Track " in path:
            return ids(2)
        if re.search(r"(?<!\d)0?(?:2[6-9]|[3-7]\d|8[0-7])(?!\d|[pi])", path) and not re.search(r"S00E|S0E|/S\d+/", path):
            return ids(1) + ids(2) + ids(3) + ids(4)
        if re.search(r"Final Season|最终季|完结季", path):
            return ids(4)
    if item["title"] == "苍灯记":
        return ids(1, 25) if "III" in path else ids(1, 13, 24)
    if "新篇" in path:
        return ids(1, 13)
    if "青潮篇" in path:
        return ids(2)
    return []


def confirmed(path, entry):
    if len(entry["candidates"]) != 1:
        return entry
    item, = entry["candidates"]
    if item["kind"] != "episode":
        return entry
    schedule = release_group(item, path)
    if not schedule:
        return entry
    table = {str(i): [n] for i, n in enumerate(schedule, 1)}
    group = dict(id="release", season=1)
    if "完结篇" in path:
        group["position"] = 1 if "前篇" in path else 2
    return dict(entry, group=group, candidates=[dict(item, groups={"release": {"1": table}})])


def prior_rules(catalog):
    previous = [
        ("云灯环线 第12.5话 总集篇.mkv", 1),
        ("云灯环线 - 12.5 [Recap][1080P].mkv", 1),
        ("潮砂录 第0集 序章.mkv", 3),
    ]
    result = []
    for path, episode in previous:
        entry = lookup(path, "-", "-", catalog)
        item, = entry["candidates"]
        entry["correction"] = dict(kind="episode", media_id=item["media_id"], season=0, episodes=[episode])
        facts = {path: entry}
        verdict, = judge([file(path)], facts, [])
        rule = memory_for(file(path), facts, verdict)
        assert rule, verdict
        result.append(rule)
    return json.loads(json.dumps(result))


def replay(rows, verified, catalog=CATALOG):
    memory = prior_rules(catalog) if verified else []
    outputs = {}
    for row in rows:
        path = row["path"]
        entry = lookup(path, row["raw_season"], row["raw_episode"], catalog)
        if verified:
            entry = confirmed(path, entry)
        verdict, = judge([file(path)], {path: entry}, memory)
        outputs[row["id"]] = verdict
    return outputs


def correct(row, result):
    route = row["route"]
    if route in {"jp", "cn", "special", "tv"}:
        root = "series" if route == "tv" else "anime"
        return (result.action == "episode" and result.root == root and result.season == int(row["season"])
                and result.episodes == tuple(map(int, row["episode"].split("-"))))
    if route == "film":
        return result.action == "movie" and result.root == "movie"
    if route == "extra":
        return result.action == "extra" and f"/{result.label}/" in result.dest
    return result.action == ("hold" if route == "review" else "ignore") and not result.dest


def test_anime_corpus():
    rows = scenarios()
    before = deepcopy(CATALOG)
    assert len(rows) == len({r["path"] for r in rows}) == 248
    for verified in (False, True):
        actual = replay(rows, verified)
        assert replay(rows[::-1], verified) == actual
        mistakes = []
        for row in rows:
            result = actual[row["id"]]
            assert result.path == row["path"]
            if not correct(row, result):
                if verified or result.action != "hold" or row["family"] in {"字幕组", "普通剧"}:
                    mistakes.append((row["id"], result))
        assert not mistakes, mistakes
        if verified:
            assert Counter(r.action for r in actual.values()) == {
                "episode": 179, "movie": 12, "extra": 12, "hold": 23, "ignore": 22}
        else:
            for n in (56, 70, 117, 124, 133, 136, 137, 170, 171, 175):
                assert actual[f"B{n:03d}"].action == "hold"
            assert sum(r.action == "episode" for r in actual.values()) >= 100
    assert CATALOG == before


def test_anime_late_version():
    path = "云灯环线 S02E03 1080p.BluRay.mkv"
    late = run(path, late_version=True)
    assert (late.action, late.media_id, late.season, late.episodes) == ("hold", 900001, 2, (3,))
    assert not late.dest and late.reason == "这一集已经有了，另一个版本等你决定"
    choice = dict(kind="episode", media_id=900001, season=2, episodes=[3], accept_version=True)
    accepted = run(path, late_version=True, correction=choice)
    assert accepted.action == "episode"
    facts = {path: dict(candidates=[A], late_version=True, correction=choice)}
    assert memory_for(file(path), facts, accepted) is None
    film = CATALOG[1]
    f = run("斑斓市 第1章 (2008).mkv", [film], mp=film, late_version=True)
    assert f.action == "hold" and f.kind == "movie" and not f.dest


def test_anime_memory():
    path = "发行/星组/[星组] 云灯环线 S2 - 26 [WEB].mkv"
    third = path.replace("26", "28")
    choice = dict(kind="episode", media_id=A["media_id"], season=2, episodes=[1])
    entry = dict(candidates=[A], correction=choice)
    facts = {path: entry}
    start, = judge([file(path)], facts, [])
    ids = A["seasons"]["2"]
    mapping = {str(25 + int(n)): [value] for n, value in ids.items()}
    rule = json.loads(json.dumps(memory_for(file(path), facts, start, mapping)))
    assert run(path, memory=[rule]) == start
    assert run(third, memory=[rule]).episodes == (3,)
    assert run(third, memory=[memory_for(file(path), facts, start)]).action == "hold"
    for other in (path.replace("26", "38"), third.replace("星组", "雪组"), third.replace("发行/", ""),
                  third.replace("WEB", "BD"), third.replace("云灯环线", "Cloud Loop"),
                  third.replace("S2", "S3"), third.replace(".mkv", ".mp4")):
        assert run(other, memory=[rule]).action == "hold", other
    for change in (dict(year=2021), dict(media_id=88888)):
        assert run(path, [dict(A, **change)], memory=[rule]).action == "hold"
    assert run(third.replace("28", "03"), memory=[rule]).episodes == (3,)
    changed = deepcopy(A)
    changed["seasons"]["2"]["3"] = 123
    assert run(third, [changed], memory=[rule]).action == "hold"
    different = deepcopy(rule)
    different["mapping"]["28"] = rule["mapping"]["29"]
    assert run(third, memory=[different, rule]).action == "hold"
    assert run(third, memory=[different, rule], correction=choice).episodes == (1,)
    assert memory_for(file(path), facts, start, {"26": [ids["3"]]}) is None


def test_anime_original_episode_ids():
    group = dict(id="g", season=7)
    path = "云灯环线 OVA 01.mkv"
    special = A["seasons"]["0"]

    def grouped(*ids, combined=False, memory=()):
        item = dict(A, groups={"g": {"7": {"1": list(ids)}}})
        return run(path, [item], group=dict(group, combined=combined), memory=memory)

    assert grouped(special["7"]).episodes == (7,)
    assert grouped(special["7"], special["13"], combined=True).action == "hold"
    assert grouped(special["13"], special["14"]).action == "hold"
    assert grouped(special["13"], special["14"], combined=True).episodes == (13, 14)
    assert grouped(special["13"], A["seasons"]["1"]["14"], combined=True).action == "hold"
    for malformed in ((), (None,), (12345,), (special["7"], special["7"])):
        assert grouped(*malformed).action == "hold"
    assert run(path, group=group).action == "hold"
    assert run("云灯环线 S02E01.mkv", [dict(A, genre_ids=[])]).action == "hold"
    assert run("云灯环线 S02E01.mkv", [dict(A, seasons={})]).action == "hold"


def test_anime_identity():
    normal = "云灯环线 S02E01.mkv"
    wrong = dict(A, media_id=888888, year=2019)
    for candidates, path in (([A, wrong], normal), ([A], "云灯环线 (1990) S02E01.mkv"),
                             ([A], "其他剧 [tmdbid=900001] S02E01.mkv"),
                             ([A], "云灯环线 [tmdbid=800000] S02E01.mkv"),
                             ([dict(A, existing_roots=["series", "anime"])], normal)):
        assert run(path, candidates).action == "hold"
    assert run("云灯环线 (2019) S02E01.mkv", [A, wrong]).media_id == 888888
    assert run(normal, mp=wrong).action == "hold"
    assert run(normal, error="incomplete").action == "hold"
    old = dict(A, existing_roots=["series"], existing_dir="旧名 (2013) [tmdbid=900001]")
    row = run(normal, [old])
    assert row.root == "series" and row.dest == "旧名 (2013) [tmdbid=900001]/Season 2/云灯环线 - " + normal
    assert run("云灯环线 OVA 01.mkv", correction=dict(kind="episode", media_id=900001,
                                                   season=0, episodes=[99])).action == "hold"
    for change in (dict(season=True), dict(episodes=[0]), dict(episodes=[1, 2, 3]), dict(media_id=900099)):
        choice = dict(kind="episode", media_id=900001, season=0, episodes=[1])
        choice.update(change)
        assert run(normal, correction=choice).action == "hold"


def test_anime_paths():
    name = "云灯环线 S01E01.mkv"
    for prefix in ("./", "/", "../", "包//", ".hide/", "包/../", "包\\", "包%2f/", "包?/",
                   "＼/", "／/", "包\u202e/", "包\x00/", "a" * 300 + "/"):
        assert run(prefix + name).action == "hold"
    assert run(name, [dict(A, title="../恶意", aliases=["云灯环线"])]).action == "hold"
    assert run(name, [dict(A, existing_roots=["series"], existing_dir="../恶意")]).action == "hold"
    for path in ("云灯环线 1920x1080.mkv", "云灯环线 10bit AAC 5.1.mkv", "云灯环线 2020.mkv",
                 "云灯环线 S01E01-E02-E03.mkv", "云灯环线 S01E01E03.mkv",
                 "云灯环线 S01E01E02E03.mkv", "云灯环线 S01E01-03.mkv"):
        assert run(path).action == "hold", path
    paths = [file("云灯环线 S01E01-E02 BD.mkv"), file("云灯环线 S01E02 WEB.mkv")]
    assert all(v.action == "hold" for v in judge(paths, {p.path: {"candidates": [A]} for p in paths}, []))


def test_release_boundaries():
    # R1. A marker may itself carry a release revision. Names take precedence over markers.
    for mark in ("NCEDv2", "[NCOPv2]", "[CMv2]", "[TVCM]", "預告", "予告編", "幕後", "先导片",
                 "MV", "PVv2", "SPOT", "主题曲", "15sCM", "NC-OP", "Creditless Ending"):
        v = run(f"云灯环线 S01E01 {mark}.mkv")
        assert v.action in {"ignore", "hold", "extra"}, (mark, v)
    for title in ("CM Girl", "CMYK", "OPERA", "Space Station", "Trailer Park", "Sample Days"):
        assert run(f"{title} S01E01v2.mkv", [dict(A, title=title)]).label == "v2", title
    mp = dict(kind="episode", media_id=A["media_id"], season=1, episodes=[1])
    group = dict(id="g", season=0)
    # R2 and R4. A directory alone cannot select a release mapping.
    for token, season, episode in (("S03_Part2_01", 3, 11), ("/Season 03/Part2_01", 3, 11),
                                   ("S03E01 後半", 3, 11), ("/Season 00/OVA01", 0, 7),
                                   ("/Season 00/SP01", 0, 7), ("/Season 00/OAD01", 0, 7)):
        path = "云灯环线" + ("" if token.startswith("/") else " ") + token + ".mkv"
        original = A["seasons"][str(season)][str(episode)]
        candidate = dict(A, groups={"g": {"0": {"1": [original]}}})
        assert run(path, [candidate], mp=mp).action == "hold", path
        v = run(path, [candidate], mp=mp, group=group)
        assert (v.season, v.episodes) == (season, (episode,)), v
    assert run("云灯环线/Season 00/07.mkv").episodes == (7,)
    # R3. Do not harvest a single bare number from an incomplete or ambiguous range.
    for suffix in ("S01E01a", "S01E01b", "S01E01-12合集", "S01E01 第2部", "S01E01 Part_2",
                   "S01E01 (下)", "S01E01 [上]", "S01E01 先行版", "前篇 01", "特别节目 01"):
        assert run(f"云灯环线 {suffix}.mkv", mp=mp).action == "hold", suffix
    for subpath in ("Season 01/01-12合集", "Season 01/第01集(下)", "另一部 S01E01",
                    "S01-S04/01", "S01-S04 Complete/01", "S02-S03/S01/01"):
        assert run(f"云灯环线/{subpath}.mkv", mp=mp).action == "hold", subpath
    for name in ("云灯环线S01E03", "云灯环线第一季第3话", "云灯环线/第一季/第3話"):
        assert run(name + ".mkv").episodes == (3,), name
    # R5. An explicit second number must agree with the default episode ID, even on recaps.
    table = {"1": [A["seasons"]["1"]["1"]], "26": [A["seasons"]["2"]["1"]], "27": [A["seasons"]["2"]["2"]]}
    candidate = dict(A, groups={"g": {"0": table}})
    for number in (26, 27):
        v = run(f"云灯环线 S02E01 [{number}] 总集篇.mkv", [candidate], group=group)
        if number == 26:
            assert (v.season, v.episodes) == (2, (1,))
        else:
            assert v.action == "hold"
