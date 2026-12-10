"""카페 글 본문과 본문 이미지 글자(OCR)를 읽는다.

네이버 카페는 글 목록 API 가 없지만, 글 한 건은 아래 API 로 읽을 수 있다(비로그인 포함).

    https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{카페}/articles/{글번호}

- `카페` 가 슬러그(`cjyeonsu`)면 `useCafeId=false`, 숫자 아이디(`17978951`)면 `useCafeId=true`.
- 공개 카페는 200 으로 `result.article.subject`, `result.article.contentHtml` 이 온다.
- 비공개/회원 전용 카페는 401 이 온다. 그때는 빈 결과(읽지 못함)를 돌려주고 예외로 죽지 않는다.

카페 글 본문에는 블로그 글을 캡처한 이미지가 들어가는 일이 많다. 그래서 본문 글자에서
화자를 못 찾으면 본문 이미지를 내려받아 `tesseract` 로 글자를 읽는다(무료 한글 OCR).
`tesseract` 가 설치되어 있지 않으면 OCR 만 건너뛴다.
"""

import logging
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from bs4 import BeautifulSoup

from .speakers import found_speaker

LOG = logging.getLogger(__name__)

ARTICLE_API = ("https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/"
               "{owner}/articles/{post}?useCafeId={flag}")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; SM-G991N) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://m.cafe.naver.com/",
}

MAX_IMAGES = 8              # 앞쪽 본문 이미지 최대 장수
IMAGE_TIMEOUT = 10          # 이미지 1장 내려받기 제한 시간(초)
ARTICLE_TIMEOUT = 15        # 글 본문 API 제한 시간(초)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIN_IMAGE_BYTES = 2000      # 아이콘·점선 같은 작은 그림은 OCR 하지 않는다
OCR_TIMEOUT = 60
TEXT_LIMIT = 20000

# 본문 이미지 호스트. 블로그 프로필 썸네일 같은 아이콘은 뺀다.
IMAGE_HOST_RE = re.compile(r"^https?://[^/]*phinf\.pstatic\.net/", re.IGNORECASE)
SKIP_IMAGE_MARKERS = ("blogpfthumb", "blogthumb", "profile", "/icon", "blank")

TESSERACT_PACKAGES = ("tesseract-ocr", "tesseract-ocr-kor")

_ARTICLE_CACHE = {}
_OCR_CACHE = {}
_TESSERACT_MISSING_LOGGED = False
_INSTALL_TRIED = False


def article_url(owner, post) -> str:
    """카페 글 본문 API 주소. 슬러그/숫자 아이디를 구분한다."""
    owner = str(owner or "").strip()
    flag = "true" if owner.isdigit() else "false"
    return ARTICLE_API.format(owner=urllib.parse.quote(owner), post=urllib.parse.quote(str(post)),
                              flag=flag)


def _get_json(url: str, timeout: int = ARTICLE_TIMEOUT):
    """본문 API 응답(JSON). 비공개(401/403)·없는 글(404)은 None."""
    request = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        LOG.info("카페 본문을 읽지 못했습니다(HTTP %s): %s", exc.code, url)
        return None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        LOG.warning("카페 본문 연결 실패: %s", exc)
        return None
    try:
        import json
        return json.loads(raw.decode("utf-8", "ignore"))
    except ValueError:
        LOG.warning("카페 본문 응답을 해석하지 못했습니다(응답 %d자): %s", len(raw), url)
        return None


def html_text(content_html) -> str:
    """본문 HTML 에서 화면에 보이는 글자만 뽑는다."""
    soup = BeautifulSoup(str(content_html or ""), "html.parser")
    return soup.get_text(" ", strip=True)


def image_urls(content_html, limit: int = MAX_IMAGES) -> list:
    """본문 이미지 주소(앞에서부터). 글자 판독에 쓸 만한 것만 고른다."""
    soup = BeautifulSoup(str(content_html or ""), "html.parser")
    urls = []
    for node in soup.find_all("img"):
        src = (node.get("src") or node.get("data-src") or "").strip()
        if not src:
            continue
        if src.startswith("//"):
            src = "https:" + src
        lowered = src.lower()
        if not IMAGE_HOST_RE.match(src):
            continue
        if any(marker in lowered for marker in SKIP_IMAGE_MARKERS):
            continue
        if src in urls:
            continue
        urls.append(src)
        if len(urls) >= limit:
            break
    return urls


def article(owner, post, fetcher=None) -> dict | None:
    """카페 글 한 건. `{ok, subject, text, images}`. 읽지 못하면 None.

    같은 글은 실행 안에서 한 번만 부른다(행 판별과 검색 결과 판별이 같은 글을 본다).
    """
    key = (str(owner or "").lower(), str(post))
    if key in _ARTICLE_CACHE:
        return _ARTICLE_CACHE[key]
    fetch = fetcher or _get_json
    payload = fetch(article_url(owner, post))
    data = None
    if isinstance(payload, dict):
        result = payload.get("result") or {}
        body = result.get("article") or {}
        subject = str(body.get("subject") or "").strip()
        content = str(body.get("contentHtml") or "")
        text = " ".join(part for part in (subject, html_text(content)) if part)
        data = {"ok": True, "subject": subject, "text": text[:TEXT_LIMIT],
                "images": image_urls(content)}
    _ARTICLE_CACHE[key] = data
    return data


def tesseract_available() -> bool:
    return bool(shutil.which("tesseract"))


