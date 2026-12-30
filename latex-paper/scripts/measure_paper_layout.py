#!/usr/bin/env python3
"""Count manuscript sections or inspect an existing PDF. No TeX execution."""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import re
from collections import Counter
from pathlib import Path

SP_PER_BP = 65536 * 72.27 / 72  # TeX scaled points per PDF point
ZONES = ("abstract", "main", "methods", "captions")
DEFAULTS = {
    "abstract": "abstract,摘要",
    "methods": "methods,materials and methods,online methods,方法,材料与方法",
    "captions": "figure legends,figure captions,图注,图题",
}
BACK = {
    "references": r"references|bibliography|参考文献",
    "appendix": r"appendi(?:x|ces)(?:\s.*)?|附录.*",
    "biographies": r"(?:author\s+)?biograph(?:y|ies)|作者简介",
}
SUPP = r"supplement(?:ary)?(?:\s.*)?|supporting information|补充材料.*"
CAP = re.compile(
    r"^(?P<supp>supplementary\s+|补充)?(?P<kind>fig(?:ure)?\.?|table|图|表)\s*"
    r"(?P<num>S?\d+|[IVXLCDM]+)(?![a-z0-9])"
    r"(?=$|[.．:：、\s|(（])", re.I)
FLOAT = re.compile(r"\\begin\{((?:figure|table)\*?)\}(.*?)\\end\{\1\}", re.S)
MATH = re.compile(
    r"\\begin\{((?:equation|align|gather|multline|displaymath|eqnarray|math)\*?)\}.*?\\end\{\1\}"
    r"|\\\[.*?\\\]|\\\(.*?\\\)|\$\$.*?\$\$|(?<!\\)\$.*?(?<!\\)\$", re.S)
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$|\\(section|chapter)\*?(?:\[[^]]*\])?\{(.+?)\}$")
OPT = r"(?:\s*\[[^\]]*\])*"
ARG = r"\{((?:[^{}]|\{[^{}]*\})*)\}"


def read(path):
    return path.read_text(encoding="utf-8-sig", errors="replace")


def tex_source(path, parents=()):
    if path in parents:
        raise ValueError(f"Circular input: {path}")
    raw = re.sub(r"(?<!\\)%.*", "", read(path))

    def expand(m):
        child = Path(m[1])
        if not child.suffix:
            child = child.with_suffix(".tex")
        root = parents[0].parent if parents else path.parent
        return "\n" + tex_source((root / child).resolve(), parents + (path,)) + "\n"

    return re.sub(r"\\(?:input|include)\s*\{([^}]+)\}", expand, raw)


LINK = r"\[([^]]*)\]\([^)]+\)(?:[ \t]*\{[^}\n]*\})?"


def without_simulation_notes(source):
    skip = 0
    for line in source.splitlines():
        heading = HEADING.match(line)
        if heading and heading[1]:
            level = len(heading[1])
            if skip and level <= skip:
                skip = 0
            if not skip and re.fullmatch(r"(?:模拟数据来源|Simulated Data Sources)(?:\s*[（(].*[）)])?",
                                         heading[2], re.I):
                skip = level
        if not skip and not re.match(r"^\s*(?:>\s*)?(?:带底色数值为模拟数据|Highlighted values are simulated\.)", line, re.I):
            yield line


def clean(text):
    text = re.sub(r"</?mark\b[^>]*>", "", text, flags=re.I)
    text = re.sub(r"\\(?:markboth|setcounter|addtocounter)" + ARG + ARG, " ", text)
    text = re.sub(r"\\(?:[a-zA-Z]*cite[a-zA-Z]*|(?:eq|auto|page|c|C)?ref|label|url|href|"
                  r"includegraphics|bibliography\w*|begin|end|vspace|hspace|textcolor|"
                  r"author|title|reserve|thanks|documentclass|usepackage|typeout)"
                  r"\*?" + OPT + r"\s*" + ARG, " ", text)
    text = re.sub("!?" + LINK, r" \1 ", text)
    text = re.sub(r"\[[^]\n]*@[^]\n]*\]|https?://\S+|\\[a-zA-Z@]+\*?", " ", text)
    return text


