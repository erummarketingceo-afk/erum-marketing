"""구글 드라이브 접근 (서비스 계정).

통화/음성 폴더는 서비스 계정 `place-rank-bot@ongyeol-place-rank.iam.gserviceaccount.com`에
writer로 공유되어 있다. 이 계정은 저장공간이 없어 새 파일을 만들 수는 없고,
읽기/내려받기/휴지통 이동은 된다.
"""
import json
import os

SCOPES = ["https://www.googleapis.com/auth/drive"]


def service():
    raw = (os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if not raw:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON is missing")
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def list_files(drive, folder_id, min_modified_utc=""):
    files = []
    token = None
    q = f"'{folder_id}' in parents and trashed = false"
    if min_modified_utc:
        q += f" and modifiedTime > '{min_modified_utc}'"
    while True:
        resp = drive.files().list(
            q=q,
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


def download(drive, file_id, path):
    from googleapiclient.http import MediaIoBaseDownload

    req = drive.files().get_media(fileId=file_id, supportsAllDrives=True)
    with open(path, "wb") as fh:
        dl = MediaIoBaseDownload(fh, req, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _, done = dl.next_chunk()
    return os.path.getsize(path)


def trash(drive, file_id):
    drive.files().update(fileId=file_id, body={"trashed": True}, supportsAllDrives=True).execute()


def probe(drive, folder_id):
    """폴더 접근 권한만 확인한다(쓰기 없음)."""
    resp = drive.files().get(
        fileId=folder_id, fields="id,name", supportsAllDrives=True,
    ).execute()
    return resp.get("name", "")
