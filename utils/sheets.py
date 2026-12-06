"""
Integrasi Google Sheets untuk penyimpanan arsip dokumentasi.
Mendukung 2 metode autentikasi:
1. File credentials.json langsung (lokal)
2. Environment variable GOOGLE_CREDENTIALS_BASE64 (Railway/cloud)
"""
import asyncio
import base64
import json
import os
import re
from datetime import datetime
from typing import Optional

import aiohttp
import gspread
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.service_account import Credentials
from config import SHEETS_ID, SHEETS_CREDENTIALS_FILE

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# Header kolom sesuai blueprint
HEADERS = [
    "ID_Arsip",
    "Tanggal_Kegiatan",
    "Nama_Kegiatan",
    "Kategori",
    "Tags",
    "Link_Google_Drive",
    "Pengirim",
    "Format_Nama_Folder",
    "Waktu_Input",
    "Status_Link",
]


def _get_credentials() -> Credentials:
    """
    Ambil Google credentials dengan fallback:
    1. File credentials.json (untuk lokal / Railway dengan file mount)
    2. Environment variable GOOGLE_CREDENTIALS_BASE64 (lebih mudah di Railway)
    """
    # Metode 1: File langsung
    if SHEETS_CREDENTIALS_FILE and os.path.exists(SHEETS_CREDENTIALS_FILE):
        return Credentials.from_service_account_file(
            SHEETS_CREDENTIALS_FILE, scopes=SCOPES
        )

    # Metode 2: Base64 dari environment variable
    b64 = os.getenv("GOOGLE_CREDENTIALS_BASE64", "")
    if b64:
        json_data = json.loads(base64.b64decode(b64).decode("utf-8"))
        return Credentials.from_service_account_info(json_data, scopes=SCOPES)

    raise ValueError(
        "Google credentials tidak ditemukan! "
        "Set GOOGLE_CREDENTIALS_BASE64 atau sediakan file credentials.json"
    )

_client: Optional[gspread.Client] = None
_sheet: Optional[gspread.Worksheet] = None


def get_sheet() -> gspread.Worksheet:
    """Singleton: ambil worksheet Google Sheets."""
    global _client, _sheet

    if _sheet is not None:
        return _sheet

    creds = _get_credentials()
    _client = gspread.authorize(creds)
    spreadsheet = _client.open_by_key(SHEETS_ID)

    # Ambil sheet pertama (atau buat jika belum ada)
    try:
        _sheet = spreadsheet.worksheet("Arsip Dokumentasi")
    except gspread.WorksheetNotFound:
        _sheet = spreadsheet.add_worksheet(
            title="Arsip Dokumentasi", rows=1000, cols=len(HEADERS)
        )
        # Buat header
        _sheet.append_row(HEADERS, value_input_option="RAW")

    return _sheet


async def append_archive_row(database_row: dict) -> bool:
    """
    Tambahkan baris baru ke Google Sheets (Action A dari blueprint).
    Returns True jika berhasil.
    """
    loop = asyncio.get_event_loop()
    try:
        def _append():
            sheet = get_sheet()
            row = [
                database_row.get("ID_Arsip", ""),
                database_row.get("Tanggal_Kegiatan", ""),
                database_row.get("Nama_Kegiatan", ""),
                database_row.get("Kategori", ""),
                database_row.get("Tags", ""),
                database_row.get("Link_Google_Drive", ""),
                database_row.get("Pengirim", ""),
                database_row.get("Format_Nama_Folder", ""),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),  # Waktu_Input
                database_row.get("Status_Link", "VALID"),
            ]
            sheet.append_row(row, value_input_option="USER_ENTERED")
            return True

        return await loop.run_in_executor(None, _append)

    except Exception as e:
        print(f"[Sheets] Error append row: {e}")
        return False


async def append_archive_rows(database_rows: list[dict]) -> bool:
    """
    Tambahkan beberapa baris ke Google Sheets sekaligus (Batch Append).
    Mencegah rate limiting API dan jauh lebih cepat untuk bulk links.
    Returns True jika berhasil.
    """
    if not database_rows:
        return True
    loop = asyncio.get_event_loop()
    try:
        def _append_batch():
            sheet = get_sheet()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            rows = []
            for item in database_rows:
                rows.append([
                    item.get("ID_Arsip", ""),
                    item.get("Tanggal_Kegiatan", ""),
                    item.get("Nama_Kegiatan", ""),
                    item.get("Kategori", ""),
                    item.get("Tags", ""),
                    item.get("Link_Google_Drive", ""),
                    item.get("Pengirim", ""),
                    item.get("Format_Nama_Folder", ""),
                    item.get("Waktu_Input") or now_str,
                    item.get("Status_Link", "VALID"),
                ])
            sheet.append_rows(rows, value_input_option="USER_ENTERED")
            return True

        return await loop.run_in_executor(None, _append_batch)

    except Exception as e:
        print(f"[Sheets] Error batch append rows: {e}")
        return False


