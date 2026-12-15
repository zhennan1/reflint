"""确定性字段比对。结论依据全部来自这里的规则，LLM 不参与打分。"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import List, Optional, Set, Tuple

from .models import Candidate, FieldDiff, Reference, Severity

# 阈值。改动需要在 eval/ 上重新跑评测，并在 PR 里附上前后指标。
SAME_TITLE = 0.93  # 以上视为同一标题
CLOSE_TITLE = 0.80  # 介于两者之间：可能是同一文献但标题被改动过
UNRELATED_TITLE = 0.50  # 以下视为完全不同的文献


def normalize(s: Optional[str]) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def title_similarity(a: Optional[str], b: Optional[str]) -> float:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # TODO(matching): 处理副标题（"Title: Subtitle" 只写了主标题）的情况，目前会被扣分
    return SequenceMatcher(None, na, nb).ratio()


CJK = re.compile(r"[一-鿿]")
# NFKD 拆不开的拉丁字母
_FOLD = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ð": "d", "ı": "i", "ß": "ss", "æ": "ae", "œ": "oe"})
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}

FamilyName = Tuple[str, ...]  # 按词拆开的姓，如 ("van", "der", "maaten")


def _name_words(s: str) -> List[str]:
    """归一化并去掉变音符号（Müller / Muller、Łukasz / Lukasz 视为相同）。"""
    s = unicodedata.normalize("NFKD", normalize(s).translate(_FOLD))
    return "".join(c for c in s if not unicodedata.combining(c)).split()


def _is_initials(token: str) -> bool:
    """"A"、"A."、"D.P."、"J.-Y."、"KM" 这类名字首字母。"""
    letters = re.sub(r"[.\-‐–]", "", token)
    if not (letters.isalpha() and letters.isupper()):
        return False
    return len(letters) <= 2 or (len(letters) == 3 and "." in token)


def family_names(name: str) -> Set[FamilyName]:
    """一个姓名可能的姓。写法有歧义时返回多个，比对时任一个对上即可。

    GB/T 7714 和不少期刊把姓写在前面、名缩写在后面且不加逗号（"Vaswani A"、"Kingma D P"），
    这时最后一个词是名的首字母，不是姓。
    """
    name = name.strip()
    if CJK.search(name):
        # 中文姓名整体比较。有的数据库按"名 姓"存（"志华 周"），两种顺序都接受
        parts = name.replace(",", " ").replace("，", " ").split()
        return {("".join(parts),), ("".join(reversed(parts)),)} if parts else set()
    if "," in name:  # "Vaswani, Ashish"
        family = tuple(_name_words(name.split(",")[0]))
        return {family} if family else set()

    tokens = [t for t in name.split() if _name_words(t)]
    while len(tokens) > 1 and _name_words(tokens[-1])[-1] in _SUFFIXES:
        tokens.pop()
    if not tokens:
        return set()

    trailing = 0
    while trailing < len(tokens) - 1 and _is_initials(tokens[-1 - trailing]):
        trailing += 1
    head = tokens[: len(tokens) - trailing]
    found: Set[FamilyName] = set()
    if trailing and any(len(w) > 1 for t in head for w in _name_words(t)):
        found.add(tuple(w for t in head for w in _name_words(t)))  # 姓在前："Van Der Maaten L"
    # 末尾是单个字母时一定是名的首字母；是两个大写字母时也可能是短姓（"Kaiming HE"）
    if not found or len(_name_words(tokens[-1])[0]) > 1:
        rest = list(tokens)
        while len(rest) > 1 and _is_initials(rest[0]):
            rest.pop(0)
        found.add(tuple(_name_words(rest[-1])))  # 姓在后："A. Vaswani"、"Ashish Vaswani"
    return found


def same_person(a: str, b: str) -> bool:
    """按姓判断两个写法可能是同一人。名的缩写写法太多，不参与判断。"""
    for x in family_names(a):
        for y in family_names(b):
            short, long = sorted((x, y), key=len)
            if long[-len(short):] == short:  # "Maaten" 与 "van der Maaten"
                return True
    if CJK.search(a) or CJK.search(b):
        return False
    words = _name_words(a)  # 全名只是姓名顺序不同："Zhang Wei" / "Wei Zhang"
    return len(words) > 1 and sorted(words) == sorted(_name_words(b))


def compare_authors(ours: List[str], theirs: List[str]) -> Tuple[Severity, str]:
    # TODO(matching): 中文作者的拼音写法（"Zhang San" vs "张三"）目前无法匹配
    ours = [x for x in ours if family_names(x)]
    theirs = [x for x in theirs if family_names(x)]
    if not ours or not theirs:
        return Severity.OK, ""
    missing = [x for x in ours if not any(same_person(x, y) for y in theirs)]
    if ours[0] in missing:
        return Severity.MAJOR, "第一作者不一致"
    if missing:
        return Severity.MINOR, f"{len(missing)} 位作者未在记录中找到"
    return Severity.OK, ""


def _is_generic_title(title: Optional[str]) -> bool:
    """"机器学习"、"Deep Learning" 这类很短的题名，同名的不同文献很常见。"""
    t = normalize(title)
    return len(t.replace(" ", "")) <= 6 if CJK.search(t) else len(t.split()) <= 2


def is_homonym(ref: Reference, cand: Candidate) -> bool:
    """题名相同或相近，但作者对不上，很可能是另一篇同名文献。

    第一作者对不上，并且满足以下任一条：题名很短；题名只是相近；
    其余作者也没有一位重合，年份又相差两年以上。
    标识符一致时不算。一方是中文姓名、另一方是拼音时作者无法比较，
    只在题名有出入、年份又相差两年以上时才算。
    """
    if ref.doi and cand.doi and ref.doi.lower() == cand.doi.lower():
        return False
    if ref.arxiv_id and cand.source == "arxiv" and cand.record_id == ref.arxiv_id:
        return False
    ours = [x for x in ref.authors if family_names(x)]
    theirs = [x for x in cand.authors if family_names(x)]
    if not ours or not theirs:
        return False
    year_differs = bool(ref.year and cand.year and abs(ref.year - cand.year) > 1)
    if any(map(CJK.search, ours)) != any(map(CJK.search, theirs)):
        # 作者无法比较；题名只是相近、年份又差得多时，没有依据认定是同一篇
        same_title = normalize(ref.title) in map(normalize, [cand.title, *cand.other_titles])
        return year_differs and not same_title
    if any(same_person(ours[0], y) for y in theirs):
        return False
    if _is_generic_title(ref.title):
        return True
    if max(title_similarity(ref.title, t) for t in [cand.title, *cand.other_titles]) < SAME_TITLE:
        return True  # 题名和第一作者都对不上，如 GAN 与 Conditional GAN
    return year_differs and not any(same_person(x, y) for x in ours for y in theirs)


def points_elsewhere(ref: Reference, record: Candidate) -> bool:
    """按标识符查到的记录是不是另一篇文献。题名语种不同时无法比较，不算。"""
    titles = [t for t in [record.title, *record.other_titles] if t]
    if not ref.title or not titles:
        return False
    if not any(bool(CJK.search(t)) == bool(CJK.search(ref.title)) for t in titles):
        return False
    return max(title_similarity(ref.title, t) for t in titles) < UNRELATED_TITLE


def compare(ref: Reference, cand: Candidate) -> Tuple[float, List[FieldDiff]]:
    """返回 (标题相似度, 字段差异列表)。记录有多个语种的题名时，取与引用最接近的一个。"""
    sim, title = max(
        ((title_similarity(ref.title, t), t) for t in [cand.title, *cand.other_titles] if t),
        key=lambda pair: pair[0],
        default=(0.0, cand.title),
    )
    diffs: List[FieldDiff] = []

    if ref.title and SAME_TITLE > sim >= CLOSE_TITLE:
        diffs.append(FieldDiff("title", ref.title, title, Severity.MAJOR))
    elif ref.title and sim >= SAME_TITLE and normalize(ref.title) != normalize(title):
        diffs.append(FieldDiff("title", ref.title, title, Severity.MINOR))

    sev, _note = compare_authors(ref.authors, cand.authors)
    if sev != Severity.OK:
        diffs.append(FieldDiff("authors", "; ".join(ref.authors), "; ".join(cand.authors), sev))

    if ref.year and cand.year and ref.year != cand.year:
        # 预印本和正式发表常差一年，算轻微
        sev = Severity.MINOR if abs(ref.year - cand.year) == 1 else Severity.MAJOR
        diffs.append(FieldDiff("year", str(ref.year), str(cand.year), sev))

    if ref.doi and cand.doi and ref.doi.lower() != cand.doi.lower():
        diffs.append(FieldDiff("doi", ref.doi, cand.doi, Severity.MAJOR))

    # TODO(matching): 比对出处（venue）。需要处理缩写（"Proc. NeurIPS" vs
    #   "Advances in Neural Information Processing Systems"），暂不计入结论。
    return sim, diffs


def score(sim: float, diffs: List[FieldDiff]) -> float:
    """用于在多个候选中排序。"""
    penalty = sum(0.1 if d.severity == Severity.MAJOR else 0.02 for d in diffs)
    return sim - penalty
