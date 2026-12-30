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
    assert run("云灯环线 S02E01 - CM 15s.mkv").action == "hold"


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
        # The selected first-season edition is supplied only for these known release formats.
        if not re.search(r"(?i)S\d|Season|第.+[季期]|1x|OVA(?!\])|OAD|(?<![a-z])SP|特别|完结|总集|Recap|Part", path):
            return ids(1)
    if item["title"] in ("云堤录", "赤穹志") and not re.search(r"第二季|Season 02", path):
        return ids(1)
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
    # A verified non-integer or zero source position is never extrapolated as a season rule.
    if "12.5" in path and ("总集篇" in path or "Recap" in path):
        schedule = [item["seasons"]["0"]["1"]]
        position = dict(position=1, number="12.5")
    elif "第0集 序章" in path:
        schedule = [item["seasons"]["0"]["3"]]
        position = dict(position=1, number="0")
    else:
        schedule = release_group(item, path)
        position = {}
    if not schedule:
        return entry
    table = {str(i): [n] for i, n in enumerate(schedule, 1)}
    group = dict(id="release", season=1, **position)
    if "完结篇" in path:
        group["position"] = 1 if "前篇" in path else 2
    return dict(entry, group=group, candidates=[dict(item, groups={"release": {"1": table}})])


def replay(rows, verified, catalog=CATALOG):
    outputs = {}
    for row in rows:
        path = row["path"]
        entry = lookup(path, row["raw_season"], row["raw_episode"], catalog)
        if verified:
            entry = confirmed(path, entry)
        verdict, = judge([file(path)], {path: entry}, [])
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
    if route == "ignore" and re.search(r"S\d+E\d+", row["path"]) and row["path"].endswith((".mkv", ".mp4")):
        return result.action == "hold" and not result.dest  # Episode plus ad/sample needs review.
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
                if verified or result.action != "hold" or row["family"] == "普通剧":
                    mistakes.append((row["id"], result))
        assert not mistakes, mistakes
        if verified:
            assert Counter(r.action for r in actual.values()) == {
                "episode": 179, "movie": 12, "extra": 12, "hold": 25, "ignore": 20}
        else:
            for n in (56, 70, 117, 124, 133, 136, 137, 170, 171, 175):
                assert actual[f"B{n:03d}"].action == "hold"
            assert sum(r.action == "episode" for r in actual.values()) >= 75
            assert all(actual[r["id"]].action == "hold" for r in rows if r["family"] == "字幕组")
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
    today = "2026-12-29"
    path = "发行/星组/[星组] 云灯环线 S2 - 29 [WEB].mkv"
    incoming = path.replace("29", "30")
    choice = dict(kind="episode", media_id=A["media_id"], season=2, episodes=[5])
    item = deepcopy(A)
    item["episode_details"] = {"2": {str(n): {"date": today} for n in range(1, 13)}}
    origin = dict(candidates=[item], correction=choice, today=today)
    facts = {path: origin}
    start, = judge([file(path)], facts, [])
    assert start.action == "episode"
    rule = json.loads(json.dumps(memory_for(file(path), facts, start)))
    assert rule["season"] == 2 and rule["offset"] == 24 and rule["number"] == 29
    assert rule["ids"] == item["seasons"]["2"]
    preview = rules["memory_preview"](rule)
    assert "原号 25 至 36" in preview["scope"] and "S02E01 至 E12" in preview["scope"]
    assert "星组" in preview["scope"] and "云灯环线" in preview["scope"]
    assert "S02E06" in preview["next"] and "30" in preview["next"]
    assert rules["source_number"](file(path), facts) == "29"
    for release in ("28v2", "28V3", "28v12", "28 [v2]", "28 v3"):
        revised = path.replace("29", release)
        trial = {revised: dict(candidates=[item], today=today)}
        assert rules["matches"](file(revised), trial, rule), revised
        row, = judge([file(revised)], trial, [rule])
        assert (row.season, row.episodes) == (2, (4,)) and "v" in row.label, row
    revised = path.replace("29", "29v2")
    revised_facts = {revised: origin}
    selected, = judge([file(revised)], revised_facts, [])
    from_revision = memory_for(file(revised), revised_facts, selected)
    assert from_revision["scope"] == rule["scope"]
    assert run(incoming, [item], [from_revision], today=today).episodes == (6,)
    for other in (path.replace("星组", "星组v2"), path.replace("发行", "发行v3"),
                  path.replace("[WEB]", "[WEB v2]"), path.replace("29", "28.5v2")):
        assert not rules["matches"](file(other), {other: origin}, rule)
    assert run(incoming, [item]).action == "hold"
    assert run(incoming, [item], memory=[rule]).action == "hold"  # No reference date.
    for number in range(25, 37):
        name = path.replace("29", str(number))
        entry = {name: dict(candidates=[item], today=today)}
        assert rules["matches"](file(name), entry, rule)
        v, = judge([file(name)], entry, [rule])
        assert (v.season, v.episodes) == (2, (number - 24,)), v
    for number in (1, 24, 37, 38):
        assert run(path.replace("29", str(number)), [item], [rule], today=today).action == "hold"
    for other in (incoming.replace("星组", "雪组"), incoming.replace("发行/", ""),
                  incoming.replace("WEB", "BD"), incoming.replace("云灯环线", "Cloud Loop"),
                  incoming.replace("S2", "S3"), incoming.replace(".mkv", ".mp4")):
        evidence = {other: dict(candidates=[item], today=today)}
        assert not rules["matches"](file(other), evidence, rule)
        assert run(other, [item], [rule], today=today).action == "hold"
    for change in (dict(year=2021), dict(media_id=88888)):
        assert run(incoming, [dict(item, **change)], [rule], today=today).action == "hold"
    assert run("云灯环线 S02E03.mkv", [item], [rule], today=today).episodes == (3,)
    for date, allowed in ((None, False), ("", False), ("2026-02-29", False), ("2026-12-31", False),
                          ("2026-12-30", True), (today, True), ("2025-12-01", True)):
        changed = deepcopy(item)
        changed["episode_details"]["2"]["6"]["date"] = date
        result = run(incoming, [changed], [rule], today=today)
        assert result.action == ("episode" if allowed else "hold"), (date, result)
    for missing in (False, True):
        changed = deepcopy(item)
        if missing:
            del changed["seasons"]["2"]["1"]
        else:
            changed["seasons"]["2"]["1"] = 123
        assert run(incoming, [changed], [rule], today=today).action == "hold"
    longer = deepcopy(item)
    longer["seasons"]["2"]["13"] = 333
    longer["episode_details"]["2"]["13"] = {"date": "2026-12-30"}
    following = path.replace("29", "37")
    assert run(following, [longer], [rule], today=today).episodes == (13,)
    assert "13" not in rule["ids"]
    different = dict(rule, offset=23)
    assert run(incoming, [item], [different, rule], today=today).action == "hold"
    assert run(incoming, [item], [rule, different], today=today, correction=choice).episodes == (5,)
    assert run(incoming, [item], [rule, rule], today=today).episodes == (6,)
    assert run(incoming, [item], [], today=today).action == "hold"