async def search_archives(keyword: str) -> list[dict]:
    """
    Cari arsip di Google Sheets berdasarkan keyword.
    Mencari di kolom: Nama_Kegiatan, Tags, Kategori.
    """
    loop = asyncio.get_event_loop()
    try:
        def _search():
            sheet = get_sheet()
            all_records = sheet.get_all_records()
            keyword_lower = keyword.lower()
            results = []
            for record in all_records:
                searchable = " ".join([
                    str(record.get("Nama_Kegiatan", "")),
                    str(record.get("Tags", "")),
                    str(record.get("Kategori", "")),
                ]).lower()
                if keyword_lower in searchable:
                    results.append(record)
            return results

        return await loop.run_in_executor(None, _search)

    except Exception as e:
        print(f"[Sheets] Error search: {e}")
        return []


def is_sheets_configured() -> bool:
    """Cek apakah Google Sheets sudah dikonfigurasi (file JSON atau Base64)."""
    has_credentials = (
        bool(SHEETS_CREDENTIALS_FILE and os.path.exists(SHEETS_CREDENTIALS_FILE))
        or bool(os.getenv("GOOGLE_CREDENTIALS_BASE64", ""))
    )
    return bool(SHEETS_ID and has_credentials)


def _normalize_link(url: str) -> str:
    """Normalisasi link agar variasi URL Google Drive yang sama tetap terdeteksi duplikat."""
    clean = (url or "").strip().rstrip("/")
    if not clean:
        return ""
    patterns = [
        r"/file/d/([a-zA-Z0-9_-]+)",
        r"/folders/([a-zA-Z0-9_-]+)",
        r"[?&]id=([a-zA-Z0-9_-]+)",
    ]
    for pattern in patterns:
        m = re.search(pattern, clean)
        if m:
            return f"gdrive:{m.group(1)}"
    return clean.lower()


async def find_archive_by_link(url: str) -> dict | None:
    """Cari arsip di Google Sheets berdasarkan link. Mengembalikan record + row_index jika ada."""
    matches = await find_archives_by_links([url])
    return matches.get(url)


async def find_archives_by_links(urls: list[str]) -> dict[str, dict]:
    """Cek banyak link sekaligus terhadap arsip di Google Sheets (1x baca sheet)."""
    target_map = {_normalize_link(u): u for u in urls if _normalize_link(u)}
    if not target_map:
        return {}

    loop = asyncio.get_event_loop()
    try:
        def _find():
            sheet = get_sheet()
            all_records = sheet.get_all_records()
            found: dict[str, dict] = {}
            for idx, record in enumerate(all_records):
                norm = _normalize_link(str(record.get("Link_Google_Drive", "")))
                if norm in target_map:
                    orig_url = target_map[norm]
                    if orig_url not in found:
                        item = dict(record)
                        item["row_index"] = idx + 2  # +1 header, +1 1-based index
                        found[orig_url] = item
            return found

        return await loop.run_in_executor(None, _find)
    except Exception as e:
        print(f"[Sheets] Error find_archives_by_links: {e}")
        return {}


async def update_archive_title(row_index: int, new_title: str) -> bool:
    """Update kolom Nama_Kegiatan (kolom ke-3) pada baris tertentu di Google Sheets."""
    loop = asyncio.get_event_loop()
    try:
        def _update():
            sheet = get_sheet()
            col_idx = HEADERS.index("Nama_Kegiatan") + 1
            sheet.update_cell(row_index, col_idx, new_title)
            return True

        return await loop.run_in_executor(None, _update)
    except Exception as e:
        print(f"[Sheets] Error update_archive_title: {e}")
        return False


