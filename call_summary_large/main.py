#!/usr/bin/env python3
"""대용량(64MB 초과) 녹음 파일을 GitHub Actions에서 64MB 이하 mp3로 압축한다.

로컬 자동 요약 파이프라인(tools/call_summary_sync.py)은 실행 환경 제약으로
64MiB를 넘는 파일을 내려받지 못한다. 이 워크플로가 원본을 대신 내려받아
16kHz 모노 mp3(50MiB 이하)로 압축해 같은 드라이브 폴더에 올리면,
로컬 5분 주기 감시가 압축본을 일반 녹음처럼 받아 전사/요약/노션 등록을 끝낸다.

이름 규칙: `{원본 이름(확장자 제외)}__compact.mp3`
- 원본(.m4a)은 그대로 두고 압축본만 추가한다. 로컬 쪽에서 원본은 처리 대기에서
  빠지고(delegated) 압축본이 처리되면 원본까지 처리 완료로 기록된다.

모드(MODE 환경변수):
- scan(기본): 두 폴더에서 기준 시각 이후 55MB 초과 파일을 찾아 압축한다.
- file: TARGET_ID 파일 하나만 압축한다.
- probe: 서비스 계정의 목록/업로드/삭제 권한만 점검한다(작은 파일 생성 후 즉시 삭제).

로그에는 파일 이름을 남기지 않는다(공개 저장소).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive"]
OWNER_EMAIL = "kippsr3@gmail.com"
COMPACT_SUFFIX = "__compact"

# 로컬 파이프라인과 같은 기준 시각(UTC). 이보다 오래된 파일은 건드리지 않는다.
FOLDERS = [
    {"id": "1nxmb7nSrU3bk7ARxCMh-Ixu3hrIuoTBc", "label": "call", "min_modified": "2026-11-30T15:00:00Z"},
    {"id": "1cTiQ-mPK4iBkyNY4-Uto4QAeB4aoqS9M", "label": "voice", "min_modified": "2026-12-04T15:10:00Z"},
]
AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".amr", ".3gp", ".ogg", ".flac", ".aac", ".webm"}
RUNTIME_LIMIT = 64 * 1024 * 1024      # 로컬 런타임이 받을 수 있는 최대치
THRESHOLD_BYTES = 55 * 1024 * 1024    # 이보다 크면 압축 대상
TARGET_BYTES = 50 * 1024 * 1024       # 압축 결과 상한
MIN_KBPS, MAX_KBPS = 12, 64
MIN_FILLED_BYTES = 1024 * 1024  # 압축본이 이보다 크면 내용이 채워진 것으로 본다


def log(msg):
    print(msg, flush=True)


def service():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise SystemExit("GOOGLE_SERVICE_ACCOUNT_JSON secret is missing")
    creds = Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def list_files(drive, folder_id, min_modified):
    files, token = [], None
    while True:
        resp = drive.files().list(
            q=f"'{folder_id}' in parents and trashed = false and modifiedTime > '{min_modified}'",
            fields="nextPageToken, files(id,name,mimeType,size,modifiedTime,parents)",
            pageSize=200,
            pageToken=token,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()
        files.extend(resp.get("files", []))
        token = resp.get("nextPageToken")
        if not token:
            return files


def is_audio(f):
    name = f.get("name", "")
    ext = os.path.splitext(name)[1].lower()
    return ext in AUDIO_EXTS or (f.get("mimeType", "") or "").startswith("audio/")


def download(drive, file_id, path):
    req = drive.files().get_media(fileId=file_id, supportsAllDrives=True)
    with open(path, "wb") as fh:
        dl = MediaIoBaseDownload(fh, req, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _, done = dl.next_chunk()


def ensure_ffmpeg():
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    subprocess.run(["sudo", "apt-get", "update", "-qq"], check=False)
    subprocess.run(["sudo", "apt-get", "install", "-y", "-qq", "ffmpeg"], check=False)
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise SystemExit("ffmpeg is not available")


def duration_seconds(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True, check=False,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def compact_audio(src, dst):
    """16kHz 모노 mp3로 압축한다. 50MiB를 넘으면 비트레이트를 낮춰 다시 시도한다."""
    duration = duration_seconds(src)
    if duration <= 0:
        kbps = 48
    else:
        kbps = int(TARGET_BYTES * 8 / duration / 1000)
    kbps = max(MIN_KBPS, min(MAX_KBPS, kbps))
    for attempt in range(4):
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", src,
             "-vn", "-ac", "1", "-ar", "16000", "-b:a", f"{kbps}k", dst],
            check=True,
        )
        size = os.path.getsize(dst)
        if size <= RUNTIME_LIMIT * 95 // 100 or kbps <= MIN_KBPS:
            return kbps, size
        kbps = max(MIN_KBPS, int(kbps * 0.7))
    return kbps, os.path.getsize(dst)


def fill_slot(drive, f, slot_id, workdir):
    """원본을 내려받아 압축한 뒤, 미리 만들어 둔 빈 파일의 내용을 교체한다.

    서비스 계정은 저장공간이 없어 새 파일을 만들 수 없다(403 storageQuota).
    빈 파일은 로컬 파이프라인이 만들어 두고, 여기서 내용만 채우면 용량은 파일 주인
    계정에 잡히므로 새 파일 생성 없이 오디오를 전달할 수 있다.
    """
    src = os.path.join(workdir, "src_audio")
    dst = os.path.join(workdir, "out.mp3")
    download(drive, f["id"], src)
    size_in = os.path.getsize(src)
    kbps, size_out = compact_audio(src, dst)
    media = MediaFileUpload(dst, mimetype="audio/mpeg", resumable=True, chunksize=8 * 1024 * 1024)
    updated = drive.files().update(
        fileId=slot_id, media_body=media, fields="id,name,size", supportsAllDrives=True,
    ).execute()
    for p in (src, dst):
        if os.path.exists(p):
            os.remove(p)
    filled = int(updated.get("size") or size_out)
    log(f"filled: {size_in/1048576:.1f}MB -> {filled/1048576:.1f}MB at {kbps}kbps (file {slot_id})")
    return {"id": slot_id, "source_size": size_in, "size": filled, "kbps": kbps}


def probe(drive):
    results = []
    for folder in FOLDERS:
        listed = list_files(drive, folder["id"], folder["min_modified"])
        name = f"_probe_{int(os.times().elapsed)}_{folder['label']}.txt"
        path = os.path.join(tempfile.mkdtemp(), "probe.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("probe")
        created_id = None
        try:
            up = drive.files().create(
                body={"name": name, "parents": [folder["id"]], "mimeType": "text/plain"},
                media_body=MediaFileUpload(path, mimetype="text/plain"),
                fields="id",
                supportsAllDrives=True,
            ).execute()
            created_id = up["id"]
            drive.files().delete(fileId=created_id, supportsAllDrives=True).execute()
            results.append({"folder": folder["label"], "listed": len(listed), "upload": "ok", "delete": "ok"})
        except Exception as exc:
            results.append({
                "folder": folder["label"],
                "listed": len(listed),
                "upload": "ok" if created_id else "failed",
                "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            })
    log(json.dumps({"ok": True, "mode": "probe", "results": results}, ensure_ascii=False))


def scan(drive):
    """스케줄 실행: 로컬이 만들어 둔 빈 압축본을 찾아 채워 넣는다(중단된 실행 복구용).

    서비스 계정은 저장공간이 없어 파일을 새로 만들 수 없으므로, 빈 압축본이 없는
    대용량 파일은 그냥 건너뛴다(로컬 파이프라인이 만들고 직접 트리거한다).
    """
    targets = []
    for folder in FOLDERS:
        files = list_files(drive, folder["id"], folder["min_modified"])
        by_name = {f.get("name", ""): f for f in files}
        for f in files:
            if not is_audio(f):
                continue
            name = f.get("name", "")
            if name.endswith(f"{COMPACT_SUFFIX}.mp3"):
                continue
            try:
                size = int(f.get("size", 0))
            except (TypeError, ValueError):
                size = 0
            if size <= THRESHOLD_BYTES:
                continue
            stem = os.path.splitext(name)[0]
            slot = by_name.get(f"{stem}{COMPACT_SUFFIX}.mp3")
            if slot is None:
                log("skip: no compact slot prepared for a large file (local pipeline not yet run)")
                continue
            try:
                slot_size = int(slot.get("size", 0))
            except (TypeError, ValueError):
                slot_size = 0
            if slot_size >= MIN_FILLED_BYTES:
                continue  # 이미 내용이 채워진 압축본이 있음
            targets.append((folder, f, slot["id"]))
    if not targets:
        log(json.dumps({"ok": True, "mode": "scan", "filled": [], "message": "nothing to do"}, ensure_ascii=False))
        return
    workdir = tempfile.mkdtemp()
    filled = []
    for folder, f, slot_id in targets:
        try:
            result = fill_slot(drive, f, slot_id, workdir)
            result["kind"] = folder["label"]
            filled.append(result)
        except Exception as exc:
            log(f"error: {type(exc).__name__}: {str(exc)[:300]}")
            filled.append({"kind": folder["label"], "error": f"{type(exc).__name__}"})
    log(json.dumps({"ok": True, "mode": "scan", "filled": filled}, ensure_ascii=False))
    if any("error" in c for c in filled):
        sys.exit(1)


def fill(drive, spec):
    """TARGET_ID = `원본ID:빈파일ID`. 원본을 압축해 빈 파일 내용을 교체한다."""
    if ":" not in spec:
        raise SystemExit("TARGET_ID must be '<sourceId>:<emptyFileId>'")
    src_id, out_id = spec.split(":", 1)
    meta = drive.files().get(fileId=src_id, fields="id,name,size,parents", supportsAllDrives=True).execute()
    workdir = tempfile.mkdtemp()
    result = fill_slot(drive, meta, out_id, workdir)
    log(json.dumps({"ok": True, "mode": "fill", **result}, ensure_ascii=False))


def main():
    ensure_ffmpeg()
    drive = service()
    mode = (os.environ.get("MODE") or "scan").strip().lower()
    target_id = (os.environ.get("TARGET_ID") or "").strip()
    if mode == "probe":
        probe(drive)
    elif mode == "fill" and target_id:
        fill(drive, target_id)
    else:
        scan(drive)


if __name__ == "__main__":
    main()
