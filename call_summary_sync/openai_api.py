"""OpenAI 호출: 화자 분리 전사, 요약, 업체 판별."""
import base64
import glob
import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid

from . import config

OWNER_REF_TMP = os.path.join(tempfile.gettempdir(), "owner_voice_ref.mp3")

PROCESS_START = time.time()


class BudgetExceeded(Exception):
    """이번 실행의 시간 예산을 다 썼다. 다음 실행이 이어서 처리한다."""


def budget_left():
    return config.BUDGET_SECONDS - (time.time() - PROCESS_START)


def load_openai_key():
    key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY is missing")
    return key


def owner_voice_ref_path():
    """경욱 님 목소리 기준 파일. 저장소(공개)에 두지 않고 시크릿/환경변수로만 받는다."""
    env_path = (os.environ.get("OWNER_VOICE_REF_PATH") or "").strip()
    if env_path and os.path.exists(env_path):
        return env_path
    raw = (os.environ.get("OWNER_VOICE_REF_B64") or "").strip()
    if not raw:
        return ""
    try:
        with open(OWNER_REF_TMP, "wb") as fh:
            fh.write(base64.b64decode(raw))
        return OWNER_REF_TMP
    except Exception:
        return ""


def urlopen_json(req, timeout, tries=4):
    """일시적 오류(5xx, 429, 타임아웃, 연결 끊김)는 조금 쉬었다 다시 보낸다."""
    last = None
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (408, 409, 429) or 500 <= exc.code < 600:
                time.sleep(10 * (attempt + 1))
                continue
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            raise RuntimeError(f"OpenAI HTTP {exc.code}: {body}") from None
        except (TimeoutError, urllib.error.URLError, ConnectionError) as exc:
            last = exc
            time.sleep(10 * (attempt + 1))
            continue
    raise RuntimeError(f"OpenAI request failed: {type(last).__name__}")