async def delete_archive_by_id(archive_id: str) -> dict | None:
    """Hapus baris arsip dari Google Sheets berdasarkan ID_Arsip."""
    target_id = (archive_id or "").strip().upper()
    if not target_id:
        return None

    loop = asyncio.get_event_loop()
    try:
        def _delete():
            sheet = get_sheet()
            all_records = sheet.get_all_records()
            for idx, record in enumerate(all_records):
                if str(record.get("ID_Arsip", "")).strip().upper() == target_id:
                    sheet.delete_rows(idx + 2)
                    return dict(record)
            return None

        return await loop.run_in_executor(None, _delete)
    except Exception as e:
        print(f"[Sheets] Error delete_archive_by_id: {e}")
        return None


SORT_COLUMN_MAP = {
    "tanggal": "Tanggal_Kegiatan",
    "kegiatan": "Tanggal_Kegiatan",
    "waktu": "Tanggal_Kegiatan",
    "input": "Waktu_Input",
    "waktu_input": "Waktu_Input",
    "judul": "Nama_Kegiatan",
    "nama": "Nama_Kegiatan",
    "abjad": "Nama_Kegiatan",
    "alphabet": "Nama_Kegiatan",
    "id": "ID_Arsip",
    "kategori": "Kategori",
}


def _norm_header(name: str) -> str:
    """Normalisasi nama header kolom (spasi/underscore/huruf besar dianggap sama)."""
    return re.sub(r"[\s_]+", "_", (name or "").strip().lower())


def _find_col_idx(headers: list[str], *candidates: str) -> int:
    """Cari index kolom dari beberapa variasi nama header, atau -1 jika tidak ada."""
    norm_headers = [_norm_header(h) for h in headers]
    for cand in candidates:
        nc = _norm_header(cand)
        if nc in norm_headers:
            return norm_headers.index(nc)
    return -1


async def sort_archives(sort_by: str = "tanggal", descending: bool = False) -> tuple[bool, int, str]:
    """
    Urutkan seluruh baris di tab 'Arsip Dokumentasi' berdasarkan kolom tertentu.
    Returns (success, row_count, column_name).
    """
    col_name = SORT_COLUMN_MAP.get(sort_by.lower().strip(), "Tanggal_Kegiatan")
    loop = asyncio.get_event_loop()
    try:
        def _sort():
            sheet = get_sheet()
            all_values = sheet.get_all_values()
            if len(all_values) <= 1:
                return (True, 0, col_name)

            headers = all_values[0]
            data_rows = all_values[1:]
            col_idx = _find_col_idx(headers, col_name)
            if col_idx < 0:
                col_idx = 1

            def _key(row: list[str]) -> str:
                val = row[col_idx] if col_idx < len(row) else ""
                return str(val).strip().lower()

            sorted_rows = sorted(data_rows, key=_key, reverse=descending)
            sheet.clear()
            sheet.update([headers] + sorted_rows, "A1", value_input_option="USER_ENTERED")
            return (True, len(sorted_rows), col_name)

        return await loop.run_in_executor(None, _sort)
    except Exception as e:
        print(f"[Sheets] Error sort_archives: {e}")
        return (False, 0, col_name)


def _parse_drive_date(raw_date: str) -> str | None:
    """Konversi format tanggal EXIF/ISO Drive ('2026:10:12 08:30:00' / '2026-10-12T...') ke 'YYYY-MM-DD'."""
    if not raw_date:
        return None
    m = re.match(r"(\d{4})[:\-](\d{2})[:\-](\d{2})", raw_date.strip())
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