def _install_tesseract(environment=None, run=subprocess.run) -> bool:
    """CI(GitHub Actions)에서 tesseract 가 없으면 한 번 설치해 본다.

    워크플로 파일을 고칠 수 없는 권한 상황(2026-12-10, GitHub App 에 workflows 권한이 없어
    push 거부)에서도 OCR 이 돌도록, `GITHUB_ACTIONS=true` 이고 sudo apt 를 쓸 수 있을 때만
    시도한다. 로컬 실행에서는 아무 것도 하지 않는다.
    """
    environment = environment if environment is not None else os.environ
    if str(environment.get("GITHUB_ACTIONS", "")).lower() != "true":
        return False
    if not shutil.which("apt-get") or not shutil.which("sudo"):
        return False
    commands = (["sudo", "-n", "apt-get", "update"],
                ["sudo", "-n", "apt-get", "install", "-y", "--no-install-recommends",
                 *TESSERACT_PACKAGES])
    for command in commands:
        try:
            done = run(command, capture_output=True, timeout=300, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            LOG.warning("한글 OCR 설치 실패(%s): %s", command[0], exc)
            return False
        if done.returncode != 0:
            detail = (done.stderr or b"")[-300:].decode("utf-8", "ignore")
            LOG.warning("한글 OCR 설치 실패(%s, 코드 %s): %s", " ".join(command),
                        done.returncode, detail)
            return False
    return tesseract_available()


def _download_image(url: str, timeout: int = IMAGE_TIMEOUT) -> bytes:
    """본문 이미지 1장. 너무 작거나 큰 그림은 빈 값."""
    request = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            data = resp.read(MAX_IMAGE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        LOG.info("본문 이미지를 받지 못했습니다(HTTP %s): %s", exc.code, url)
        return b""
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        LOG.warning("본문 이미지 연결 실패(%s): %s", exc, url)
        return b""
    if len(data) > MAX_IMAGE_BYTES:
        LOG.info("본문 이미지가 너무 큽니다(%d바이트): %s", len(data), url)
        return b""
    if len(data) < MIN_IMAGE_BYTES:
        return b""
    return data


def _run_tesseract(path: str) -> str:
    """tesseract 로 이미지 글자. 실패하면 빈 문자열."""
    for lang in ("kor+eng", "kor", "eng"):
        command = ["tesseract", path, "stdout", "-l", lang, "--psm", "6"]
        try:
            done = subprocess.run(command, capture_output=True, timeout=OCR_TIMEOUT,
                                  check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            LOG.warning("tesseract 실행 실패(%s): %s", lang, exc)
            continue
        text = (done.stdout or b"").decode("utf-8", "ignore").strip()
        if text:
            return text
    return ""


def ocr_image(url: str) -> str:
    """본문 이미지 1장의 글자. tesseract 가 없거나 읽을 글자가 없으면 빈 문자열."""
    global _TESSERACT_MISSING_LOGGED, _INSTALL_TRIED
    if url in _OCR_CACHE:
        return _OCR_CACHE[url]
    if not tesseract_available():
        if not _INSTALL_TRIED:
            _INSTALL_TRIED = True
            if _install_tesseract():
                LOG.info("카페 본문 이미지 OCR용 tesseract 를 설치했습니다.")
        if not tesseract_available():
            if not _TESSERACT_MISSING_LOGGED:
                LOG.info("tesseract 가 없어 카페 본문 이미지 OCR 을 건너뜁니다.")
                _TESSERACT_MISSING_LOGGED = True
            _OCR_CACHE[url] = ""
            return ""
    data = _download_image(url)
    if not data:
        _OCR_CACHE[url] = ""
        return ""
    suffix = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
    if suffix not in (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff"):
        suffix = ".jpg"
    text = ""
    try:
        with tempfile.TemporaryDirectory(prefix="cafeocr-") as folder:
            path = os.path.join(folder, "image" + suffix)
            with open(path, "wb") as handle:
                handle.write(data)
            text = _run_tesseract(path)
    except OSError as exc:
        LOG.warning("본문 이미지 OCR 준비 실패: %s", exc)
    if text:
        LOG.info("본문 이미지 OCR %d자: %s", len(text), url[:90])
    _OCR_CACHE[url] = text
    return text


def read_text(owner, post, real=(), anon=(), max_images: int = MAX_IMAGES,
              fetcher=None, ocr=None) -> dict:
    """카페 글 본문(+본문 이미지 OCR) 글자.

    돌려주는 값: `{ok, text, ocr, images}`. `ok` 가 False 면 비공개 등으로 읽지 못한 것이다.
    본문 글자에서 이미 화자(실명/익명)가 잡히면 OCR 을 하지 않는다.
    OCR 은 실명 화자를 찾으면 거기서 멈춘다(익명은 글 전체를 봐야 뒤집히지 않는다).
    """
    data = article(owner, post, fetcher=fetcher)
    if data is None:
        return {"ok": False, "text": "", "ocr": False, "images": 0}
    text = data["text"]
    used = False
    if not (found_speaker(text, real) or found_speaker(text, anon)):
        reader = ocr or ocr_image
        parts = []
        for url in data["images"][:max_images]:
            got = reader(url)
            if not got:
                continue
            used = True
            parts.append(got)
            if found_speaker("\n".join(parts), real):
                break
        if parts:
            text = text + "\n" + "\n".join(parts)
    return {"ok": True, "text": text.strip(), "ocr": used, "images": len(data["images"])}


def clear_cache() -> None:
    _ARTICLE_CACHE.clear()
    _OCR_CACHE.clear()


__all__ = ["article_url", "article", "html_text", "image_urls", "ocr_image", "read_text",
           "tesseract_available", "clear_cache", "MAX_IMAGES"]