def _transcribe_single(api_key, file_path):
    boundary = f"----CallSync{uuid.uuid4().hex}"
    ext = os.path.splitext(file_path)[1].lower() or ".mp3"
    filename = f"audio{ext}"
    mime = mimetypes.guess_type(filename)[0] or "audio/mpeg"

    with open(file_path, "rb") as fh:
        file_bytes = fh.read()
    if len(file_bytes) > 25 * 1024 * 1024:
        raise RuntimeError(f"chunk too large for transcription API ({len(file_bytes)} bytes)")

    fields = [
        ("model", config.TRANSCRIBE_MODEL),
        ("language", "ko"),
        ("response_format", "diarized_json"),
        ("chunking_strategy", "auto"),
    ]
    ref = owner_voice_ref_path()
    if ref:
        with open(ref, "rb") as rf:
            ref_b64 = base64.b64encode(rf.read()).decode("ascii")
        fields.append(("known_speaker_names[]", config.OWNER_NAME))
        fields.append(("known_speaker_references[]", f"data:audio/mpeg;base64,{ref_b64}"))

    parts = []
    for name, val in fields:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode("utf-8")
        )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
        + file_bytes
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )

    req = urllib.request.Request(
        "https://api.openai.com/v1/audio/transcriptions",
        data=b"".join(parts),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    res = urlopen_json(req, 300)
    segments = res.get("segments")
    if isinstance(segments, list) and segments:
        lines = []
        for seg in segments:
            speaker = seg.get("speaker") or "?"
            text = (seg.get("text") or "").strip()
            if text:
                label = speaker if speaker == config.OWNER_NAME else f"화자 {speaker}"
                lines.append(f"{label}: {text}")
        if lines:
            return "\n".join(lines)
    return (res.get("text") or "").strip()


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found")
    return exe


def split_audio(file_path, work_dir, chunk_seconds=None):
    chunk_seconds = chunk_seconds or config.CHUNK_SECONDS
    pattern = os.path.join(work_dir, "chunk_%03d.mp3")
    subprocess.run(
        [find_ffmpeg(), "-y", "-loglevel", "error", "-i", file_path,
         "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k",
         "-f", "segment", "-segment_time", str(chunk_seconds), pattern],
        check=True,
    )
    chunks = sorted(glob.glob(os.path.join(work_dir, "chunk_*.mp3")))
    if not chunks:
        raise RuntimeError("ffmpeg produced no audio chunks")
    return chunks


def transcribe(api_key, file_path, work_dir):
    """5MB 이하면 한 번에, 넘으면 300초 청크로 나눠 순서대로 전사한다."""
    if os.path.getsize(file_path) <= config.MAX_SINGLE_BYTES:
        try:
            return _transcribe_single(api_key, file_path)
        except RuntimeError as exc:
            text = str(exc)
            # 형식 문제(400)일 때만 쪼개서 다시 시도한다.
            if "HTTP 400" not in text:
                raise

    texts = []
    with tempfile.TemporaryDirectory(dir=work_dir) as chunk_dir:
        chunks = split_audio(file_path, chunk_dir)
        spent = []
        for idx, chunk in enumerate(chunks):
            if texts:
                per_chunk = (sum(spent) / len(spent)) if spent else config.CHUNK_SECONDS * 0.7
                if budget_left() < per_chunk + 60:
                    raise BudgetExceeded(f"budget used, {idx}/{len(chunks)} chunks done")
            started = time.time()
            texts.append(_transcribe_single(api_key, chunk))
            spent.append(time.time() - started)
    return "\n".join(t for t in texts if t).strip()


def summarize(api_key, filename, transcript, kind="call"):
    kind_label = "전화 통화 녹취" if kind == "call" else "음성 녹음(회의 또는 메모) 녹취"
    prompt = (
        f"다음은 {kind_label} 텍스트입니다. 파일명의 상대방 이름과 대화 문맥을 참고해 '노경욱'과 상대방이 누구인지 파악한 뒤, 아래 지침에 따라 노션 페이지 본문에 바로 들어갈 수 있는 마크다운으로 정리해 주세요.\n\n"
        "[정리 지침]\n"
        "1. 핵심 요약 (## 1. 핵심 요약)\n"
        "- 출력물의 맨 윗부분에는 전체 회의 및 통화 내용의 핵심을 요약합니다.\n"
        "- 주요 논의 사항, 결론, 결정 사항을 중심으로 정리합니다.\n"
        "- 핵심 요약만 읽어도 전체적인 내용을 파악할 수 있도록 작성합니다.\n\n"
        "2. 전체 내용 상세 정리 (## 2. 전체 내용 상세 정리)\n"
        "- 핵심 요약 아래에는 회의 및 통화에서 다룬 모든 내용을 빠짐없이 정리합니다.\n"
        "- 이 부분은 요약이 아닌 상세 정리입니다. 임의로 내용을 축약하거나 생략하지 마세요.\n"
        "- 세부 의견, 논의 배경, 구체적인 사례, 수치, 금액, 일정 등도 빠짐없이 포함하세요.\n"
        "- 불필요한 추임새와 의미 없는 반복은 제거하되, 실질적인 내용은 모두 보존하세요.\n"
        "- 음성 인식 과정에서 발생한 오타나 비문은 문맥에 맞게 자연스럽게 교정하세요.\n"
        "- 정확하게 파악하기 어려운 내용은 임의로 추측하지 말고 [확인 필요]라고 표시하세요.\n\n"
        "3. 가독성 및 문서 구조\n"
        "- 주제별로 내용을 분류하고 체계적으로 정리하세요.\n"
        "- 대분류(##), 중분류(###), 넘버링, 포인트, 불릿, 들여쓰기, 굵은 글씨(**)를 적극적으로 활용하세요.\n"
        "- 비교나 정리가 필요한 경우 마크다운 표를 적극 활용하세요.\n"
        "- 가운뎃점(·)은 사용하지 말고 쉼표(,)나 슬래시(/)로 대체하세요.\n\n"
        "4. 출력 형식\n"
        "- 노션에 그대로 렌더링될 수 있는 순수 마크다운 형식으로만 작성하세요. (전체 내용을 ``` 코드블록으로 감싸지 마세요.)\n"
        "- 별도의 행동 스텝, 할 일 목록, 후속 제안 섹션은 마지막에 추가하지 마세요.\n"
        "- 단, 실제 회의/통화에서 논의한 업무나 실행 계획은 상세 정리 본문에 포함하세요.\n"
        "- 문서 외에 불필요한 인사말이나 부연 설명은 출력하지 마세요.\n\n"
        f"파일명: {filename}\n\n녹취록:\n{transcript}"
    )
    payload = json.dumps({
        "model": config.SUMMARY_MODEL,
        "reasoning_effort": "high",
        "messages": [
            {"role": "system", "content": "당신은 회의와 통화 녹취록을 구조화하여 상세하고 가독성 높게 정리하는 전문 비서입니다."},
            {"role": "user", "content": prompt},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    res = urlopen_json(req, 900)
    return res["choices"][0]["message"]["content"].strip()


def detect_client(api_key, filename, summary, clients):
    """진행 중 업체와의 업무 통화인지 판별한다. 아니면 None."""
    if not clients:
        return None
    client_lines = "\n".join(
        f"- id: {c['id']} | 업체명: {c['name']}" + (f" | 관련 키워드: {c['hints']}" if c.get("hints") else "")
        for c in clients
    )
    prompt = (
        "다음 통화 파일명과 요약 내용을 보고, 진행 중인 마케팅 클라이언트(업체)와의 업무 통화인지 판별하세요.\n"
        "규칙:\n"
        "1) 가족, 친구, 개인 용무 등 업체와 무관한 통화면 반드시 client_id를 null로 반환하세요.\n"
        "2) 아래 업체 목록 중 하나와의 업무 통화가 분명할 때만 해당 client_id와 client_name을 반환하고, topic은 10~20자 내외의 핵심 주제 제목(예: 라미네이트 프리미엄급 도입)으로 작성하세요.\n"
        "3) 반드시 JSON 객체만 출력하세요: {\"client_id\": \"...\" 또는 null, \"client_name\": \"...\" 또는 null, \"topic\": \"...\" 또는 null}\n\n"
        f"[진행 중 업체 목록]\n{client_lines}\n\n"
        f"[파일명] {filename}\n\n[요약]\n{summary[:2500]}"
    )
    payload = json.dumps({
        "model": config.SUMMARY_MODEL,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "JSON 객체만 정확히 반환하세요."},
            {"role": "user", "content": prompt},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    res = urlopen_json(req, 180)
    info = json.loads(res["choices"][0]["message"]["content"])
    cid = info.get("client_id")
    valid = {c["id"]: c["name"] for c in clients}
    if not cid or cid not in valid:
        return None
    topic = (info.get("topic") or "통화 정리").strip()
    return {"client_id": cid, "client_name": valid[cid], "topic": topic}
