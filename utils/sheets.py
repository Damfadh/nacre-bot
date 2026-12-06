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

import gspread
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