def test_non_linear_memory():
    for suffix, season, episodes in (("OVA 01", 0, [7]), ("SP01", 1, [1]), ("第0集", 1, [1]),
                                     ("12.5", 1, [12]), ("S01E01-E02", 1, [1, 2]),
                                     ("S01E01-E02", 1, [1]), ("- 01", 0, [1]), ("S02E02 [27]", 2, [2])):
        path = "云灯环线 " + suffix + ".mkv"
        choice = dict(kind="episode", media_id=A["media_id"], season=season, episodes=episodes)
        facts = {path: dict(candidates=[A], correction=choice)}
        row, = judge([file(path)], facts, [])
        assert row.action == "episode", row
        assert memory_for(file(path), facts, row) is None, suffix
    for suffix, expected in (("S02E03v2", "3"), ("OVA 01", "1"), ("第0集", "0"),
                             ("- 12.5", "12.5"), ("S01E03-E04", "3-4"), ("1920x1080", "")):
        path = "云灯环线 " + suffix + ".mkv"
        assert rules["source_number"](file(path), {path: dict(candidates=[A])}) == expected


def test_continuous_seasons():
    item = tv(99, "候鸟之歌", 2002, [2, 2])
    item["seasons"].update({"2": {"3": 301, "4": 302}, "3": {"5": 401, "6": 402}})
    for n in range(1, 7):
        v = run(f"候鸟之歌 - {n:02d}.mkv", [item])
        assert (v.season, v.episodes) == ((n+1)//2, (n,)), v
    assert run("候鸟之歌 S02E03.mkv", [item]).episodes == (3,)
    for suffix in ("S01E03", "S02E01", "S03E04", "03-04", "02-03", "OVA03", "Part 2 - 03", "07"):
        assert run(f"候鸟之歌 {suffix}.mkv", [item]).action == "hold"
    for bad in ({"1": 301, "2": 302}, {"2": 301, "3": 302}, {"3": 301, "5": 302}, {}, None):
        variant = deepcopy(item)
        if bad is None:
            del variant["seasons"]["2"]
        else:
            variant["seasons"]["2"] = bad
        assert run("候鸟之歌 05.mkv", [variant]).action == "hold"
    long = tv(102, "远航年鉴", 1999, [0, 891])
    long["seasons"].update({"2": {str(i): 5000+i for i in range(892, 1089)},
                            "3": {str(i): 5000+i for i in range(1089, 1156)}})
    v = run("远航年鉴 - 1100 [1080p].mkv", [long])
    assert (v.season, v.episodes) == (3, (1100,)), v
    assert run("远航年鉴 S02E1100.mkv", [long]).action == "hold"


def long_number_cases():
    series = tv(103, "纸船电台", 2014, [])
    for s, (start, end) in enumerate(((1, 479), (480, 719), (720, 1079), (1080, 1201)), 1):
        series["seasons"][str(s)] = {str(i): 3000 * s + i for i in range(start, end + 1)}
    for n, s in ((360, 1), (480, 2), (540, 2), (720, 3), (1080, 4)):
        for tag in (f"第{n}話 [08]", f"第{n}话 [09][1080p]", f"S0{s}E{n + 1} 第{n}話",
                    f"{n}", f"[{n}]", f"[{n}p]", f"- {n}p", f"[{n}i]", f"- {n}1 [1080p]", f"[{n}2]"):
            yield series, tag, n, None
        for tag in (f"第{n}話", f"第{n}集 [1080p]", f"- {n} [1080p]", f"EP {n}", f"S0{s}E{n}"):
            yield series, tag, n, s
    for tag in ("[7204]", "[10801]", "第1080話 [08]", "1920x1080", "第2001话", "[1080p]"):
        yield series, tag, 1080, None
    for tag in ("- 108001 [08]", "E720123 [09]", "[480102] [08]", "第360100話 [08]"):
        yield series, tag, 8, None
    yield series, "S01E08 [1080p]", 8, 1
    yield series, "第08話 [1920x1080]", 8, 1
    extended = deepcopy(series)
    extended["seasons"]["5"] = {str(n): 15000 + n for n in range(1202, 2161)}
    for n in (1999, 2001, 2014, 2026, 2160):
        for tag in (f"第{n}话", f"第{n}集 [1080p]", f"Episode {n}", f"S05E{n}"):
            yield extended, tag, n, 5
        for tag in (f"第{n}话 [08]", f"(2001) 第{n}話", f"[{n}]"):
            yield extended, tag, n, None
    yield extended, "(2014) 第2001話", 2001, 5
    yield extended, "(2014) 第08話", 8, 1


def test_continuous_number_boundaries():
    for item, suffix, n, season in long_number_cases():
        path = f"{item['title']} {suffix}.mkv"
        mp = dict(kind="episode", media_id=item["media_id"], season=None, episodes=[n])
        v = run(path, [item], mp=mp)
        if season is None:
            assert v.action == "hold" and not v.dest, (path, v)
        else:
            assert (v.action, v.season, v.episodes) == ("episode", season, (n,)), (path, v)
            assert rules["source_number"](file(path), {path: dict(candidates=[item], mp=mp)}) == str(n)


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


def blind_cases():
    # Additional catalogs have no MP guess. The reference is independent of the candidate data.
    post = tv(777001, "星河邮局", 2021, [3, 24, 12], ["Hoshikawa Post Office", "星川郵便局"])
    post["season_years"] = {"1": 2021, "2": 2023}
    remake = tv(777009, post["title"], 2005, [0, 26], post["aliases"])
    film = movie(555002, "星河邮局 剧场版 最后的信", 2024)
    live = tv(777003, "夜间账本", 2009, [0, 10], genre=18)
    menu = tv(888001, "Sample Menu!", 2026, [2, 12], ["样片菜单", "サンプルメニュー"])
    radio = tv(888002, "放学后电台", 2026, [2, 13], ["Houkago Radio"])
    # Blind set 1. Several catalogs, with an explicit season or none at all.
    for path, group, expect in (
        ("[A组] 星河邮局 第二季 - 05 [1080p].mkv", [post], "2:5"),
        ("[A组] 星河邮局 S02E05v2 [WebRip 1080p].mkv", [post], "2:5"),
        ("[Lilith-Raws] Hoshikawa Post Office - 07 [Baha][WEB-DL][1080p][AVC AAC][CHT][MP4].mp4", [post], "hold"),
        ("[A组] 星河邮局 - 29 [1080p].mkv", [post], "hold"),
        ("[A组] 星河邮局 第二季 - 29 [1080p].mkv", [post], "hold"),
        ("[A组] 星河邮局 OVA 01 [BD 1080p].mkv", [post], "hold"),
        ("星河邮局 S00E02 OVA.mkv", [post], "0:2"),
        ("星河邮局 第12.5话 总集篇.mkv", [post], "hold"),
        ("[A组] 星河邮局 NCOP01 [BD].mkv", [post], "featurettes"),
        ("[A组] 星河邮局 [CM Collection 01].mkv", [post], "ignore"),
        ("星河邮局 第3話 PVを撮る [1080p].mkv", [post], "hold"),
        ("[A组] 星河邮局 S01E13 [720p].mkv", [post, remake], "hold"),
        ("[A组] 星河邮局 (2005) S01E13 [720p].mkv", [post, remake], "1:13"),
        ("星河邮局 剧场版 最后的信 (2024) 1080p.mkv", [post, film], "movie"),
        ("夜间账本 S01E04 1080p.mkv", [live], "1:4"),
        ("星河邮局 S02E13.mkv", [post], "hold"),
        ("星河邮局/Season 2/03.mkv", [post], "2:3"),
        ("[A组] 星河邮局 第二季 [Fin] [12][END][1080p].mkv", [post], "2:12"),
        ("星河邮局 2021 1080p 10bit 5.1 08.mkv", [post], "hold"),
        ("../逃逸/星河邮局 S01E01.mkv", [post], "hold"),
    ):
        yield "blind1", path, group, expect
    # Blind set 2. An episode title can contain a word that also names a bonus directory.
    for path, item, expect in (
        ("[SubGroup] Houkago Radio - 07 (1080p) [ABCD1234].mkv", radio, "1:7"),
        ("[喵萌奶茶] 放学后电台 [07][1080p][简日双语].mp4", radio, "1:7"),
        ("放学后电台 第5話 CM騒動.mkv", radio, "1:5"),
        ("放学后电台 第08集 访谈节目开始了.mkv", radio, "1:8"),
        ("放学后电台 S01E09 The Interview.mkv", radio, "1:9"),
        ("放学后电台 S01E10 The Trailer Park.mkv", radio, "1:10"),
        ("放学后电台 S01E11 Menu.mkv", radio, "1:11"),
        ("放学后电台 第2話 予告状.mkv", radio, "1:2"),
        ("放学后电台 第6話 特典はいりません.mkv", radio, "1:6"),
        ("放学后电台 S01E04 OPを作ろう.mkv", radio, "1:4"),
        ("放学后电台 S01E04 番外地.mkv", radio, "1:4"),
        ("放学后电台 S01E04 Part 2.mkv", radio, "hold"),
        ("放学后电台 S01E12 [NCOP].mkv", radio, "featurettes"),
        ("放学后电台 PV2.mp4", radio, "trailers"),
        ("放学后电台 予告.mp4", radio, "trailers"),
        ("Sample Menu! - 03 [1080p].mkv", menu, "1:3"),
        ("Sample Menu! S01E03.mkv", menu, "1:3"),
        ("放学后电台 [13END][1080p].mkv", radio, "1:13"),
        ("放学后电台 [01-13 Fin]/[03].mkv", radio, "1:3"),
        ("放学后电台 - 7.5.mkv", radio, "hold"),
        ("放学后电台 - 00.mkv", radio, "hold"),
        ("放学后电台 [2026][04][1080p].mkv", radio, "1:4"),
        ("放学后电台 1080p 04.mkv", radio, "1:4"),
        ("放学后电台 S01E03-E04.mkv", radio, "1:3-4"),
        ("放学后电台 03&04.mkv", radio, "hold"),
    ):
        yield "blind2", path, [item], expect
    # Paired variants. Exactly the same release number, with one or two regular seasons.
    for suffix, e in (("[12 Fin]", 12), ("[12v2]", 12), ("[13end]", 13), ("第十话", 10),
                      ("[01-13 Fin]/[03]", 3), ("[06][Baha][1080p]", 6), ("[８][720P]", 8),
                      (" - 07 [AABB0011]", 7), ("EP09", 9), ("- 03v2 [WEB]", 3),
                      ("[11 END][简繁]", 11), ("[HD][01]", 1)):
        for candidate in (radio, post):
            path = f'[朝阳组] {candidate["title"]} {suffix}.mkv'
            yield "numbers", path, [candidate], f"1:{e}" if candidate is radio else "hold"
    for title in ("Sample of Love", "The Bonus Room", "CMのあと", "The Second Interview",
                  "明天的预告片", "无字幕片头之谜", "NCOPを歌う", "この番外地", "菜单之争",
                  "The Movie Trailer", "PV拍摄计划", "Behind the Scenes of Life"):
        yield "titles", f"放学后电台 S01E05 {title}.mkv", [radio], "1:5"
    for tag, expect in (("[PV]", "trailers"), ("NCOP2", "featurettes"), ("[NCED]", "featurettes"),
                        ("- Trailer", "trailers"), ("[Sample]", "hold"), ("CM03", "hold"),
                        ("[MENU]", "hold"), ("[Interview]", "interviews"), ("[TVCM]", "hold"),
                        ("- 幕后制作", "behind the scenes"), ("[CMv2]", "hold"), ("[花絮]", "extras")):
        yield "markers", f"放学后电台 S01E05 {tag}.mkv", [radio], expect


def outcome(v):
    if v.action == "episode":
        return str(v.season) + ":" + "-".join(map(str, v.episodes))
    return v.label if v.action == "extra" else v.action


def test_anime_blind():
    cases = list(blind_cases())
    assert len(cases) == 93
    for group, path, candidates, expected in cases:
        result = run(path, candidates)
        assert outcome(result) == expected, (group, path, expected, result)
        if result.dest:
            item = candidates[-1]
            assert result.media_id == item["media_id"]
            root = "movie" if item["kind"] == "movie" else "anime" if 16 in item["genre_ids"] else "series"
            assert result.root == root
    post = cases[0][2][0]
    files = [file("星河邮局 S01E01 " + suffix) for suffix in
             ("[BD 1080p].mkv", "[WEB-DL 1080p].mkv", "[WEB-DL 1080p].mp4")]
    rows = judge(files, {f.path: {"candidates": [post]} for f in files}, [])
    assert [v.action for v in rows] == ["episode", "hold", "hold"]


def test_complete_intervals():
    # A suffix invalidating the right endpoint must not expose only the left one.
    for sep in ("-", "~", "～", "—", "至", "到", "–", "〜", " - ", "_", "+", "&", "、", " | "):
        for suffix in ("全", "全集", "完", "END", "fin", "合辑", "集", "卷", "话", "部", "版", "任选"):
            for left in ("1", "01"):
                path = f"云灯环线/Season 01/{left}{sep}12{suffix}.mkv"
                v = run(path, mp=dict(A, season=1, episodes=[1]))
                assert v.action == "hold" and not v.dest, v
    for name in ("S01E01-12全集", "S01E01～12全", "S01E01-E12END", "S01E01 ~ E12全",
                 "01-02全", "S01E01至02", "01〜02全", "S01E01-E02a", "S01E01-E02-E03", "S01E01 . . 12全集", "S01E01_12全集", "S01E01&12全集"):
        assert run(f"云灯环线/Season 01/{name}.mkv").action == "hold", name
    for name, expected in (("01-02", (1, 2)), ("S01E01-E02", (1, 2)), ("S01E01v2", (1,)),
                           ("01-1080p", (1,)), ("S01E01-2160p", (1,)), ("S01E01 1920x1080", (1,))):
        got = run(f"云灯环线/Season 01/{name}.mkv")
        assert got.episodes == expected, got


def third_blind_cases():
    a = tv(1, "雾港侦探社", 2026, [3, 24], ["Mist Harbor Detectives", "霧港偵探社", "Kirikou Tanteisha"])
    b = tv(2, "86号公路", 2024, [0, 12, 12], ["Route 86"], country="CN")
    c = tv(3, "第七区", 2025, [0, 16], ["District 7", "Seventh Zone"], country="CN")
    d = tv(4, "OP少女", 2026, [1, 12], ["OP Shoujo"])
    e = tv(5, "长夜行", 2020, [0, 120], ["Long Night"], country="CN")
    return [
        ("[ANi] 雾港侦探社 - 05 [1080P][Baha][WEB-DL][AAC AVC][CHT].mp4", a, "1:5"),
        ("[Sakurato] Mist Harbor Detectives [05][HEVC-10bit 1080p AAC][CHS&CHT].mkv", a, "1:5"),
        ("[Nekomoe kissaten][Mist Harbor Detectives][05][1080p][JPSC].mp4", a, "1:5"),
        ("[DBD-Raws][雾港侦探社][05][1080P][BDRip][HEVC-10bit][FLACx2].mkv", a, "1:5"),
        ("[VCB-Studio] Mist Harbor Detectives [05][Ma10p_1080p][x265_flac_aac].mkv", a, "1:5"),
        ("[VCB-Studio] Mist Harbor Detectives [NCED_EP05][Ma10p_1080p].mkv", a, "featurettes"),
        ("[VCB-Studio] Mist Harbor Detectives [Menu01][Ma10p_1080p].mkv", a, "ignore"),
        ("[VCB-Studio] Mist Harbor Detectives [SP02][Ma10p_1080p].mkv", a, "hold"),
        ("[VCB-Studio] Mist Harbor Detectives [IV01][1080p].mkv", a, "hold"),
        ("Mist.Harbor.Detectives.S01E05.1080p.CR.WEB-DL.DUAL.AAC2.0.H.264-VARYG.mkv", a, "1:5"),
        ("Mist.Harbor.Detectives.E05.WEB-DL.4K.H265.AAC-HHWEB.mp4", a, "1:5"),
        ("雾港侦探社.第05集.4K.mp4", a, "1:5"),
        ("雾港侦探社 05.mp4", a, "1:5"),
        ("雾港侦探社_05_1080p.mp4", a, "1:5"),
        ("雾港侦探社/05.mp4", a, "1:5"),
        ("雾港侦探社/第五话.mp4", a, "1:5"),
        ("雾港侦探社 全24集/雾港侦探社 05.mp4", a, "1:5"),
        ("雾港侦探社 05 (1).mp4", a, "hold"),
        ("雾港侦探社 05 1920x1080.mp4", a, "1:5"),
        ("雾港侦探社 05 23.976fps.mp4", a, "1:5"),
        ("雾港侦探社 25.mkv", a, "hold"),
        ("雾港侦探社 05 重制版.mkv", a, "1:5"),
        ("86号公路 S02E03.mp4", b, "2:3"),
        ("86号公路 第二季 03 4K.mp4", b, "2:3"),
        ("86号公路 - 03.mp4", b, "hold"),
        ("Route.86.S01E12.mkv", b, "1:12"),
        ("86号公路 2 - 03.mkv", b, "hold"),
        ("86号公路II 03.mkv", b, "hold"),
        ("第七区 07.mp4", c, "1:7"),
        ("第七区 第07集.mp4", c, "1:7"),
        ("District 7 - 12 [1080p].mkv", c, "1:12"),
        ("District.7.S01E12.mkv", c, "1:12"),
        ("第七区 12.mp4", c, "1:12"),
        ("OP少女 - 03 [1080p].mkv", d, "1:3"),
        ("[X] OP少女 [NCOP].mkv", d, "featurettes"),
        ("OP少女 SP.mkv", d, "hold"),
        ("长夜行 108.mp4", e, "1:108"),
        ("长夜行 第108话 4K HDR.mp4", e, "1:108"),
        ("长夜行 1080p 108.mp4", e, "1:108"),
        ("长夜行 108-109.mp4", e, "1:108-109"),
        ("长夜行 720.mp4", e, "hold"),
    ]


def test_marked_numbers_and_frame_rates():
    cases = third_blind_cases()
    assert len(cases) == 41
    for path, item, expect in cases:
        v = run(path, [item])
        assert outcome(v) == expect, (path, expect, v)
    item = cases[0][1]
    for tag in ("NCOP", "NCED", "OP", "ED", "PV", "CM", "Menu", "IV", "SP"):
        for suffix in ("_EP05", "EP05", "_05", " 05", "05v2", "_01-12"):
            path = f"[VCB-Studio] 雾港侦探社 [{tag}{suffix}][Ma10p_1080p].mkv"
            v = run(path, [item])
            assert v.action in {"ignore", "extra", "hold"}, v
            if tag in {"NCOP", "NCED", "OP", "ED", "PV"}:
                assert v.action == "extra", v
    for fps in ("23.976fps", "24fps", "59.94fps", "60帧", "30FPS", "29.97 fps", "120幀"):
        assert run(f"雾港侦探社 05 {fps}.mp4", [item]).episodes == (5,), fps
        assert run(f"雾港侦探社 {fps}.mp4", [item]).action == "hold"
    for name in ("PV S01E02", "S01E01 NCEDv2 (1080p)", "S01E01 NCEDv2 10bit", "S01E01 NCEDv2 H.264 AC3",
                 "S01E01 NCOP_v2_1080p_x264", "S01E01 PV2 (HD)", "S01E01 - Trailer (1080p)",
                 "S01E01 - Trailer HEVC", "S01E01 [NCOP 1080p]", "S01E01 NCOP01 + NCED01", "CM S01E01",
                 "[PV 1080p] S01E01", "S01E01 (NCOP)", "S01E01 - Sample (1min)", "S01E01 OP01&ED01"):
        assert run(f"雾港侦探社 {name}.mkv", [item]).action in {"hold", "extra"}, name


def test_codec_disambiguation():
    def labels(*tags):
        files = [file(f"云灯环线 S01E01 {tag}.mkv") for tag in tags]
        facts = {f.path: {"candidates": [A]} for f in files}
        result = judge(files, facts, [])
        assert result == judge(files[::-1], facts, [])[::-1]
        return result

    for left, right in (("BD H264", "BD H.264"), ("WEB x264", "WEB avc"), ("WEB x265", "WEB H.265"),
                        ("WEB x265", "WEB hevc"), ("BD FLAC AVC", "BD H.264 FLAC")):
        assert all(r.action == "hold" for r in labels(left, right))
    for pair in (("x264", "x265"), ("BD x265", "BD x264"), ("WEB FLAC", "WEB AAC")):
        one, two = labels(*pair)
        assert one.dest and two.dest and one.label != two.label
        assert " - " in one.dest and " - " in two.dest


def test_bonus_folders_and_technical_tags():
    for mark in ("NCED01", "NCEDv2", "CM", "Sample", "PV01", "预告片", "PV", "NCOP_EP05"):
        for tech in ("1080p.BluRay.H264", "1080p.WEB-DL.x265", "WEB-DL.1080p.AAC2.0.H264",
                     "WEB.1080p.H.265.AAC5.1", "720p.DTS5.1", "1080p.Crunchyroll.AV1"):
            v = run(f"云灯环线 S01E03.{mark}.{tech}.mkv", mp=dict(A, season=1, episodes=[3]))
            assert v.action in {"extra", "hold"} and not v.episodes, (mark, tech, v)
    for directory in ("特典映像", "BD特典", "NCOP&NCED", "NCOP+NCED", "BluRay 特典", "映像特典"):
        v = run(f"云灯环线/Season 01/{directory}/01.mkv")
        assert v.action in {"extra", "hold"} and not v.episodes, v
    for name in ("全集", "01_12全集", "S01E01_12全集", "01+12全集", "01&12全集", "01.12全集"):
        assert run(f"云灯环线/Season 01/{name}.mkv").action == "hold"
    assert run("云灯环线 第一季 全集/01.mkv").episodes == (1,)


def fourth_blind_cases():
    a = tv(11, "群青信号", 2019, [4, 12, 12, 11], ["Gunjou Signal", "Ultramarine Signal"])
    a["season_years"] = {"1": 2019, "2": 2021, "3": 2024}
    a2 = tv(12, "群青信号 外传", 2022, [0, 8], ["Gunjou Signal Gaiden"])
    m = dict(movie(13, "群青信号", 2023), aliases=["Gunjou Signal Movie"])
    l = tv(14, "万界行者", 2017, [2, 400], ["Wan Jie"], country="CN")
    n = tv(15, "3月的雨", 2025, [0, 22], ["March Rain"])
    z = tv(16, "2.5次元的房间", 2025, [0, 24], ["2.5D Room"])
    return [
        ("[X] Gunjou Signal S3 - 04 [1080p].mkv", [a], "S3E4"),
        ("[X] Gunjou Signal 3rd Season - 04 [1080p].mkv", [a], "S3E4/hold"),
        ("[X] Gunjou Signal Season 3 [04].mkv", [a], "S3E4"),
        ("[X] 群青信号 第三季 04.mkv", [a], "S3E4"),
        ("[X] 群青信号 第3期 - 04.mkv", [a], "S3E4/hold"),
        ("[X] 群青信号 III - 04.mkv", [a], "hold/S3E4"),
        ("[X] 群青信号 S3 - 28.mkv", [a], "hold"),
        ("[X] 群青信号 S03E12.mkv", [a], "hold"),
        ("群青信号.2021.S02E01.1080p.mkv", [a], "S2E1"),
        ("群青信号.2024.S02E01.1080p.mkv", [a], "hold/S2E1"),
        ("[X] 群青信号 外传 - 03.mkv", [a, a2], "12:S1E3"),
        ("[X] 群青信号 外传 S01E03.mkv", [a, a2], "12:S1E3"),
        ("[X] 群青信号 S01E03.mkv", [a, a2], "11:S1E3"),
        ("[X] Gunjou Signal Gaiden [03][1080p].mkv", [a, a2], "12:S1E3"),
        ("群青信号 (2023) 1080p.mkv", [a, m], "movie/hold"),
        ("群青信号 剧场版 [1080p].mkv", [a, m], "movie/hold"),
        ("群青信号 S00E03.mkv", [a], "S0E3"),
        ("群青信号 S00E09.mkv", [a], "hold"),
        ("群青信号/S2/特典/NCED1.mkv", [a], "extra/hold"),
        ("群青信号/S2/05.mkv", [a], "S2E5"),
        ("群青信号/第二季/05.mkv", [a], "S2E5"),
        ("群青信号 S01-S03/S2/05.mkv", [a], "S2E5/hold"),
        ("群青信号/S2/S03E05.mkv", [a], "hold/S3E5"),
        ("万界行者 第365话.mp4", [l], "S1E365"),
        ("万界行者 365 [4K 60fps].mp4", [l], "S1E365"),
        ("万界行者 第365-366话.mp4", [l], "S1E365-366/hold"),
        ("万界行者 1080.mp4", [l], "hold"),
        ("万界行者 第二季 05.mp4", [l], "hold"),
        ("万界行者 年番 05.mp4", [l], "S1E5/hold"),
        ("3月的雨 07.mkv", [n], "S1E7"),
        ("[X] 3月的雨 - 07 [1080p].mkv", [n], "S1E7"),
        ("March.Rain.S01E07.mkv", [n], "S1E7"),
        ("3月的雨 第7话 7月7日.mkv", [n], "S1E7"),
        ("[X] 2.5次元的房间 - 11 [1080p].mkv", [z], "S1E11"),
        ("2.5次元的房间 11.mkv", [z], "S1E11"),
        ("2.5D Room [11][WEB].mkv", [z], "S1E11"),
        ("[X] 群青信号 S02E05 OVA付き.mkv", [a], "S2E5/hold"),
        ("[X] 群青信号 S02E05.5.mkv", [a], "hold"),
        ("[X] 群青信号 S02 SP1.mkv", [a], "hold"),
        ("[X] 群青信号 S02E13 (OVA).mkv", [a], "hold"),
    ]


def dated(item):
    item["episode_details"] = {s: {e: {"date": "2024-01-01"} for e in table}
                               for s, table in item["seasons"].items()}
    return item


def learn(path, candidates, identity, season, number, **extra):
    choice = dict(kind="episode", media_id=identity, season=season, episodes=[number])
    evidence = {path: dict(candidates=candidates, today="2026-12-29", correction=choice, **extra)}
    row, = judge([file(path)], evidence, [])
    assert (row.action, row.media_id, row.season, row.episodes) == ("episode", identity, season, (number,)), row
    rule = memory_for(file(path), evidence, row)
    assert rule is not None, row
    return rule


def test_anime_alias_seasons():
    numbered = ["咒海回廊 第二季", "咒海回廊 第2期", "Jukai Corridor Season 2",
                "Jukai Corridor 2nd Season", "Jukai Corridor S2"]
    arcs = ["咒海回廊 死灭篇", "咒海回廊 柱训练篇", "Jukai Corridor Final Season",
            "Jukai Corridor Blue Skies", "咒海回廊另章"]
    merged = dated(tv(31, "咒海回廊", 2020, [2, 59], numbered + arcs + ["Jukai Corridor"]))
    split = dated(tv(32, "咒海回廊", 2020, [2, 24, 35], numbered + arcs))
    names = ["咒海回廊", "Jukai Corridor", "咒海回廊 起始篇", "Jukai Corridor Winter"]
    split["names"] = names
    for item in (merged, dict(merged, names=names), split):
        for title in numbered + arcs:
            for path in (f"[X] {title} - 05 [1080p].mkv", f"{title}/05.mkv"):
                v = run(path, [item])
                if item is split and title in numbered:
                    assert (v.season, v.episodes) == (2, (5,)), (path, v)
                else:
                    assert v.action == "hold" and not v.dest, (path, v)
        assert run("咒海回廊 S01E05.mkv", [item]).episodes == (5,)
        assert run("咒海回廊 第二季/S01E05.mkv", [item]).action == "hold"
    for title in names:
        v = run(f"{title} S01E05.mkv", [split])
        assert (v.season, v.episodes) == (1, (5,)), (title, v)
    assert run("咒海回廊 S02E05.mkv", [merged]).action == "hold"
    for title in ("咒海回廊 第二季", "咒海回廊 死灭篇", "Jukai Corridor Final Season"):
        start = f"[X] {title} - 05 [1080p].mkv"
        rule = learn(start, [merged], 31, 1, 29)
        mp = dict(kind="episode", media_id=31, season=2, episodes=[6])
        v = run(start.replace("05", "06"), [merged], [rule], today="2026-12-29", mp=mp)
        assert (v.season, v.episodes) == (1, (30,)), v
        assert run("[X] 咒海回廊 - 06 [1080p].mkv", [merged], [rule]).episodes == (6,)
        assert run(start.replace("[X]", "[Y]"), [merged], [rule]).action == "hold"


def test_anime_season_evidence():
    item = tv(31, "咒海回廊", 2020, [2, 59])
    mp = dict(kind="episode", media_id=31, season=2, episodes=[5])
    for path, n in (("咒海回廊 - 05.mkv", 5), ("咒海回廊 S01E05.mkv", 5), ("咒海回廊 S00E01.mkv", 1)):
        assert run(path, [item], mp=dict(mp, episodes=[n])).action == "hold"
        for season in (None, 1):
            assert run(path, [item], mp=dict(mp, season=season)).action == "episode"
    item["seasons"].update({"2": {"60": 1001, "61": 1002}, "3": {"62": 1003}})
    mp = dict(mp, episodes=[62])
    assert run("咒海回廊 62.mkv", [item], mp=mp).season == 3
    assert run("咒海回廊 S03E62.mkv", [item], mp=mp).action == "hold"
    assert run("咒海回廊 S02E60.mkv", [item], mp=mp).season == 2


def test_anime_season_names():
    names = {"0": "第 3 季", "1": "第 1 季", "2": "第二季", "3": "远行篇", "4": ["第 3 季", "Season 4"]}
    base = dated(tv(72, "白帆旅记", 2021, [4, 11, 12, 6, 12], ["白帆旅记 第三季"]))
    base["season_years"] = {"1": 2021, "2": 2023, "3": 2024, "4": 2026}
    item = dict(base, season_names=names)
    mp = dict(kind="episode", media_id=72, season=3, episodes=[2])
    for suffix in ("第三季 - 02", "第 3 季 - 02", "Season 3 - 02", "3rd Season - 02",
                   "S03E02", "S3 - 02", "S4 - 02", "第 4 季 - 02", "Season 3/02"):
        path = f"白帆旅记 {suffix}.mkv"
        v = run(path, [item], mp=mp)
        assert (v.action, v.dest, v.reason) == ("hold", "", "TMDB 的季号和片名里的季号对不上，请选一次"), (path, v)
    for title in ("Season 3", "第3季", "第 ３ 季", "第3期", "S03", "3rd Season", "第三季"):
        other = dict(base, season_names={"3": "独立篇", "4": title})
        assert run("白帆旅记 S03E02.mkv", [other]).action == "hold"
        assert run("白帆旅记 S04E02.mkv", [other]).action == "hold"
    for proper in ({}, {"3": "远行篇"}, {"0": "第三季", "3": ["第 3 季", "Season 3"]},
                   {"3": "第三季", "4": "Season 4"}, {"3": None, "4": "另一个篇章"}):
        other = dict(base, season_names=proper)
        v = run("白帆旅记 第三季 - 02.mkv", [other], mp=mp)
        assert (v.season, v.episodes) == (3, (2,)), (proper, v)
    assert run("白帆旅记 S02E02.mkv", [item]).season == 2
    assert run("白帆旅记 S00E02 OVA.mkv", [item]).season == 0
    assert run("白帆旅记 第三季 - 02.mkv", [base], mp=mp).season == 3
    assert run("白帆旅记 (2024) 第三季 - 02.mkv", [base], mp=mp).season == 3
    assert run("白帆旅记 (2026) 第三季 - 02.mkv", [base], mp=mp).action == "hold"
    path = "[组] 白帆旅记 第三季 - 02 [1080p].mkv"
    rule = learn(path, [item], 72, 4, 2, mp=mp)
    upcoming = path.replace("02", "03")
    evidence = dict(mp=dict(mp, episodes=[3]), today="2026-12-29")
    assert run(upcoming, [item], **evidence).action == "hold"
    v = run(upcoming, [item], [rule], **evidence)
    assert (v.season, v.episodes) == (4, (3,)), v
    assert run(upcoming.replace("[组]", "[别组]"), [item], [rule], **evidence).action == "hold"


def test_anime_ordinal_mismatch():
    item = tv(73, "夜航信号", 2020, [2, 12, 12, 12, 12])
    item["season_names"] = {str(s): f"Season {s}" for s in range(1, 5)}
    for season, tag in ((2, "2nd Season"), (3, "3rd Season"), (4, "4th Season"), (2, "Season 2"), (2, "S2")):
        for n in sorted({season, 1, 4, 8}):
            path = f"[X] 夜航信号 {tag} - {n:02d} [1080p].mkv"
            for episodes in ([], None, [n + 1], [n]):
                mp = dict(kind="episode", media_id=73, season=n, episodes=episodes)
                v = run(path, [item], mp=mp)
                if n >= 2 and n != season and episodes == [n]:
                    assert v.action == "hold", (path, mp, v)
                else:
                    assert (v.season, v.episodes) == (season, (n,)), (path, mp, v)
            v = run(path, [item], mp=dict(kind="episode", media_id=73, season=n))
            assert (v.season, v.episodes) == (season, (n,)), (path, v)
    assert run("夜航信号 S02E01 Trailer.mkv", [item]).action == "hold"


def test_anime_remembered_identity():
    a = dated(tv(41, "完整世界", 2021, [0, 200], ["Whole World"]))
    b = dated(tv(42, "完整世界", 2024, [0, 30], genre=18))
    start, incoming = "完整世界 120.mp4", "完整世界 121.mp4"
    first = learn(start, [a, b], 41, 1, 120)
    second = learn(start, [b, a], 42, 1, 20)
    today = "2026-12-29"
    for group in ([a, b], [b, a]):
        evidence = {incoming: dict(candidates=group, today=today)}
        assert rules["source_number"](file(incoming), evidence) == "121"
        assert rules["rememberable"](file(incoming), evidence)
        assert rules["matches"](file(incoming), evidence, first)
        assert run(incoming, group, today=today).action == "hold"
        for memory in ([first], [first, first], [dict(second, scope=None), first]):
            v = run(incoming, group, memory, today=today)
            assert (v.media_id, v.season, v.episodes) == (41, 1, (121,)), v
        for memory in ([first, second], [second, first]):
            assert run(incoming, group, memory, today=today).action == "hold"
        assert run(incoming, group, [first]).action == "hold"
        assert run(incoming, group, [first], today=today, retry=True).action == "hold"
        assert run(incoming, group, [first], today=today, error="候选过多").action == "hold"
        assert run(incoming, group, [first], today=today, mp=dict(kind="episode", media_id=42)).action == "hold"
        for path in ("完整世界 121.mkv", "[B] 完整世界 121.mp4", "发布/完整世界 121.mp4"):
            assert run(path, group, [first], today=today).action == "hold"
            assert not rules["matches"](file(path), {path: dict(candidates=group)}, first)
    changed = deepcopy(a)
    changed["seasons"]["1"]["2"] = 550000
    assert run(incoming, [changed, b], [first], today=today).action == "hold"
    assert run(incoming, [a, b], [second], today=today).episodes == (21,)


def test_anime_rememberable():
    for suffix, eligible in (("05", True), ("S02E03v2", True), ("第29話", True), ("OVA 01", False),
                             ("SP 01", False), ("第0集", False), ("12.5", False), ("11-12", False),
                             ("S00E01", False), ("S02E02 [27]", False), ("S02E02 [NCOP]", False)):
        path = f"云灯环线 {suffix}.mkv"
        evidence = {path: dict(candidates=[A])}
        assert rules["rememberable"](file(path), evidence) is eligible, path
        for guard in (dict(late_version=True), dict(retry=True), dict(candidates=[])):
            guarded = {path: dict(evidence[path], **guard)}
            assert not rules["rememberable"](file(path), guarded)
    assert not rules["rememberable"](file("无候选.mp4"), {})


def test_title_containment():
    cases = fourth_blind_cases()
    assert len(cases) == 40
    for path, candidates, options in cases:
        row = run(path, candidates)
        result = "S" + outcome(row).replace(":", "E") if row.action == "episode" else row.action
        assert row == run(path, candidates[::-1])
        assert {result, f"{row.media_id}:{result}"} & set(options.split("/")), (path, options, row)

    short = tv(41, "晴海 信标", 2020, [0, 12], ["Sunny Harbor", "晴港", "Azure Beacon"])
    long = tv(42, "晴海 信标 外传", 2024, [0, 12], ["Sunny Harbor Letters", "晴港 小传", "Azure Beacon, Waves"])
    for title, identity in (("晴海 信标 外传", 42), ("晴港 小传", 42), ("Sunny Harbor Letters", 42),
                            ("AZURE BEACON, WAVES", 42), ("晴海 信标 外传 (2024)", 42),
                            ("晴海 信标", 41), ("晴港", 41), ("Sunny Harbor", 41)):
        for candidates in ([short, long], [long, short]):
            v = run(f"[组] {title} S01E03.mkv", candidates)
            assert v.action == "episode" and v.media_id == identity and v.episodes == (3,), (title, v)
    crossing = tv(43, "信标 外传", 2023, [0, 20])
    for title, candidates in (
        ("晴海 信标", [short, dict(short, media_id=44, year=2021)]),
        ("晴海 信标 外传", [short, crossing]),
        ("晴海 信标 外传", [short, movie(45, long["title"], 2020)]),
        ("晴海 信标 外传", [short, movie(45, crossing["title"], 2020)]),
        ("晴海 信标 外传 (2020)", [short, long]),
        ("晴海 信标 外传 [tmdbid=41]", [short, long]),
        ("晴海 信标-外传", [short, long]),
        ("晴港-短篇", [short, dict(long, title="晴港短篇")]),
        ("Sunny Harbor.Letters", [short, long]),
        ("Sunny Harbor!Letters", [short, long]),
        ("Azure Beacon Waves", [short, long]),
        ("Azure Beacon: Waves", [short, long]),
        ("晴海 信标/晴港 小传", [short, long]),
        ("晴海 信标 外传", [short, long, dict(long, media_id=46)]),
    ):
        for items in (candidates, candidates[::-1]):
            v = run(f"{title} S01E03.mkv", items)
            assert v.action == "hold" and not v.dest, (title, v)


def test_anime_title_punctuation():
    ascii_marks = ':/\\?*"<>|'
    full_marks = "：／＼？＊＂＜＞｜"
    for mark, wide in zip(ascii_marks, full_marks):
        name = f"云港{wide}日记"
        path = f"原件{wide}目录/[星组] {name} S01E03.mkv"
        for title in (name, f"云港{mark}日记"):
            show = tv(45, title, 2017, [0, 5])
            for choice in (None, dict(kind="episode", media_id=45, season=1, episodes=[3])):
                v = run(path, [show], **({"correction": choice} if choice else {}))
                assert (v.action, v.season, v.episodes) == ("episode", 1, (3,)), (path, v)
                assert v.dest == f"{name} (2017) [tmdbid=45]/Season 01/{name} S01E03 - 星组.mkv", v
                assert v.path == path and show["title"] == title
                assert rules["source_number"](file(path), {path: dict(candidates=[show])}) == "3"
            m = movie(46, title, 2018)
            v = run(f"{name} (2018).mp4", [m])
            assert v.action == "movie" and v.dest == f"{name} (2018) [tmdbid=46]/{name} - {name} (2018).mp4", v
            v = run(f"{name} S01E02.mkv", [dict(show, genre_ids=[18])])
            assert v.dest == f"{name} (2017) [tmdbid=45]/Season 1/{name} - {name} S01E02.mkv", v
    show = tv(45, "云港:日记", 2017, [0, 5], ["Cloud Diary"])
    assert run("Cloud Diary S01E03.mkv", [show]).dest.endswith("/云港：日记 S01E03.mkv")
    assert run("Cloud Diary S01E03 [NCED].mkv", [show]).dest.startswith("云港：日记 (2017)")
    assert run("云港：日记 第二季 - 03.mkv", [show]).action == "hold"
    for mark in ':\\?*"<>|':
        assert run(f"源{mark}目录/Cloud Diary S01E03.mkv", [show]).action == "hold"
    for title in ("../逃逸", ".隐藏", "有#井号", "有%2f转义", "含\x00字符", "含\u202e字符", "字" * 84 + ":"):
        assert run("Cloud Diary S01E03.mkv", [dict(show, title=title)]).action == "hold", title


def test_anime_movie_homonyms():
    for title in ("晴海 信标", "星河回声", "Echo Trail", "纸灯剧场", "春之桥"):
        show = tv(47, title, 2022, [2, 12, 12])
        cinema = movie(48, title, 2022)
        for items in ([show, cinema], [cinema, show]):
            for tag in ("S02E03", "第二季 - 03", "第 2 季/第3集", "Season 2/03", "2nd Season - 03"):
                v = run(f"{title} {tag}.mkv", items)
                assert (v.action, v.media_id, v.season, v.episodes) == ("episode", 47, 2, (3,)), v
            for tag in ("03", "2022", "电影", "[1080p]", "第3章"):
                assert run(f"{title} {tag}.mkv", items).action == "hold"
            assert run(f"{title} S02E03.mkv", items, mp=cinema).action == "hold"
            assert run(f"{title} S02E03.mkv", items + [dict(show, media_id=49)]).action == "hold"
        single = tv(47, title, 2022, [0, 12])
        for tag in ("第3集", "第3話", "EP03"):
            assert run(f"{title} {tag}.mkv", [single, cinema]).media_id == 47


def test_anime_bilingual_names():
    for pair in ("雲海列車 Cloud Rail", "Cloud Rail 雲海列車", "Cloud.Rail 雲海列車"):
        item = tv(50, "云海列车", 2019, [0, 12, 12], [pair, f"{pair} Season 2", f"{pair} 未知篇"])
        item["names"] = ["云海列车", "雲海列車", "Cloud Rail"]
        for title in (pair, f"{pair} Season 2"):
            suffix = " - 06" if title.endswith("2") else " S02E06"
            path = f"[组] {title}{suffix} [1080p].mkv"
            v = run(path, [item])
            assert (v.season, v.episodes) == (2, (6,)), (path, v)
        translated = dict(item, aliases=[])
        film = movie(52, "雲海列車", 2019)
        for candidates in ([translated, film], [film, translated]):
            assert run(f"{pair} S02E06.mkv", candidates).media_id == 50
            assert run(f"{pair} 06.mkv", candidates).action == "hold"
        assert run(f"{pair} 未知篇 S02E06.mkv", [item]).action == "hold"
        assert run(f"{pair} Season 2 - 06.mkv", [dict(item, seasons={"1": item["seasons"]["1"]})]).action == "hold"
    pair = "Star x Train 星際號"
    item = tv(51, "星际号", 2020, [0, 12, 12], ["星際號", pair, pair + " Season 2"])
    item["names"] = ["星际号", "Star x Train", "Star×Train 星際號"]
    path = f"[组] {pair} Season 2 - 06 [1080p].mp4"
    assert run(path, [item]).season == 2
    assert run(path, [dict(item, names=item["names"][:2])]).action == "hold"


def title_check_cases():
    animation = tv(53, "云堤录", 2022, [0, 12], ["Cloud Bank"])
    series = tv(54, "云堤录", 2022, [0, 12], genre=18)
    return (
        ("云堤录 真人版 S01E08 4K.mp4", animation, "真人版"),
        ("云堤录 海上外传 第8集.mkv", animation, "海上外传"),
        ("[组][云堤录 新航线][08][1080p].mkv", animation, "新航线"),
        ("[组] Cloud Bank Deep Water - 08.mkv", animation, "Deep Water"),
        ("云堤录 S01E08 [Live-Action].mkv", animation, "Live-Action"),
        ("Drama/云堤录 - 08.mkv", animation, "Drama"),
        ("云堤录 S01E08 动画版.mkv", series, "动画版"),
        ("[Anime] 云堤录 第8集.mkv", series, "Anime"),
        ("云堤录 S01E08 海上外传.mkv", animation, ""),
        ("[组][云堤录][08][新航线].mkv", animation, ""),
        ("[组] Cloud Bank - 08 Deep Water.mkv", animation, ""),
        ("[新航线] 云堤录 (2022) 1080p WEB-DL H.264 AAC S01E08.mkv", animation, ""),
        ("[组][云堤录 第一季 第8集 海上外传].mkv", animation, ""),
        ("云堤录 真人剧 第8集.mp4", series, ""),
        ("云堤录 Anime S01E08.mkv", animation, ""),
    )


def test_anime_unexplained_title():
    for path, item, extra in title_check_cases():
        mp = dict(kind="episode", media_id=item["media_id"], season=1, episodes=[8])
        v = run(path, [item], mp=mp)
        if extra:
            assert v.action == "hold" and not v.dest, (path, v)
            assert v.reason == f"片名里还有“{extra}”，请确认是不是这部", v
        else:
            root = "anime" if 16 in item["genre_ids"] else "series"
            assert (v.action, v.root, v.season, v.episodes) == ("episode", root, 1, (8,)), (path, v)


def test_anime_title_evidence_and_memory():
    item = dated(tv(53, "云堤录", 2022, [0, 12]))
    for prefix in ("云堤录 新航线", "[组][云堤录 新航线]", "云堤录 真人版"):
        first = prefix + " S01E08.mkv"
        following = prefix + " S01E09.mkv"
        assert run(first, [item]).action == "hold"
        assert rules["rememberable"](file(first), {first: dict(candidates=[item])})
        rule = learn(first, [item], 53, 1, 8)
        v = run(following, [item], [rule], today="2026-12-29")
        assert (v.action, v.season, v.episodes) == ("episode", 1, (9,)), v
        for other in ("云堤录 旧航线 S01E09.mkv", "云堤录 真人剧 S01E09.mkv", "[另一组]" + following):
            assert run(other, [item], [rule], today="2026-12-29").action == "hold"
        assert run(following, [item], [rule], today="2020-01-01").action == "hold"
    for mark in ("真人剧", "真人劇", "Live Action", "live.action", "DRAMA"):
        assert run(f"云堤录 S01E08 [{mark}].mkv", [item]).action == "hold"
    assert run("云堤录 S01E08Drama.mkv", [item]).action == "hold"
    assert run("云堤录 [字幕组] 新航线 S01E08.mkv", [item]).action == "hold"
    assert run("[tmdbid=53 联合发布] 云堤录 第8集.mkv", [item]).episodes == (8,)
    assert run("云堤录 新航线 S01E08 [NCOP].mkv", [item]).action == "hold"
    assert run("云堤录 NCED_EP05.mkv", [item]).action == "extra"
    assert run("云堤录 新航线/Season 1/08.mkv", [item]).action == "hold"
    for field in ("names", "aliases"):
        named = dict(item, **{field: ["海上新航线"]})
        assert run("[组][海上新航线][08].mkv", [named]).episodes == (8,)
        misleading = dict(item, **{field: ["云堤录 真人版"]})
        assert run("云堤录 真人版 S01E08.mkv", [misleading]).reason == "片名里还有“真人版”，请确认是不是这部"
    assert run("云堤录 S01E08 Dramatic Waves.mkv", [item]).episodes == (8,)


def test_disc_directories_and_bonus_tags():
    for token in ("特典映像", "映像特典", "BD特典", "BD特典映像", "特典映像 1080p", "Bonus Video",
                  "ノンクレジットOP", "先行PV", "宣传片", "PV&CM", "PV集", "Preview", "片尾曲", "片头",
                  "片頭曲", "ノンクレジットED", "PV+CM", "宣傳片", "Bonus Videos", "特典动画"):
        for name in (f"云灯环线 S01E03 [{token}].mkv", f"云灯环线/Season 01/{token}/03.mkv"):
            v = run(name, mp=dict(A, season=1, episodes=[3]))
            assert v.action in {"hold", "extra"} and not v.episodes, (name, v)
    for folder in ("BDMV/STREAM/00001.ts", "BDMV/STREAM/00001.mkv", "BDMV/BACKUP/01.mkv",
                   "VIDEO_TS/01.mkv", "bDmV/stream/00001.m2ts", "video_ts/01.mp4"):
        v = run("云灯环线/Season 01/" + folder, mp=dict(A, season=1, episodes=[1]))
        assert v.action == "hold" and not v.dest, v
    for title in ("特典はいりません", "The Trailer Park", "PVを撮る", "片尾曲之谜", "My Preview Story"):
        assert run(f"[BDMV] 云灯环线 S01E03 {title}.mkv").episodes == (3,)
    assert run("云灯环线 S00E07 OVA.mkv").episodes == (7,)


def test_anime_named_arc_needs_unique_season_and_explicit_episode():
    arcs = ["North Tide", "Glass Island", "Amber Rain", "Harbor Night"]
    show = tv(898, "云岸航记", 2018, [1, 6, 7, 8, 9, 10], ["Cloud Voyage - " + arc for arc in arcs])
    show["names"] = ["Cloud Voyage"]
    show["season_names"] = {str(n): ["航程", arc.upper()] for n, arc in enumerate(arcs, 2)}
    for n, arc in enumerate(arcs, 2):
        name = "Cloud Voyage - " + arc
        path = f"{name}/{name}.S{n:02}E02.1080p.BDrip.x265.mkv"
        mp = dict(kind="episode", media_id=898, season=n, episodes=[2])
        row = run(path, [show], mp=mp)
        assert (row.action, row.season, row.episodes) == ("episode", n, (2,)), row
        for bad in (None, dict(mp, season=1), dict(mp, episodes=[3]), dict(mp, media_id=897)):
            assert run(path, [show], mp=bad).action == "hold"
        for wrong in (path.replace(f"S{n:02}E02", "S01E02"), path.replace(f"S{n:02}E02", "02"),
                      path.replace(f"S{n:02}E02", "S00E01"), path.replace(".S0", ".Unknown.S0"),
                      path.replace(".S0", ".Part.2.S0"), path.replace(".S0", ".OVA.S0"),
                      path.replace(".S0", ".真人版.S0"), path.replace("E02", "E02 [08]"),
                      path.replace("E02", "E72")):
            assert run(wrong, [show], mp=mp).action == "hold", wrong
        for names in ({}, {"1": arc}, {str(n): [arc, "第1季"]}, {"0": arc, str(n): arc},
                      {"1": arc, str(n): arc}, {str(n): [arc + " Extra"]}):
            assert run(path, [dict(show, season_names=names)], mp=mp).action == "hold", names
    first = "Cloud Voyage.S01E01.mkv"
    old = tv(899, "Cloud Voyage", 1997, [0, 3])
    mp = dict(kind="episode", media_id=898, season=1, episodes=[1])
    assert run(first, [show, old], mp=mp).action == "hold"
    assert run("Cloud Voyage (2018)/" + first, [show, old], mp=mp).media_id == 898