def count(text):
    plain = clean(text)
    return dict(words=len(re.findall(r"[a-zA-Z]+(?:[-'’][a-zA-Z]+)*", plain)),
                han=len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", plain)))


def normalize(title):
    return re.sub(r"^(?:(?:[IVX]+|\d+(?:\.\d+)*)[.、]?\s+)", "", title.strip(), flags=re.I).casefold()


def section_zone(title, rules):
    title = normalize(title)
    for zone, names in rules.items():
        if title in names:
            return zone
    if re.fullmatch(SUPP, title):
        return "supplement"
    if any(re.fullmatch(p, title) for p in BACK.values()) or re.fullmatch(
            r"acknowledg[e]?ments?|keywords|index terms|致谢|关键词", title):
        return "other"
    return "main"


def text_report(source, tex=False, rules=None, include=("main",), limits=None):
    """Count top-level prose and outer captions, keeping supplement numbers separate."""
    rules = rules or {k: v.split(",") for k, v in DEFAULTS.items()}
    source = re.sub(r"<!--.*?-->|^\x60{3}.*?^\x60{3}.*?$", "", source, flags=re.S | re.M)
    if not tex:
        source = re.sub(r"^%.*$", "", source, flags=re.M)
        source = "\n".join(without_simulation_notes(source))
    if tex:
        source = source.split(r"\begin{document}")[-1].split(r"\end{document}")[0]
        source = re.sub(r"(?<!\\)%.*", "", source)
        source = re.sub(r"\\begin\{(thebibliography|IEEEbiography\w*|IEEEkeywords)\}.*?\\end\{\1\}",
                        "\n", source, flags=re.S)
        source = re.sub(r"\\begin\{abstract\}", "\n## Abstract\n", source)
        source = re.sub(r"\\end\{abstract\}", "\n## Main\n", source)
        source = re.sub(r"\\(?:sub)+section\*?" + OPT + ARG, " ", source)
        source = re.sub(r"\\(?:section|chapter)\*?" + OPT + ARG, lambda m: "\n## "+m[1]+"\n", source)
        source = re.sub(r"\\appendi(?:x|ces)\b", "\n## Appendix\n", source)
    source = re.sub(r"\\def\\LTcaptype\{none\}", "", source)
    source = re.sub(r"\\begin\{(tabular[x*]?|longtable)\}.*?\\end\{\1\}", " ", source, flags=re.S)
    source = MATH.sub(" \x01 ", source)
    source = re.sub(r"\\(?:IEEEpubid|IEEEauthorblock[AN]|date)\s*" + ARG, " ", source)
    source = re.sub(r"\\setcounter\{(figure|table)\}\{(\d+)\}", r"\nCOUNTER:\1:\2\n", source)
    floats = []

    def capture(m):
        floats.append((m[1], m[2]))
        return f"\n\x02{len(floats)-1}\n"

    source = FLOAT.sub(capture, source)
    lines = source.split("\n")
    levels = Counter(len(m[1]) for line in lines if (m := HEADING.match(line)) and m[1])
    depth = 2 if levels[1] <= 1 and levels[2] else min(levels, default=1)
    sections, captions, sizes = [], {}, []
    seen = set()
    serial = Counter()
    zone, title = "main", "Main"
    prose = []
    supplement = appendix = False
    in_table = False

    def flush():
        text = "\n".join(prose)
        counts = count(text)
        if zone in ZONES and (any(counts.values()) or "\x01" in text):
            sections.append(dict(title=title, zone=zone, **counts, formulas=text.count("\x01")))
        prose.clear()

    for i, raw in enumerate(lines):
        line = raw.strip()
        counter = re.fullmatch(r"COUNTER:(figure|table):(\d+)", line)
        if counter:
            serial[supplement, counter[1]] = int(counter[2])
            continue
        h = HEADING.match(line)
        if h:
            if h[1] and len(h[1]) > depth:
                continue
            flush()
            title = (h[2] or h[4]).strip("* ")
            zone = section_zone(title, rules)
            if h[1] == "#" and i == 0 and zone == "main" and levels[1] == 1:
                title = "Main"
            appendix = appendix or bool(re.fullmatch(BACK["appendix"], normalize(title)))
            if appendix and zone == "main":
                zone = "other"
            supplement = zone == "supplement" or (supplement and len(h[1]) >= depth)
            if supplement:
                zone = "supplement"
            continue
        if line.startswith("\x02"):
            env, body = floats[int(line[1:])]
            kind = env.rstrip("*")
            outer = re.sub(r"\\begin\{(subfigure|subtable)\}.*?\\end\{\1\}", "", body, flags=re.S)
            match = re.search(r"\\caption\*?" + OPT + r"\s*" + ARG, outer)
            caption = match[1] if match else ""
            is_supp = supplement or bool(re.match(r"Supplementary\b|补充", caption, re.I))
            key = (is_supp, kind)
            if r"\ContinuedFloat" not in body or not serial[key]:
                serial[key] += 1
            num = str(serial[key])
            dimensions = re.findall(r"(?:width|height)\s*=\s*[^,\]\n]+|\\rule\{0pt\}\{[^}]+\}", body)
            sizes.append(dict(kind=kind, number=num, supplement=is_supp, columns=2 if "*" in env else 1,
                              dimensions=dimensions))
        else:
            if "|" in line and (line.startswith("|") or in_table or
                                (i+1 < len(lines) and re.match(r"^\s*\|?:?-{3,}", lines[i+1]))):
                in_table = True
                continue
            in_table = False
            line = line.replace("**", "").replace("__", "").strip()
            line = re.sub("^!" + LINK + "$", r"\1", line)
            match = CAP.match(line)
            if not match or re.match(r"^(?:shows?|illustrates?|presents?|is|lists?|compares?|summarizes?|depicts?)\b|^(?:显示|给出|表明|所示|展示)",
                                     line[match.end():].strip(), re.I):
                prose.append(line)
                continue
            kind = "table" if match["kind"].lower() in ("table", "表") else "figure"
            num = match["num"].upper()
            is_supp = supplement or bool(match["supp"]) or num.startswith("S")
            num = num.removeprefix("S")
            caption = line[match.end():]
        key = (is_supp, kind, num)
        if not is_supp:
            panel = re.match(r"\s*[(（]([a-z])[)）]", caption, re.I)
            label = panel[1].lower() if panel else ""
            captions.setdefault((key, label), caption[panel.end():] if panel else caption)
        seen.add(key)
    flush()
    zones = {z: {k: sum(s[k] for s in sections if s["zone"] == z) for k in ("words", "han")}
             for z in ZONES}
    for k, n in count("\n".join(captions.values())).items():
        zones["captions"][k] += n
    total = {k: sum(zones[z][k] for z in set(include)) for k in ("words", "han")}
    items = {}
    for flag, name in [(False, "main"), (True, "supplement")]:
        items[name] = {kind+"s": sum(f == flag and t == kind for f, t, _ in seen)
                       for kind in ("figure", "table")}
        items[name]["combined"] = sum(items[name].values())
    actual = dict(words=total["words"], **items["main"])
    return dict(zones=zones, included=list(include), total=total, sections=sections,
                displays=items, float_sizes=sizes,
                over_by={k: actual[k]-v for k, v in (limits or {}).items() if v is not None})


def diagnostics(log, blg=""):
    # TeX wraps terminal output at max_print_line, often in the middle of a word.
    lines = log.splitlines()
    data = "".join(s + ("" if len(s) == 79 else "\n") for s in lines)
    widths = re.findall(r"Overfull \\hbox\s*\(([\d.]+)pt too wide", data)
    return dict(errors=len(re.findall(r"^!|^.*?:\d+: (?:LaTeX Error|Undefined control sequence)", data, re.M))
                + len(re.findall(r"^(?:I couldn't open|I was expecting|Repeated entry|Illegal,|.*---line \d+)",
                                 blg, re.M)),
                undefined=len(re.findall(r"(?:Citation|Reference) .*?undefined", data, re.I))
                + len(re.findall(r"Warning--I didn't find a database entry", blg)),
                duplicate_labels=len(re.findall(r"Label .*?multiply defined", data, re.I)),
                overfull=len(widths), over_10pt=sum(float(w) > 10 for w in widths),
                log_present=bool(log), blg_present=bool(blg))


def aux_info(aux):
    starts, floats = {}, {}
    for line in aux.splitlines():
        rec = re.search(r"\\contentsline\s*\{(section|chapter|figure|table)\}\s*\{(.*?)}\s*\{(\d+)\}", line)
        if not rec:
            continue
        kind, title, page = rec[1], rec[2], int(rec[3])
        if kind in ("figure", "table"):
            number = re.search(r"\\numberline\s*\{([A-Za-z0-9]+)\}", title)
            if number:
                floats[(kind, number[1].upper())] = page
        else:
            name = re.sub(r"\\numberline\s*\{[^}]*\}", "", title).strip()
            zone = next((k for k, p in BACK.items() if re.fullmatch(p, name, re.I)), "main")
            starts.setdefault(zone, page)
    return starts, floats


def layout_geometry(log, pages, columns):
    # PDF coordinates use big points, TeX logs use printer's points.
    dims = re.search(r"LAYOUT:([\d.-]+)pt,([\d.]+)pt,([12])", log)
    if dims:
        return float(dims[1])*72/72.27, float(dims[2])*72/72.27, columns or int(dims[3]), "log"
    w, h, _ = pages[0]
    if not columns:
        right = sum(w/2 <= x < .61*w and end-x > .15*w for w, _, lines in pages
                    for x, _, end, _, _ in lines)
        left = sum(x < w*.25 and .35*w < end < .51*w for w, _, lines in pages
                   for x, _, end, _, _ in lines)
        columns = 2 if right and left else 1
    return .075*h, .84*h, columns, "estimated"


def extract_pages(doc):
    pages = []
    for page in doc:
        lines = []
        w, h = page.rect.width, page.rect.height
        for block in page.get_text("dict", flags=0)["blocks"]:
            for line in block.get("lines", []):
                text = "".join(s["text"] for s in line["spans"]).strip()
                if text:
                    lines.append((*line["bbox"], text))
        pages.append((w, h, lines))
    return pages


def pdf_report(path, tex=None, cn_md=None, columns=None, target=None, **options):
    import fitz

    def side(ext):
        for stem in (path, tex):
            if stem and stem.with_suffix(ext).is_file():
                return read(stem.with_suffix(ext))
        return ""

    report = text_report(tex_source(tex.resolve()), tex=True, **options) if tex else None
    wide = {(item["kind"], item["number"]) for item in report["float_sizes"]
            if item["columns"] == 2 and not item["supplement"]} if report else set()
    log = side(".log")
    starts, locations = aux_info(side(".aux"))
    with fitz.open(path) as doc:
        pages = extract_pages(doc)
        images = [info["bbox"] for info in doc[-1].get_image_info()]
    top, height, ncols, geometry = layout_geometry(log, pages, columns)
    bottoms = [top] * ncols
    repeated = Counter(t for _, h, lines in pages
                       for t in {text for _, y, _, _, text in lines if y < h*.1 or y > h*.90})
    ref_pos = None
    candidates, page_lines = [], []
    body_end = None
    end_pos = None
    for page, (w, h, lines) in enumerate(pages, 1):
        kept = []
        for x, y, end, bottom, t in lines:
            edge = y < h*.1 or y > h*.90
            if bottom < top or y > top+height or (edge and (re.fullmatch(r"\d+", t) or
                    (geometry == "estimated" and repeated[t] > 1))):
                continue
            if page == 1 and y > h*.79 and re.search(r"©|copyright|personal use|authorized licensed|"
                                                     r"IEEE.*permission|all rights reserved|[0-9]{4}-[0-9]{4}/", t, re.I):
                continue
            col = int(ncols == 2 and x >= w/2)
            pos = (page, col, y)
            heading = normalize(t)
            for k, pat in BACK.items():
                if re.fullmatch(pat, heading) and starts.get(k, page) == page:
                    starts.setdefault(k, page)
                    if k == "references" and ref_pos is None:
                        ref_pos = pos
                    end_pos = min(pos, end_pos or pos)
            cap = CAP.match(t)
            spans_columns = x < w*.45 and end > w*.55
            if cap and (re.match(r"[.:：．]", t[cap.end():]) or not t[cap.end():].strip()):
                key = ("table" if cap["kind"].lower() in ("table", "表") else "figure", cap["num"].upper())
                locations.setdefault(key, page)
                candidates.append((key, pos))
                spans_columns |= key in wide
            kept.append((pos, t))
            if page == len(pages):
                bottoms[col] = max(bottoms[col], bottom)
                if ncols == 2 and spans_columns:
                    bottoms = [max(b, bottom) for b in bottoms]
        page_lines.append(kept)
    first_back = min((v for k, v in starts.items() if k in BACK), default=len(pages)+1)
    caption_positions = {p for _, p in candidates}
    for lines in page_lines:
        for pos, t in lines:
            if pos[0] < first_back or (pos[0] == first_back and end_pos and pos < end_pos):
                if (pos not in caption_positions and "TEMP-FIG" not in t
                        and pos[0] >= starts.get("main", 1)):
                    body_end = pos[0] if body_end is None else max(pos[0], body_end)
    for x, _, end, bottom in images:
        if top <= bottom <= top+height+2:
            for i in range(ncols):
                if x < (i+1)*w/ncols and end > i*w/ncols:
                    bottoms[i] = max(bottoms[i], bottom)
    reserve_pos = re.findall(r"RESERVE:(\d+),(\d+),(\d+)", log)
    for p, x, y in reserve_pos:
        if int(p) == len(pages):
            col = int(ncols == 2 and int(x)/SP_PER_BP >= w/2)
            bottoms[col] = max(bottoms[col], h-int(y)/SP_PER_BP)
    last = [dict(bottom_pt=round(b, 2), remaining=round(max(0, 1-(b-top)/height), 4)) for b in bottoms]
    free = sum(c["remaining"] for c in last)/ncols
    floats = []
    for key, page in locations.items():
        pos = next((p for k,p in candidates if k == key and p[0] == page), None)
        refs = starts.get("references")
        late = None if refs is None else page > refs
        if page == refs:
            late = pos > ref_pos if pos and ref_pos else None
        term = r"Fig(?:ure)?\.?|图" if key[0] == "figure" else r"Table|表"
        mention = re.compile(rf"(?:{term})\s*{re.escape(key[1])}(?![a-z0-9])", re.I)
        first = next((p[0] for lines in page_lines for p, t in lines
                      if p not in caption_positions and "TEMP-FIG" not in t and mention.search(t)), None)
        floats.append(dict(kind=key[0], number=key[1], page=page,
                           first_mention=first, after_references=late))
    # Short captions and table cells can look like prose. Flag candidates for visual review.
    possible = [i for i, lines in enumerate(page_lines, 1)
                if any(f["page"] == i for f in floats)
                and sum(len(t.split()) >= 6 and not CAP.match(t) for _, t in lines) <= 2
                and i not in starts.values()]
    if body_end in possible and body_end > 1:
        body_end = max((i for i in range(1, body_end) if i not in possible), default=None)
    starts.setdefault("main", 1 if body_end else None)
    measured = dict(pages=len(pages), starts={k: starts.get(k) for k in ("main", *BACK)},
                    body_end=body_end, geometry=geometry, last_columns=last,
                    remaining=round(free, 4), floats=floats, possible_float_pages=possible,
                    diagnostics=diagnostics(log, side(".blg")), text=None, estimates=None)
    if tex:
        raw = read(tex)
        measured["text"] = report
        reserves = {kind: len(re.findall(fr"%\s*TEMP-{kind}-RESERVE\b", raw)) for kind in ("REF","BIO")}
        used = len(pages)-free
        reserve_pages = {}
        for kind in reserves:
            lines = re.findall(fr"\\reserve\{{([\d.]+)\}}[^\n%]*%\s*TEMP-{kind}-RESERVE\b", raw)
            reserve_pages[kind] = round(sum(map(float, lines))*12/height/ncols, 3) if lines else None
        # Fractions of the last body page and explicit float heights are estimates.
        body = used
        if first_back <= len(pages):
            body = first_back-1
            if end_pos and end_pos[0] == first_back:
                body += (end_pos[1]+max(0, (end_pos[2]-top)/height))/ncols
            elif body_end == first_back:
                body += 0.5
        elif possible and possible[-1] == len(pages) and body_end:
            body = min(body, body_end)
        float_area = 0
        for item in report["float_sizes"]:
            cm = sum(float(v) for v in re.findall(r"(?:height\s*=\s*|\\rule\{0pt\}\{)([\d.]+)\s*cm",
                                                  " ".join(item["dimensions"])))
            area = cm*72/2.54/height*min(1, item["columns"]/ncols)
            item["estimated_pages"] = round(area, 3) if area else None
            if not item["supplement"] and not any(
                    f["kind"] == item["kind"] and f["number"] == item["number"]
                    and (f["after_references"] or (body_end and f["page"] > body_end))
                    for f in floats):
                float_area += area
        prose = max(0, body-float_area)
        sections = [s for s in report["sections"] if s["zone"] != "captions"]
        words = sum(s["words"] for s in sections)
        for s in sections:
            s.update(estimated=True, pages=round(prose*s["words"]/words, 3) if words else None,
                     check_equations=bool(s["formulas"] and 100*s["formulas"] >= s["words"]))
        cn = text_report(read(cn_md), rules=options.get("rules")) if cn_md else None
        ratio = sum(cn["zones"][z]["han"] for z in ZONES[:-1])/words if cn and words else None
        change = round(((target or len(pages))-used)*words/prose) if prose and words else None
        measured["estimates"] = dict(estimated=True, prose_pages=round(prose, 3),
            back_matter_and_late_floats=round(max(0, used-body), 3), reserves=reserves,
            reserve_pages_at_12pt=reserve_pages, positions_recorded=len(reserve_pos),
            han_per_word=round(ratio, 3) if ratio else None,
            target_pages=target or len(pages), change_words=change,
            change_han=round(change*ratio) if ratio and change is not None else None)
    return measured


def print_summary(result):
    text = result
    if "pages" in result:
        print("PDF pages", result["pages"], "body ends", result["body_end"], result["starts"])
        print("Last page free", f"{result['remaining']:.1%}", result["geometry"], result["last_columns"])
        print("Diagnostics", result["diagnostics"])
        print("Possible float pages", result["possible_float_pages"])
        for item in result["floats"]:
            print(item["kind"], item["number"], "first mention", item["first_mention"],
                  "page", item["page"], "after references", item["after_references"])
        if result["estimates"]:
            print("Estimates", result["estimates"])
        text = result["text"]
    if text:
        print("Zone\tWords\tHan")
        for name, counts in [*text["zones"].items(), ("Total", text["total"])]:
            print(name, counts["words"], counts["han"], sep="\t")
        print("Displays", text["displays"], "over by", text["over_by"])
        print("Section\tWords\tHan\tEstimated pages")
        for s in text["sections"]:
            print(s["title"], s["words"], s["han"], s.get("pages", "-"),
                  "check equations" if s.get("check_equations") else "", sep="\t")
        for item in text["float_sizes"]:
            print(item["kind"], item["number"], item["dimensions"], "estimated pages",
                  item.get("estimated_pages"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("text", "pdf"):
        p = modes.add_parser(name)
        if name == "text":
            p.add_argument("--input", type=Path, required=True)
        else:
            p.add_argument("--pdf", type=Path, required=True)
            p.add_argument("--tex", type=Path)
            p.add_argument("--cn-md", type=Path)
            p.add_argument("--columns", type=int, choices=[1, 2])
            p.add_argument("--target-pages", type=float)
        for zone in ZONES:
            p.add_argument("--"+zone+"-sections", help="comma-separated section names")
        p.add_argument("--include", default="main", help="comma-separated zones for the word limit")
        for key in ("words", "figures", "tables", "combined"):
            p.add_argument("--max-"+key, type=int)
        p.add_argument("--pretty", action="store_true", help="print a concise table instead of JSON")
    args = parser.parse_args()
    rules = {}
    for z in ZONES:
        names = getattr(args, z+"_sections")
        if names is not None:
            rules[z] = [normalize(n) for n in names.split(",")]
    for z, names in DEFAULTS.items():
        rules.setdefault(z, names.split(","))
    include = [z.strip() for z in args.include.split(",")]
    if set(include)-set(ZONES):
        parser.error("unknown zone, choose from "+", ".join(ZONES))
    limits = {k: getattr(args, "max_"+k) for k in ("words", "figures", "tables", "combined")}
    options = dict(rules=rules, include=include, limits=limits)
    try:
        if args.mode == "text":
            tex = args.input.suffix.lower() == ".tex"
            result = text_report(tex_source(args.input.resolve()) if tex else read(args.input), tex, **options)
        else:
            result = pdf_report(args.pdf, args.tex, args.cn_md, args.columns, args.target_pages, **options)
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    if args.pretty:
        print_summary(result)
    else:
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