async def get_gdrive_metadata_date(url: str, timeout_sec: float = 6.0) -> str | None:
    """
    Ambil tanggal pengambilan foto (EXIF imageMediaMetadata.time) atau createdTime
    dari metadata Google Drive API v3 memakai Service Account yang sudah ada.
    """
    norm = _normalize_link(url)
    if not norm.startswith("gdrive:"):
        return None
    item_id = norm.split(":", 1)[1]

    try:
        loop = asyncio.get_event_loop()

        def _get_token() -> str:
            creds = _get_credentials()
            if not creds.valid or not creds.token:
                creds.refresh(GoogleAuthRequest())
            return creds.token

        token = await loop.run_in_executor(None, _get_token)
        if not token:
            return None

        headers = {"Authorization": f"Bearer {token}"}
        timeout = aiohttp.ClientTimeout(total=timeout_sec)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            meta_url = (
                f"https://www.googleapis.com/drive/v3/files/{item_id}"
                "?fields=id,name,mimeType,createdTime,modifiedTime,imageMediaMetadata(time)"
                "&supportsAllDrives=true"
            )
            async with session.get(meta_url, headers=headers) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()

            # Jika file tunggal: prioritaskan EXIF time, lalu createdTime
            if data.get("mimeType") != "application/vnd.google-apps.folder":
                exif_time = (data.get("imageMediaMetadata") or {}).get("time")
                return _parse_drive_date(exif_time) or _parse_drive_date(data.get("createdTime", ""))

            # Jika folder: cek hingga 15 file di dalamnya untuk mencari EXIF foto
            list_url = (
                "https://www.googleapis.com/drive/v3/files"
                f"?q='{item_id}'+in+parents+and+trashed=false"
                "&fields=files(id,name,mimeType,createdTime,imageMediaMetadata(time))"
                "&orderBy=createdTime&pageSize=15"
                "&supportsAllDrives=true&includeItemsFromAllDrives=true"
            )
            async with session.get(list_url, headers=headers) as resp:
                if resp.status != 200:
                    return _parse_drive_date(data.get("createdTime", ""))
                listing = await resp.json()

            files = listing.get("files", [])
            exif_dates = []
            created_dates = []
            for f in files:
                exif = _parse_drive_date((f.get("imageMediaMetadata") or {}).get("time", ""))
                if exif:
                    exif_dates.append(exif)
                cdate = _parse_drive_date(f.get("createdTime", ""))
                if cdate:
                    created_dates.append(cdate)

            if exif_dates:
                return min(exif_dates)
            if created_dates:
                return min(created_dates)
            return _parse_drive_date(data.get("createdTime", ""))

    except Exception as e:
        print(f"[Drive Metadata] Skip ({url}): {e}")
        return None


async def sync_archive_dates(overwrite_all: bool = False) -> tuple[bool, int, int, str]:
    """
    Perbarui kolom Tanggal_Kegiatan untuk arsip lama di Google Sheets dari metadata Google Drive.
    Default hanya memproses baris yang tanggalnya kosong/'-'/sama dengan tanggal Waktu_Input.
    Jika overwrite_all=True, cek semua baris yang punya link Google Drive.
    Returns (success, checked_count, updated_count, error_message).
    """
    global _sheet
    loop = asyncio.get_event_loop()
    try:
        all_values = await loop.run_in_executor(None, lambda: get_sheet().get_all_values())
        if len(all_values) <= 1:
            return (True, 0, 0, "")

        headers = all_values[0]
        link_idx = _find_col_idx(headers, "Link_Google_Drive", "Link Google Drive")
        date_idx = _find_col_idx(headers, "Tanggal_Kegiatan", "Tanggal Kegiatan")
        input_idx = _find_col_idx(headers, "Waktu_Input", "Waktu Input")
        if link_idx < 0 or date_idx < 0:
            return (
                False,
                0,
                0,
                f"Kolom wajib tidak ditemukan di tab 'Arsip Dokumentasi'. Header terbaca: {headers}",
            )

        candidates: list[tuple[int, str]] = []
        for row_i in range(1, len(all_values)):
            row = all_values[row_i]
            while len(row) < len(headers):
                row.append("")
            link = row[link_idx].strip()
            if not _normalize_link(link).startswith("gdrive:"):
                continue

            cur_date = row[date_idx].strip()
            input_date = row[input_idx].strip()[:10] if input_idx >= 0 else ""
            needs_sync = (
                overwrite_all
                or not cur_date
                or cur_date == "-"
                or (input_date and cur_date == input_date)
            )
            if needs_sync:
                candidates.append((row_i, link))

        if not candidates:
            return (True, 0, 0, "")

        sem = asyncio.Semaphore(5)

        async def _fetch(row_i: int, url: str) -> tuple[int, str | None]:
            async with sem:
                return (row_i, await get_gdrive_metadata_date(url))

        results = await asyncio.gather(*[_fetch(r, u) for r, u in candidates])
        updated = 0
        for row_i, drive_date in results:
            if drive_date and all_values[row_i][date_idx].strip() != drive_date:
                all_values[row_i][date_idx] = drive_date
                updated += 1

        if updated > 0:
            def _save():
                sheet = get_sheet()
                sheet.update(all_values, "A1", value_input_option="USER_ENTERED")

            await loop.run_in_executor(None, _save)

        return (True, len(candidates), updated, "")
    except Exception as e:
        _sheet = None
        err = f"{type(e).__name__}: {e}"
        print(f"[Sheets] Error sync_archive_dates: {err}")
        return (False, 0, 0, err)


# ─────────────────────────────────────────────
# AUDIT: Multi-Tab Support
# ─────────────────────────────────────────────

