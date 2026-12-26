"""네이버 블로그 글 목록과 댓글을 공개 엔드포인트로 읽는 모듈."""

from __future__ import annotations

import json
import logging
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

LOG = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

BLOG_NO_RE = re.compile(r"blogNo\s*=\s*'?(\d+)'?")
JSONP_RE = re.compile(r"^[^(]*\((.*)\)\s*;?\s*$", re.S)
EMPTY_BLOG_TEXT = "아직 작성된 글이 없습니다."
LIST_TEMP_ERROR_TEXT = "일시적으로 목록보기 기능에 장애"
# 댓글 API가 success:false 로 돌려주는 일시적 서버 오류 문구(소문자 비교).
COMMENT_TEMP_ERROR_TEXTS = (
    "vertxexception",
    "back-end server error",
    "backend server error",
    "server error",
    "timeout",
    "timed out",
    "일시적",
    "잠시 후",
)
# 1차 실패 뒤 1초, 2차 실패 뒤 2초 기다렸다가 다시 요청한다(총 3회 시도).
COMMENT_RETRY_DELAYS = (1, 2)


class ScoutError(RuntimeError):
    """블로그 조회 실패. '새 댓글 없음'과 구분해 보고하기 위해 따로 만든다."""


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _http_get(url: str, referer: str | None = None, retries: int = 3) -> str:
    last_error: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=HEADERS)
        if referer:
            req.add_header("Referer", referer)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                wait = 4 * (attempt + 1) + random.random()
                LOG.warning("HTTP %s %s -> %.0f초 뒤 재시도", exc.code, url, wait)
                _sleep(wait)
                continue
            raise ScoutError(f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt < retries - 1:
                wait = 4 * (attempt + 1) + random.random()
                LOG.warning("접속 실패 %s (%s) -> %.0f초 뒤 재시도", url, exc, wait)
                _sleep(wait)
                continue
            raise ScoutError(f"접속 실패: {exc}") from exc
    raise ScoutError(f"접속 실패: {last_error}")


def _strip_jsonp(text: str) -> str:
    text = text.strip()
    if text.startswith("{"):
        return text
    m = JSONP_RE.match(text)
    if not m:
        raise ScoutError("JSONP 형식이 아님")
    return m.group(1)


def get_blog_no(blog_id: str) -> str:
    """블로그 아이디로 blogNo(숫자)를 구한다."""
    url = (
        "https://blog.naver.com/PostList.naver"
        f"?blogId={urllib.parse.quote(blog_id)}&widgetTypeCall=true"
    )
    html = _http_get(url)
    m = BLOG_NO_RE.search(html)
    if not m:
        if "존재하지 않는" in html or "블ログ" in html:
            raise ScoutError("블로그 없음/비공개")
        raise ScoutError("blogNo를 찾지 못함")
    return m.group(1)


def _is_empty_blog(blog_id: str, data: dict) -> bool:
    """글 목록 API 오류가 정말 '글이 하나도 없는 빈 블로그'인지 확인한다.

    글 0개인 공개 블로그도 PostTitleListAsync.naver 가 '일시적으로 목록보기 기능에
    장애가 발생하였습니다' 오류를 내려 준다. 실제 일시 장애와 구분하려고 블로그 글
    목록 페이지(PostList.naver)를 한 번 더 읽어 '아직 작성된 글이 없습니다.' 문구가
    있을 때만 빈 블로그로 본다. 페이지 확인이 실패하면 빈 블로그로 보지 않는다(원래
    오류 유지).
    """
    if data.get("resultCode") != "E":
        return False
    if LIST_TEMP_ERROR_TEXT not in str(data.get("resultMessage") or ""):
        return False
    url = (
        "https://blog.naver.com/PostList.naver"
        f"?blogId={urllib.parse.quote(blog_id)}&widgetTypeCall=true"
    )
    try:
        html = _http_get(url)
    except ScoutError:
        return False
    return EMPTY_BLOG_TEXT in html


def get_posts(blog_id: str, count_per_page: int = 30, page: int = 1) -> dict:
    """최근 글 목록. commentCount, addDate 포함."""
    url = (
        "https://blog.naver.com/PostTitleListAsync.naver"
        f"?blogId={urllib.parse.quote(blog_id)}"
        f"&countPerPage={count_per_page}&currentPage={page}"
        f"&_={int(time.time() * 1000)}"
    )
    text = _http_get(url)
    # 네이버 응답의 pagingHtml 안에 \' (잘못된 이스케이프)가 섞여 와 그대로는 JSON 이 아니다.
    text = text.replace("\\'", "'")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ScoutError(f"글 목록 응답 해석 실패({len(text)}자): {text[:120]!r}") from exc
    if data.get("resultCode") != "S":
        if _is_empty_blog(blog_id, data):
            # 글이 한 번도 없는 공개 블로그: 댓글 0개로 정상 처리한다.
            return {
                "blog_no": (data.get("blog") or {}).get("blogNo", ""),
                "total_count": 0,
                "posts": [],
            }
        raise ScoutError(f"글 목록 응답 이상: {data.get('resultMessage') or data.get('resultCode')}")
    return {
        "blog_no": (data.get("blog") or {}).get("blogNo", ""),
        "total_count": int(data.get("totalCount") or 0),
        "posts": data.get("postList") or [],
    }


def get_all_posts(
    blog_id: str, max_pages: int = 50, per_page: int = 30, workers: int = 4
) -> dict:
    """블로그의 전체 글 목록. 최신 글이 앞에 오고, logNo 중복은 버린다.

    countPerPage 는 네이버가 30까지만 받아 준다. 첫 페이지에서 전체 글 수를 읽어
    나머지 페이지는 병렬로 받는다(max_pages 기본 1,500개 글에서 멈춘다).
    """
    first = get_posts(blog_id, count_per_page=per_page, page=1)
    total_count = first["total_count"]
    posts: list[dict] = []
    seen: set[str] = set()

    def add(batch: list[dict]) -> int:
        added = 0
        for post in batch:
            log_no = str(post.get("logNo") or "")
            if not log_no or log_no in seen:
                continue
            seen.add(log_no)
            posts.append(post)
            added += 1
        return added

    add(first["posts"])
    pages = 1
    if total_count:
        pages = min(max_pages, max(1, (total_count + per_page - 1) // per_page))
    if pages > 1:
        results: dict[int, list[dict]] = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(get_posts, blog_id, per_page, page): page
                for page in range(2, pages + 1)
            }
            for future in as_completed(futures):
                page = futures[future]
                try:
                    results[page] = future.result()["posts"]
                except ScoutError as exc:
                    LOG.warning("%s %d페이지 실패: %s", blog_id, page, exc)
        for page in range(2, pages + 1):
            batch = results.get(page)
            if not batch:
                continue  # 빈 페이지(글이 줄었거나 마지막)는 건너뛴다
            add(batch)

    return {
        "blog_no": first.get("blog_no", ""),
        "total_count": total_count or len(posts),
        "pages": pages,
        "posts": posts,
    }


def _comment_url(blog_no: str, log_no: str, page: int, page_size: int = 50) -> str:
    object_id = f"{blog_no}_201_{log_no}"
    query = urllib.parse.urlencode(
        {
            "ticket": "blog",
            "templateId": "default",
            "pool": "blogid",
            "lang": "ko",
            "country": "KR",
            "objectId": object_id,
            "pageSize": page_size,
            "indexSize": 10,
            "page": page,
            "sort": "NEW",
            "_callback": "cb",
            "_": int(time.time() * 1000),
        }
    )
    return f"https://apis.naver.com/commentBox/cbox/web_naver_list_jsonp.json?{query}"


def _is_transient_comment_error(message: str) -> bool:
    text = message.lower()
    return any(token in text for token in COMMENT_TEMP_ERROR_TEXTS)


def get_comments_page(blog_id: str, blog_no: str, log_no: str, page: int = 1) -> dict:
    """댓글 한 페이지. 최신 댓글이 앞에 온다.

    네이버 댓글 API가 일시적 서버 오류(VertxException, Back-end server error 등)를
    success:false 로 돌려주면 1초, 2초 기다렸다가 최대 2회 다시 요청한다.
    """
    referer = f"https://blog.naver.com/{blog_id}/{log_no}"
    attempts = len(COMMENT_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        url = _comment_url(blog_no, log_no, page)
        text = _http_get(url, referer=referer)
        try:
            data = json.loads(_strip_jsonp(text))
        except json.JSONDecodeError as exc:
            raise ScoutError("댓글 응답 해석 실패") from exc
        if data.get("success"):
            break
        message = str(data.get("message") or "")
        if "게시중단" in message or "삭제" in message:
            # 게시중단/삭제된 글은 댓글을 볼 수 없다. 확인 실패가 아니라 '볼 댓글 없음'으로 본다.
            return {"comments": [], "total_pages": 1, "closed": True}
        if _is_transient_comment_error(message) and attempt < attempts - 1:
            wait = COMMENT_RETRY_DELAYS[attempt]
            LOG.warning(
                "댓글 API 일시 오류 %s/%s (시도 %d/%d): %s -> %d초 뒤 재시도",
                blog_no, log_no, attempt + 1, attempts, message, wait,
            )
            _sleep(wait)
            continue
        raise ScoutError(f"댓글 응답 오류: {message or data.get('code')}")
    result = data.get("result") or {}
    model = result.get("pageModel") or {}
    return {
        "comments": result.get("commentList") or [],
        "total_pages": int(model.get("totalPages") or 1),
    }


def get_new_comments(
    blog_id: str,
    blog_no: str,
    log_no: str,
    last_comment_no: int | None,
    max_pages: int = 6,
) -> list[dict]:
    """기준 댓글 번호 이후에 달린 댓글을 최신순으로 모은다.

    last_comment_no 가 None 이면 (처음 보는 글) 최신 댓글 한 개만 확인한다.
    """
    collected: list[dict] = []
    for page in range(1, max_pages + 1):
        page_data = get_comments_page(blog_id, blog_no, log_no, page)
        comments = page_data["comments"]
        if not comments:
            break

        reached_old = False
        for c in comments:
            try:
                no = int(c.get("commentNo") or 0)
            except (TypeError, ValueError):
                continue
            if last_comment_no is None:
                reached_old = True  # 처음 보는 글: 번호만 기록하고 보고하지 않는다
                break
            if no <= last_comment_no:
                reached_old = True
                break
            collected.append(
                {
                    "comment_no": no,
                    "secret": bool(c.get("secret")),
                    "contents": c.get("contents") or "",
                    "reply_level": int(c.get("replyLevel") or 1),
                    "reg_time": c.get("regTime") or "",
                    "deleted": bool(c.get("deleted")),
                    "visible": c.get("visible", True),
                }
            )
        if reached_old:
            break
        if page >= page_data["total_pages"]:
            break
    return collected


def ordered_comments(comments: list[dict]) -> list[dict]:
    """오래된 것부터 보이도록 뒤집는다(최신순으로 받았으므로)."""
    return list(reversed(comments))


def top_comment_no(blog_id: str, blog_no: str, log_no: str) -> int | None:
    """글의 가장 최신 댓글 번호(기준 기록용)."""
    page_data = get_comments_page(blog_id, blog_no, log_no, 1)
    best: int | None = None
    for c in page_data["comments"]:
        try:
            no = int(c.get("commentNo") or 0)
        except (TypeError, ValueError):
            continue
        if best is None or no > best:
            best = no
    return best
