#!/usr/bin/env python3
"""유튜브 학습 자료 추출기.

영상 하나에서 아래를 뽑아 out/ 아래에 정리한다.
  out/metadata.json      영상 제목, 채널, 길이, 설명, 챕터 등
  out/subtitles/         기존 자막(수동 우선, 없으면 자동 생성) srt/vtt
  out/audio/             Whisper 용 64kbps mono mp3 (길면 20분 단위 분할)
  out/frames/            장면 전환 기준 jpg 프레임 (자막/도표/PPT 캡처용)
  out/frames_manifest.json  프레임별 타임스탬프

사용:
  python3 scripts/youtube_extract.py --url "https://youtu.be/xxxx" \
      --max-frames 35 --scene-threshold 0.28 --out out
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import lzma
import tarfile
import io

# 유튜브가 데이터센터 IP를 막을 때 순서대로 재시도할 player_client 조합
# web/mweb 은 PO Token 공급자가 있으면 봇 검사를 통과할 확률이 높아 먼저 시도한다.
PLAYER_CLIENTS = [
    "web,mweb",
    None,  # yt-dlp 기본값
    "tv,web_safari",
    "android_vr",
    "ios",
]

MIN_FRAMES = 5
MIN_GAP_SECONDS = 3.0
GAP_EPS = 1e-6
MAX_AUDIO_MB = 24.0  # Whisper 25MB 제한 대비 여유
COOKIES_FILE = None
PROXY = None
JS_RUNTIME_PATH = None
NODE_DIST = "https://nodejs.org/dist/v22.23.5/node-v22.23.5-linux-x64.tar.xz"


def log(msg):
    print(f"[youtube_extract] {msg}", flush=True)


# 윈도우 콘솔(cp1252)에서 한글 로그가 죽지 않도록
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def run(cmd, check=True):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"명령 실패 ({' '.join(cmd)}): {(proc.stderr or proc.stdout)[-2000:]}"
        )
    return proc


def base_opts(player_client):
    opts = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "ignoreerrors": False,
    }
    if player_client:
        opts["extractor_args"] = {"youtube": {"player_client": player_client.split(",")}}
    if COOKIES_FILE and os.path.exists(COOKIES_FILE):
        opts["cookiefile"] = COOKIES_FILE
    if PROXY:
        opts["proxy"] = PROXY
    if os.environ.get("YTDLP_VERBOSE"):
        opts["verbose"] = True
    runtime = os.environ.get("YTDLP_JS_RUNTIME")
    if runtime:
        name, _, path = runtime.partition(":")
        opts["js_runtimes"] = {name: ({"path": path} if path else {})}
    elif JS_RUNTIME_PATH:
        opts["js_runtimes"] = {"node": {"path": JS_RUNTIME_PATH}}
    return opts


def import_ytdlp():
    try:
        import yt_dlp  # noqa: F401

        return yt_dlp
    except ImportError:
        log("yt-dlp 가 없어 설치합니다")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "yt-dlp"],
            check=True,
        )
        import yt_dlp

        return yt_dlp


def http_ok(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def ensure_py_plugins():
    """yt-dlp 를 import 하기 전에 PO Token 플러그어와 ejs 를 준비한다."""
    import importlib.util

    needed = []
    if importlib.util.find_spec("yt_dlp_plugins") is None:
        needed.append("bgutil-ytdlp-pot-provider")
    if importlib.util.find_spec("yt_dlp_ejs") is None:
        needed.append("yt-dlp-ejs")
    for pkg in needed:
        log(f"패키지 설치: {pkg}")
        run([sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", pkg], check=False)


def ensure_pot_server():
    """유튜브 봇 검사 우회용 PO Token 서버를 docker 로 띄운다."""
    if http_ok("http://127.0.0.1:4416/ping"):
        log("PO Token 서버가 이미 있어 그대로 사용")
        return None
    if not shutil.which("docker"):
        log("PO Token 서버 생략 (docker 없음)")
        return None
    log("PO Token 서버 실행 (docker)")
    proc = run(
        [
            "docker", "run", "-d", "--name", "pickle-bgutil", "--init",
            "-p", "127.0.0.1:4416:4416",
            "brainicism/bgutil-ytdlp-pot-provider:2.0.2",
        ],
        check=False,
    )
    if proc.returncode != 0:
        log(f"PO Token 서버를 띄우지 못했습니다: {str(proc.stderr or proc.stdout)[:200]}")
        return None
    for _ in range(20):
        if http_ok("http://127.0.0.1:4416/ping"):
            log("PO Token 서버 준비 완료")
            return "pickle-bgutil"
        time.sleep(2)
    log("PO Token 서버 응답 없음, 그대로 진행")
    return None


def ensure_node(work_dir):
    """유튜브 플레이어 JS 계산에 쓸 node 바이너리를 찾거나 받는다."""
    cands = [shutil.which("node")]
    cands += sorted(glob.glob("/opt/hostedtoolcache/node/*/x64/bin/node"), reverse=True)
    cands += [
        os.path.expanduser("~/.local/bin/node"),
        "/usr/local/bin/node",
        "/usr/bin/node",
    ]
    for cand in cands:
        if cand and os.path.exists(cand):
            proc = run([cand, "--version"], check=False)
            if proc.returncode == 0:
                log(f"node 확인: {cand} ({proc.stdout.strip()})")
                return cand

    target = os.path.join(work_dir, "node")
    if os.path.exists(os.path.join(target, "bin", "node")):
        return os.path.join(target, "bin", "node")
    log("node 가 없어 공식 바이너리를 내려받습니다 (약 30MB)")
    try:
        with urllib.request.urlopen(NODE_DIST, timeout=180) as resp:
            blob = resp.read()
        tf = tarfile.open(fileobj=io.BytesIO(lzma.decompress(blob)))
        os.makedirs(target, exist_ok=True)
        for member in tf.getmembers():
            parts = member.name.split("/", 1)
            if len(parts) < 2 or not parts[1]:
                continue
            member.name = parts[1]
            tf.extract(member, target, set_attrs=False)
        node_path = os.path.join(target, "bin", "node")
        if os.path.exists(node_path):
            os.chmod(node_path, 0o755)
            proc = run([node_path, "--version"], check=False)
            log(f"node 내려받기 완료: {proc.stdout.strip()}")
            return node_path
    except Exception as exc:  # noqa: BLE001
        log(f"node 준비 실패: {str(exc)[:300]}")
    return None


def bootstrap(work_dir):
    """실행 환경을 스스로 갖춘다. 실패한 항목은 로그만 남기고 계속 간다."""
    global JS_RUNTIME_PATH
    if os.environ.get("YTDLP_AUTO_SETUP") == "0":
        return None
    container = ensure_pot_server()
    ensure_py_plugins()
    if not os.environ.get("YTDLP_JS_RUNTIME"):
        JS_RUNTIME_PATH = ensure_node(work_dir)
    return container


def with_fallback(step_name, worker):
    """player_client 조합을 바꿔 가며 단계를 재시도한다."""
    last = None
    for idx, client in enumerate(PLAYER_CLIENTS):
        label = client or "default"
        try:
            log(f"{step_name} 시도 (player_client={label})")
            return worker(client)
        except Exception as exc:  # noqa: BLE001
            last = exc
            log(f"{step_name} 실패 (player_client={label}): {str(exc)[:400]}")
            if idx + 1 < len(PLAYER_CLIENTS):
                time.sleep(3)
    raise RuntimeError(f"{step_name} 모든 시도 실패: {last}")


def fetch_metadata(ydl_mod, url, out_dir):
    def worker(client):
        opts = base_opts(client)
        opts.update({"skip_download": True})
        with ydl_mod.YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False)

    info = with_fallback("메타데이터", worker)
    subs = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}

    meta = {
        "id": info.get("id"),
        "title": info.get("title"),
        "webpage_url": info.get("webpage_url") or url,
        "channel": info.get("channel"),
        "channel_url": info.get("channel_url"),
        "uploader": info.get("uploader"),
        "duration": info.get("duration"),
        "duration_string": info.get("duration_string"),
        "upload_date": info.get("upload_date"),
        "view_count": info.get("view_count"),
        "like_count": info.get("like_count"),
        "comment_count": info.get("comment_count"),
        "categories": info.get("categories"),
        "tags": info.get("tags"),
        "thumbnail": info.get("thumbnail"),
        "chapters": [
            {"start_time": c.get("start_time"), "title": c.get("title")}
            for c in (info.get("chapters") or [])
        ],
        "manual_subtitle_langs": sorted(subs.keys()),
        "auto_subtitle_langs": sorted(auto.keys()),
        "description": info.get("description"),
    }
    path = os.path.join(out_dir, "metadata.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    log(f"metadata.json 저장: {meta.get('title')} / {meta.get('duration_string')}")
    return meta


def download_subtitles(ydl_mod, url, out_dir, meta):
    sub_dir = os.path.join(out_dir, "subtitles")
    os.makedirs(sub_dir, exist_ok=True)

    manual = meta.get("manual_subtitle_langs") or []
    auto = meta.get("auto_subtitle_langs") or []
    wanted = ("ko", "ko-orig", "en", "en-orig")
    # 수동 자막이 있으면 그것만 쓴다. 자동 자막은 용량이 커서 429를 만들기 쉽다.
    langs = [lang for lang in wanted if lang in manual] or [
        lang for lang in ("ko", "en") if lang in auto
    ]
    if not langs:
        log("자막 없음 (수동/자동 모두)")
        return []

    def worker(client):
        # 언어를 하나씩 받아 하나가 실패해도 나머지를 건진다
        for lang in langs:
            opts = base_opts(client)
            opts.update(
                {
                    "skip_download": True,
                    "writesubtitles": True,
                    "writeautomaticsub": True,
                    "subtitleslangs": [lang],
                    "subtitlesformat": "srt/vtt/best",
                    "ignoreerrors": True,
                    "outtmpl": os.path.join(sub_dir, "%(id)s.%(ext)s"),
                }
            )
            with ydl_mod.YoutubeDL(opts) as ydl:
                ydl.download([url])
            if os.listdir(sub_dir):
                break

    try:
        with_fallback("자막", worker)
    except Exception as exc:  # noqa: BLE001
        log(f"자막 다운로드 생략: {str(exc)[:300]}")
        return []

    files = sorted(os.listdir(sub_dir))
    log(f"자막 파일 {len(files)}개: {', '.join(files) or '없음'}")
    return files


def download_video(ydl_mod, url, work_dir):
    """프레임 추출용 720p 이하 mp4. 아티팩트에는 넣지 않고 임시로만 쓴다."""
    target = os.path.join(work_dir, "source_video.%(ext)s")
    fmt = (
        "bv*[height<=720][vcodec^=avc1]+ba[ext=m4a]/"
        "b[height<=720][ext=mp4]/bv*[height<=720]+ba/b[height<=720]/b"
    )

    def worker(client):
        opts = base_opts(client)
        opts.update(
            {
                "format": fmt,
                "merge_output_format": "mp4",
                "outtmpl": target,
            }
        )
        with ydl_mod.YoutubeDL(opts) as ydl:
            ydl.download([url])

    with_fallback("영상", worker)
    for name in os.listdir(work_dir):
        if name.startswith("source_video."):
            path = os.path.join(work_dir, name)
            log(f"영상 다운로드 완료: {name} ({os.path.getsize(path)/1e6:.1f}MB)")
            return path
    raise RuntimeError("영상 파일을 찾지 못했습니다")


def download_audio(ydl_mod, url, work_dir):
    raw_tmpl = os.path.join(work_dir, "source_audio.%(ext)s")

    def worker(client):
        opts = base_opts(client)
        opts.update({"format": "bestaudio/best", "outtmpl": raw_tmpl})
        with ydl_mod.YoutubeDL(opts) as ydl:
            ydl.download([url])

    with_fallback("오디오", worker)
    raw = None
    for name in os.listdir(work_dir):
        if name.startswith("source_audio."):
            raw = os.path.join(work_dir, name)
            break
    if not raw:
        raise RuntimeError("오디오 파일을 찾지 못했습니다")
    log(f"원본 오디오: {os.path.basename(raw)} ({os.path.getsize(raw)/1e6:.1f}MB)")
    return raw


def prepare_audio(raw, out_dir, work_dir, meta, chunk_seconds):
    """Whisper 25MB 제한에 맞춰 64kbps mono mp3 로 바꾸고 길면 나눈다."""
    audio_dir = os.path.join(out_dir, "audio")
    os.makedirs(audio_dir, exist_ok=True)
    mp3 = os.path.join(work_dir, "source_audio_norm.mp3")
    before = os.path.getsize(raw) / 1e6
    run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", raw,
            "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k",
            mp3,
        ]
    )
    after = os.path.getsize(mp3) / 1e6
    log(f"mp3 변환: {before:.1f}MB -> {after:.1f}MB (64kbps mono)")

    duration = meta.get("duration") or 0
    chunks = []
    if duration and duration > chunk_seconds:
        pattern = os.path.join(audio_dir, "audio_part%03d.mp3")
        run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", mp3,
                "-f", "segment", "-segment_time", str(chunk_seconds),
                "-c", "copy", pattern,
            ]
        )
        chunks = sorted(
            os.path.join(audio_dir, n)
            for n in os.listdir(audio_dir)
            if n.startswith("audio_part") and n.endswith(".mp3")
        )
        # 분할 경계에서 생기는 몇 초짜리 빈 조각은 Whisper 호출 낭비라 버린다
        kept = []
        for path in chunks:
            if os.path.getsize(path) < 20000:
                log(f"빈 조각 제거: {os.path.basename(path)}")
                os.remove(path)
            else:
                kept.append(path)
        chunks = kept
    else:
        single = os.path.join(audio_dir, "audio.mp3")
        shutil.copyfile(mp3, single)
        chunks = [single]

    for path in chunks:
        size = os.path.getsize(path) / 1e6
        log(f"오디오 조각: {os.path.basename(path)} ({size:.1f}MB)")
        if size > MAX_AUDIO_MB:
            log(f"경고: {os.path.basename(path)} 가 Whisper 25MB 제한에 가깝습니다")
    return [os.path.basename(p) for p in chunks]


def scene_timestamps(video_path, threshold):
    """장면 전환 시각만 뽑는다(인코딩 없이 프레임만 훑는다)."""
    cmd = [
        "ffmpeg", "-hide_banner", "-nostats", "-i", video_path,
        "-filter:v", f"select='gt(scene,{threshold})',showinfo",
        "-an", "-f", "null", "-",
    ]
    proc = run(cmd, check=False)
    log_text = proc.stderr or ""
    times = []
    for match in re.finditer(r"pts_time:([0-9]+(?:\.[0-9]+)?)", log_text):
        times.append(float(match.group(1)))
    return sorted(set(times))


def spread(items, limit):
    if not limit or limit <= 0 or len(items) <= limit:
        return items
    if limit == 1:
        return [items[len(items) // 2]]
    step = (len(items) - 1) / (limit - 1)
    picked = []
    for i in range(limit):
        idx = round(i * step)
        if not picked or items[idx] != picked[-1]:
            picked.append(items[idx])
    return picked


def choose_frame_times(video_path, duration, max_frames, threshold):
    try:
        candidates = scene_timestamps(video_path, threshold)
        log(f"장면 전환 후보 {len(candidates)}개 (threshold={threshold})")
    except Exception as exc:  # noqa: BLE001
        log(f"장면 전환 감지 실패, 균등 간격으로 대체: {str(exc)[:300]}")
        candidates = []

    # 최소 간격으로 중복 컷 제거
    deduped = []
    for t in candidates:
        if not deduped or t - deduped[-1] >= MIN_GAP_SECONDS - GAP_EPS:
            deduped.append(t)
    log(f"최소 간격 {MIN_GAP_SECONDS}초 적용 후 {len(deduped)}개")

    times = spread(deduped, max_frames)

    # 첫 장면이 늦게 잡히면 오프닝/제목 화면이 빠지므로 한 장 보탠다
    if times and times[0] > 5:
        times = [0.5] + times
        if max_frames > 0 and len(times) > max_frames:
            times = times[:max_frames]

    if len(times) < MIN_FRAMES:
        total = duration or (deduped[-1] if deduped else 60)
        cap = max_frames if max_frames > 0 else 999999
        count = max(MIN_FRAMES, min(cap, int(total // 30) or MIN_FRAMES))
        # 영상이 짧으면 최소 간격을 지키는 선에서 장수를 줄인다
        room = max(MIN_FRAMES, int(total // MIN_GAP_SECONDS) + 1)
        count = max(MIN_FRAMES, min(count, room))
        start, end = total * 0.02, total * 0.98
        step = max(MIN_GAP_SECONDS, (end - start) / max(count - 1, 1))
        uniform = [round(start + step * i, 2) for i in range(count)]
        uniform = [t for t in uniform if t <= end]
        log(f"장면 프레임이 {len(times)}개로 적어 균등 간격 {len(uniform)}개로 보완")
        merged = sorted(set(times))
        for t in uniform:
            if all(abs(t - m) >= MIN_GAP_SECONDS - GAP_EPS for m in merged):
                merged.append(t)
        merged.sort()
        times = spread(merged, max_frames)

    return times


def extract_frames(video_path, out_dir, duration, max_frames, threshold):
    frames_dir = os.path.join(out_dir, "frames")
    os.makedirs(frames_dir, exist_ok=True)
    times = choose_frame_times(video_path, duration, max_frames, threshold)

    manifest = []
    for idx, ts in enumerate(times, start=1):
        minute, second = divmod(int(ts), 60)
        hour, minute = divmod(minute, 60)
        name = f"frame_{idx:03d}_{hour:02d}-{minute:02d}-{second:02d}.jpg"
        path = os.path.join(frames_dir, name)
        run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{ts:.2f}", "-i", video_path,
                "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "3",
                path,
            ]
        )
        size = os.path.getsize(path) if os.path.exists(path) else 0
        manifest.append(
            {
                "file": f"frames/{name}",
                "time_seconds": round(ts, 2),
                "time_hhmmss": f"{hour:02d}:{minute:02d}:{second:02d}",
                "size_bytes": size,
            }
        )

    with open(os.path.join(out_dir, "frames_manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"count": len(manifest), "frames": manifest}, f, ensure_ascii=False, indent=2)
    log(f"프레임 {len(manifest)}장 추출 완료")
    return len(manifest)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--max-frames", type=int, default=35)
    parser.add_argument("--scene-threshold", type=float, default=0.28)
    parser.add_argument("--out", default="out")
    parser.add_argument("--chunk-seconds", type=int, default=1200)
    parser.add_argument("--keep-video", action="store_true", help="원본 영상을 out/ 에 남긴다")
    parser.add_argument("--cookies", help="유튜브 봇 차단 우회용 cookies.txt 경로")
    parser.add_argument("--proxy", help="유튜브 봇 차단 우회용 프록시 주소")
    args = parser.parse_args()

    global COOKIES_FILE, PROXY
    COOKIES_FILE = args.cookies or os.environ.get("YOUTUBE_COOKIES_FILE") or None
    PROXY = args.proxy or os.environ.get("YTDLP_PROXY") or None
    if COOKIES_FILE:
        if os.path.exists(COOKIES_FILE):
            raw_ck = open(COOKIES_FILE, "r", encoding="utf-8", errors="ignore").read().strip()
            if raw_ck.startswith("BASE64:"):
                import base64
                decoded = base64.b64decode(raw_ck[7:].strip()).decode("utf-8")
                with open(COOKIES_FILE, "w", encoding="utf-8", newline="\n") as wf:
                    wf.write(decoded)
        log(f"cookies 사용: {COOKIES_FILE}")
    if PROXY:
        log("프록시 사용")

    started = time.time()
    out_dir = args.out
    work_dir = os.path.join(out_dir, "_work")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(work_dir, exist_ok=True)

    container = bootstrap(work_dir)
    ydl_mod = import_ytdlp()
    log(f"yt-dlp {ydl_mod.version.__version__}")

    def hold(name, fn, *a, **kw):
        """한 단계가 실패해도 나머지 산출물은 건지도록 감싼다."""
        try:
            return fn(*a, **kw)
        except Exception as exc:  # noqa: BLE001
            log(f"{name} 단계 실패: {str(exc)[:800]}")
            return None

    meta = hold("메타데이터", fetch_metadata, ydl_mod, args.url, out_dir) or {}
    subs = hold("자막", download_subtitles, ydl_mod, args.url, out_dir, meta) or []
    raw_audio = hold("오디오 다운로드", download_audio, ydl_mod, args.url, work_dir)
    audio_files = []
    if raw_audio:
        audio_files = hold(
            "오디오 변환",
            prepare_audio,
            raw_audio,
            out_dir,
            work_dir,
            meta,
            args.chunk_seconds,
        ) or []

    video_path = hold("영상", download_video, ydl_mod, args.url, work_dir)
    frame_count = 0
    if video_path:
        frame_count = hold(
            "프레임",
            extract_frames,
            video_path,
            out_dir,
            meta.get("duration") or 0,
            args.max_frames,
            args.scene_threshold,
        ) or 0
        manifest_path = os.path.join(out_dir, "frames_manifest.json")
        if os.path.exists(manifest_path) and args.keep_video:
            shutil.move(video_path, os.path.join(out_dir, os.path.basename(video_path)))
        elif os.path.exists(video_path):
            os.remove(video_path)
    else:
        log("영상을 받지 못해 프레임 추출 생략")

    shutil.rmtree(work_dir, ignore_errors=True)
    if container:
        log("PO Token 서버 정리")
        run(["docker", "rm", "-f", container], check=False)

    result = {
        "url": args.url,
        "video_id": meta.get("id"),
        "title": meta.get("title"),
        "duration": meta.get("duration"),
        "audio_files": audio_files,
        "subtitle_files": subs,
        "frame_count": frame_count,
        "elapsed_seconds": round(time.time() - started, 1),
        "ok": bool(meta) and bool(audio_files),
    }
    with open(os.path.join(out_dir, "run_result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    log(f"결과: {json.dumps(result, ensure_ascii=False)}")
    if not result["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