AUDIT_TABS = {
    "valid": "ACTIVE_VALID",
    "duplicate": "DUPLICATE",
    "broken": "BROKEN_RESTRICTED",
}

AUDIT_HEADERS = {
    "valid": ["Kategori", "Judul", "Tanggal_Kegiatan", "Link_Google_Drive", "Pengirim", "Tags"],
    "duplicate": ["Link_Google_Drive", "Pengirim", "Nama_Kegiatan", "Tanggal"],
    "broken": ["Link_Google_Drive", "Issue_Type", "Pengirim"],
}


def _get_or_create_tab(
    spreadsheet: gspread.Spreadsheet,
    tab_name: str,
    headers: list[str],
) -> gspread.Worksheet:
    """Ambil atau buat tab worksheet dengan header."""
    try:
        ws = spreadsheet.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=tab_name, rows=1000, cols=len(headers))
        ws.append_row(headers, value_input_option="RAW")
    return ws


async def write_audit_results(audit_result: dict) -> bool:
    """
    Tulis hasil audit ke 3 tab Google Sheets:
    - ACTIVE_VALID : link valid & aktif, sudah dikategorikan
    - DUPLICATE    : link duplikat
    - BROKEN_RESTRICTED : link error/restricted

    Returns True jika berhasil.
    """
    loop = asyncio.get_event_loop()
    try:
        def _write():
            creds = _get_credentials()
            client = gspread.authorize(creds)
            spreadsheet = client.open_by_key(SHEETS_ID)

            # ── Tab ACTIVE_VALID ──
            ws_valid = _get_or_create_tab(
                spreadsheet, AUDIT_TABS["valid"], AUDIT_HEADERS["valid"]
            )
            # Clear lama (keep header baris 1)
            ws_valid.resize(rows=1)
            rows_valid = []
            for cat_group in audit_result.get("categorized_valid_data", []):
                category = cat_group.get("category", "Lainnya")
                for item in cat_group.get("items", []):
                    rows_valid.append([
                        category,
                        item.get("title", "-"),
                        item.get("event_date", "-"),
                        item.get("link_drive", "-"),
                        item.get("sender", "-"),
                        item.get("tags", "-"),
                    ])
            if rows_valid:
                ws_valid.append_rows(rows_valid, value_input_option="USER_ENTERED")

            # ── Tab DUPLICATE ──
            ws_dup = _get_or_create_tab(
                spreadsheet, AUDIT_TABS["duplicate"], AUDIT_HEADERS["duplicate"]
            )
            ws_dup.resize(rows=1)
            meta = audit_result.get("_meta", {})
            rows_dup = [
                [
                    d.get("link_drive", "-"),
                    d.get("sender", "-"),
                    d.get("original_text", "-"),
                    d.get("event_date", "-"),
                ]
                for d in meta.get("duplicate_items", [])
            ]
            if rows_dup:
                ws_dup.append_rows(rows_dup, value_input_option="USER_ENTERED")

            # ── Tab BROKEN_RESTRICTED ──
            ws_broken = _get_or_create_tab(
                spreadsheet, AUDIT_TABS["broken"], AUDIT_HEADERS["broken"]
            )
            ws_broken.resize(rows=1)
            rows_broken = [
                [
                    b.get("link_drive", "-"),
                    b.get("issue_type", "UNKNOWN"),
                    b.get("sender", "-"),
                ]
                for b in audit_result.get("broken_or_restricted_list", [])
            ]
            if rows_broken:
                ws_broken.append_rows(rows_broken, value_input_option="USER_ENTERED")

            return True

        return await loop.run_in_executor(None, _write)

    except Exception as e:
        print(f"[Sheets Audit] Error: {e}")
        return False


async def get_all_archive_records() -> list[dict]:
    """
    Ambil semua record dari tab 'Arsip Dokumentasi' untuk diaudit.
    Returns list of dicts dengan key = nama kolom header.
    """
    loop = asyncio.get_event_loop()
    try:
        def _fetch():
            creds = _get_credentials()
            client = gspread.authorize(creds)
            spreadsheet = client.open_by_key(SHEETS_ID)
            try:
                ws = spreadsheet.worksheet("Arsip Dokumentasi")
                return ws.get_all_records()
            except gspread.WorksheetNotFound:
                return []

        return await loop.run_in_executor(None, _fetch)

    except Exception as e:
        print(f"[Sheets] Error get_all_archive_records: {e}")
        return []

