"""글 링크(URL) 정규화와 매체 표기(실명블로그/익명블로그/카페).

`모든 글 발행 시트`에는 크루가 naver.me 단축 주소를 그대로 붙이는 일이 많다.
순위 집계는 '우리 글'을 링크로 가려내므로, 모든 링크를 실제 글 주소로 바꾼 뒤
(매체, 채널, 글번호) 세 값으로 비교한다.
"""

import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

LOG = logging.getLogger(__name__)

MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-G991N) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)

BLOG_PATH_RE = re.compile(r"blog\.naver\.com/([A-Za-z0-9_.\-]+)/(\d+)")
BLOG_POSTVIEW_RE = re.compile(r"blog\.naver\.com/PostView\.naver\?(.+)")
BLOG_REDIRECT_RE = re.compile(r"blog\.naver\.com/([A-Za-z0-9_.\-]+)\?(.+)")
CAFE_PATH_RE = re.compile(r"cafe\.naver\.com/([A-Za-z0-9_.\-]+)/(\d+)")
CAFE_READ_RE = re.compile(r"cafe\.naver\.com/ArticleRead\.nhn\?(.+)")
CAFE_FE_RE = re.compile(r"cafe\.naver\.com/ca-fe/cafes/(\d+)/articles/(\d+)")
SHORT_HOSTS = ("naver.me",)


@dataclass(frozen=True)
class Target:
    kind: str  # "blog" | "cafe" | "other"
    owner: str  # 블로그 아이디 / 카페 아이디(슬러그 또는 숫자)
    post: str  # 글번호
    url: str  # 정규화된 주소

    @property
    def key(self):
        return (self.kind, self.owner.lower(), self.post)


def _query_value(query: str, name: str):
    for key, values in urllib.parse.parse_qs(query).items():
        if key.lower() == name.lower() and values:
            return values[0]
    return None


def _from_blog(owner: str, post: str) -> Target:
    owner = owner.lower()
    return Target("blog", owner, str(post), f"https://blog.naver.com/{owner}/{post}")


def _from_cafe(owner: str, post: str) -> Target:
    owner = str(owner).lower()
    return Target("cafe", owner, str(post), f"https://cafe.naver.com/{owner}/{post}")


def parse_target(url: str) -> Target:
    """주소를 (매체, 채널, 글번호)로 읽는다. 글 주소가 아니면 kind="other"."""
    text = (url or "").strip()
    if not text:
        return Target("other", "", "", "")

    match = BLOG_POSTVIEW_RE.search(text)
    if match:
        query = match.group(1)
        blog_id = _query_value(query, "blogId")
        log_no = _query_value(query, "logNo")
        if blog_id and log_no:
            return _from_blog(blog_id, log_no)

    match = BLOG_PATH_RE.search(text)
    if match:
        return _from_blog(match.group(1), match.group(2))

    match = BLOG_REDIRECT_RE.search(text)
    if match:
        log_no = _query_value(match.group(2), "logNo")
        if log_no:
            return _from_blog(match.group(1), log_no)

    match = CAFE_FE_RE.search(text)
    if match:
        return _from_cafe(match.group(1), match.group(2))

    match = CAFE_READ_RE.search(text)
    if match:
        query = match.group(1)
        club_id = _query_value(query, "clubid") or _query_value(query, "cafeId")
        article_id = _query_value(query, "articleid") or _query_value(query, "articleId")
        if club_id and article_id:
            return _from_cafe(club_id, article_id)

    match = CAFE_PATH_RE.search(text)
    if match:
        return _from_cafe(match.group(1), match.group(2))

    parsed = urllib.parse.urlparse(text)
    return Target("other", parsed.netloc, "", text)


def is_short_link(url: str) -> bool:
    host = urllib.parse.urlparse((url or "").strip()).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in SHORT_HOSTS)


def resolve_short_link(url: str, timeout: int = 15) -> str:
    """naver.me 같은 단축 주소를 실제 글 주소로 바꾼다.

    HEAD를 먼저 시도하고, 막히면 GET으로 1바이트만 받아 리다이렉트를 따라간다.
    실패하면 원래 주소를 그대로 돌려준다(그 행은 매체를 확인하지 못한 것으로 남는다).
    """
    current = url
    headers = {"User-Agent": MOBILE_UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    for _ in range(5):
        if not is_short_link(current):
            return current
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(current, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    final = resp.geturl()
                    if method == "GET":
                        resp.read(1)
                if final and final != current:
                    current = final
                    break
            except urllib.error.HTTPError as exc:
                location = exc.headers.get("Location") if exc.headers else None
                if location:
                    current = urllib.parse.urljoin(current, location)
                    break
            except Exception as exc:  # noqa: BLE001 - 해석 실패는 원 주소 유지
                LOG.warning("단축 주소 확인 실패(%s): %s", current, exc)
                return url
        else:
            return url
    return current


def canonical_target(url: str) -> Target:
    """단축 주소를 풀고 정규화한다."""
    text = (url or "").strip()
    if is_short_link(text):
        text = resolve_short_link(text)
    return parse_target(text)


def same_target(left: Target, right: Target) -> bool:
    """같은 글인지 비교한다. 카페는 슬러그/숫자 아이디가 섞여도 글번호로 맞춘다."""
    if left.kind != right.kind or not left.kind or left.kind == "other":
        return False
    if left.post != right.post:
        return False
    if left.owner == right.owner:
        return True
    return left.owner.isdigit() or right.owner.isdigit()


def media_label(target: Target, config: dict) -> str:
    """C열에 넣을 매체 표기. 모르는 블로그/카페는 아이디를 그대로 보여 준다."""
    blog_types = config.get("blog_types") or {}
    cafe_names = config.get("cafe_names") or {}
    if target.kind == "blog":
        kind = blog_types.get(target.owner)
        return f"{kind} / {target.owner}" if kind else f"블로그 / {target.owner}"
    if target.kind == "cafe":
        name = cafe_names.get(target.owner)
        return f"카페 / {name}" if name else f"카페 / {target.owner}"
    host = urllib.parse.urlparse(target.url).netloc or target.owner
    return f"기타 / {host}" if host else "기타"
