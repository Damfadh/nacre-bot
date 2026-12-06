"""
Handler Telegram untuk sistem pengarsipan dokumentasi PDD/Humas.

Trigger:
- Pesan di grup/channel yang mengandung link Google Drive → auto arsip
- Command /arsip [teks] → arsipkan manual
- Command /cari_arsip [keyword] → cari arsip di Sheets
- Command /status_arsip → cek konfigurasi sistem
"""
import re
import uuid
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, ApplicationHandlerStop

from handlers.permissions import require_admin

from utils.pipeline import (
    run_pipeline,
    run_bulk_pipeline,
    find_archive_links,
    ARCHIVE_LINK_REGEX,
)
from utils.sheets import (
    append_archive_row,
    append_archive_rows,
    search_archives,
    is_sheets_configured,
    find_archive_by_link,
    find_archives_by_links,
    update_archive_title,
    delete_archive_by_id,
    sort_archives,
    sync_archive_dates,
)
from utils.link_checker import check_links_batch, check_single_url

# Regex untuk deteksi link Google Drive dan link dokumentasi lainnya
GDRIVE_PATTERN = ARCHIVE_LINK_REGEX


async def cmd_arsip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Command /arsip [teks] — arsipkan dokumentasi secara manual.
    Bisa juga reply ke pesan yang mengandung link GDrive/dokumentasi.
    Mendukung single link maupun bulk links sekaligus.
    """
    user = update.effective_user
    message = update.message

    # Ambil teks: dari args, dari reply, atau dari teks pesan asli
    if context.args:
        raw_text = " ".join(context.args)
    elif message.reply_to_message and message.reply_to_message.text:
        raw_text = message.reply_to_message.text
    else:
        await message.reply_text(
            "📋 *Cara Penggunaan /arsip:*\n\n"
            "1. Ketik: `/arsip [keterangan acara] [link drive]`\n"
            "2. Atau: *Reply* ke pesan yang mengandung link dokumentasi, "
            "lalu ketik `/arsip`\n"
            "3. Mendukung pengarsipan banyak link sekaligus (Bulk Archive)!\n\n"
            "Contoh:\n"
            "`/arsip Foto Workshop AI Humas 25 Sep 2026 "
            "https://drive.google.com/drive/folders/xxx`",
            parse_mode="Markdown",
        )
        return

    sender_name = user.full_name or user.username or f"User {user.id}"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    links = find_archive_links(raw_text)
    is_bulk = len(links) > 1

    if is_bulk:
        # Cek duplikasi untuk semua link jika Sheets aktif
        dup_map = await find_archives_by_links(links) if is_sheets_configured() else {}
        # ── Mode Pengarsipan Massal (Bulk) ──
        status_msg = await message.reply_text(
            f"⚙️ *Memproses arsip massal (bulk)...*\n\n"
            f"Terdeteksi: *{len(links)} link dokumentasi* ⏳\n"
            f"_Mengekstrak dan mengklasifikasikan setiap kegiatan..._",
            parse_mode="Markdown",
        )

        result = await run_bulk_pipeline(message.text if hasattr(message, "text") and not context.args else raw_text, sender_name, timestamp)
        all_rows = result["database_rows"]
        new_rows = [r for r in all_rows if r.get("Link_Google_Drive") not in dup_map]

        await status_msg.edit_text(
            f"⚙️ *Memproses arsip massal (bulk)...*\n\n"
            f"Terdeteksi: *{len(links)} link* ✅\n"
            f"💾 *Menyimpan {len(new_rows)} link baru ke Google Sheets...*",
            parse_mode="Markdown",
        )

        saved = False
        if is_sheets_configured() and new_rows:
            saved = await append_archive_rows(new_rows)
        elif is_sheets_configured() and not new_rows:
            saved = True

        await status_msg.delete()

        reply_text = result.get("telegram_reply_message", "✅ Arsip massal berhasil diproses.")
        if dup_map:
            dup_lines = "\n".join(
                f"• `{info.get('Nama_Kegiatan', '-')}` ({url})"
                for url, info in dup_map.items()
            )
            reply_text += f"\n\n⚠️ *{len(dup_map)} link dilewati karena sudah ada di arsip:*\n{dup_lines}"
        if not saved and is_sheets_configured():
            reply_text += "\n\n⚠️ _Gagal menyimpan ke Google Sheets. Cek konfigurasi._"
        elif not is_sheets_configured():
            reply_text += "\n\n⚠️ _Google Sheets belum dikonfigurasi. Data tidak tersimpan ke Sheets._"

        await _safe_reply(message, reply_text)
        return

    # Cek duplikasi untuk single link
    if is_sheets_configured() and links:
        existing = await find_archive_by_link(links[0])
        if existing:
            await _send_duplicate_prompt(message, context, existing, raw_text, sender_name, links[0])
            return

    # ── Mode Pengarsipan Tunggal (Single) ──
    status_msg = await message.reply_text(
        "⚙️ *Memproses dokumentasi...*\n\n"
        "```\n"
        "Node 1: Mengekstrak data...    ⏳\n"
        "Node 2: Mengklasifikasi...     ⏳\n"
        "Node 3: Memformat output...    ⏳\n"
        "```",
        parse_mode="Markdown",
    )

    # Jalankan pipeline AI
    result = await run_pipeline(raw_text, sender_name, timestamp)

    # Update status Node 1 & 2 selesai
    await status_msg.edit_text(
        "⚙️ *Memproses dokumentasi...*\n\n"
        "```\n"
        "Node 1: Mengekstrak data...    ✅\n"
        "Node 2: Mengklasifikasi...     ✅\n"
        "Node 3: Memformat output...    ✅\n"
        "```\n\n"
        "💾 Menyimpan ke Google Sheets...",
        parse_mode="Markdown",
    )

    # Simpan ke Google Sheets (Action A)
    saved = False
    if is_sheets_configured():
        saved = await append_archive_row(result["database_row"])

    # Hapus status message
    await status_msg.delete()

    # Kirim balasan konfirmasi (Action B)
    reply_text = result.get("telegram_reply_message", "✅ Arsip berhasil diproses.")

    if not saved and is_sheets_configured():
        reply_text += "\n\n⚠️ _Gagal menyimpan ke Google Sheets. Cek konfigurasi._"
    elif not is_sheets_configured():
        reply_text += "\n\n⚠️ _Google Sheets belum dikonfigurasi. Data tidak tersimpan ke Sheets._"

    await _safe_reply(message, reply_text)


async def _safe_reply(message, text: str, **kwargs):
    """Kirim balasan dengan fallback tanpa markdown jika formatting error."""
    try:
        await message.reply_text(text, parse_mode="Markdown", **kwargs)
    except Exception:
        await message.reply_text(text, **kwargs)


async def _send_duplicate_prompt(
    message,
    context: ContextTypes.DEFAULT_TYPE,
    existing: dict,
    raw_text: str,
    sender_name: str,
    link_url: str,
) -> None:
    """Kirim peringatan link duplikat beserta opsi ganti nama arsip lama."""
    token = uuid.uuid4().hex[:8]
    pending = context.bot_data.setdefault("dup_pending", {})
    pending[token] = {
        "row_index": existing["row_index"],
        "old_title": existing.get("Nama_Kegiatan", "-"),
        "archive_id": existing.get("ID_Arsip", "-"),
        "link": link_url,
        "raw_text": raw_text,
        "sender_name": sender_name,
    }

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Ganti Nama Link Lama", callback_data=f"dup_rename:{token}")],
        [
            InlineKeyboardButton("💾 Tetap Simpan Baru", callback_data=f"dup_keep:{token}"),
            InlineKeyboardButton("❌ Batal", callback_data=f"dup_cancel:{token}"),
        ],
    ])
    msg_text = (
        "⚠️ *Link yang sama sudah ada di arsip!*\n\n"
        f"🔖 *ID Arsip:* `{existing.get('ID_Arsip', '-')}`\n"
        f"📝 *Judul Lama:* {existing.get('Nama_Kegiatan', '-')}\n"
        f"📁 *Kategori:* {existing.get('Kategori', '-')} | 📅 {existing.get('Tanggal_Kegiatan', '-')}\n\n"
        "Apakah Anda ingin mengganti nama link yang lama?"
    )
    try:
        await message.reply_text(msg_text, parse_mode="Markdown", reply_markup=keyboard)
    except Exception:
        await message.reply_text(msg_text.replace("*", "").replace("`", ""), reply_markup=keyboard)


async def handle_dup_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle tombol pilihan saat terdeteksi link duplikat."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    if ":" not in data:
        return
    action, token = data.split(":", 1)
    pending = context.bot_data.get("dup_pending", {})
    item = pending.get(token)

    if not item:
        await query.edit_message_text("⚠️ Sesi konfirmasi duplikat sudah kedaluwarsa.")
        return

    if action == "dup_cancel":
        pending.pop(token, None)
        await query.edit_message_text("❌ Dibatalkan. Arsip lama tetap dipertahankan.")
        return

    if action == "dup_rename":
        context.user_data["awaiting_dup_rename"] = token
        await query.edit_message_text(
            f"✏️ *Ganti Nama Arsip Lama*\n\n"
            f"Judul saat ini: *{item['old_title']}*\n"
            "Silakan ketik dan kirim *judul baru* untuk link ini:",
            parse_mode="Markdown",
        )
        return

    if action == "dup_keep":
        pending.pop(token, None)
        await query.edit_message_text("⚙️ Menyimpan sebagai arsip baru...")
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result = await run_pipeline(item["raw_text"], item["sender_name"], timestamp)
        if is_sheets_configured():
            await append_archive_row(result["database_row"])
        reply_text = result.get("telegram_reply_message", "✅ Dokumentasi berhasil diarsip.")
        await _safe_reply(query.message, reply_text)


async def handle_dup_rename_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Tangkap input teks judul baru setelah user memilih Ganti Nama Link Lama."""
    token = context.user_data.get("awaiting_dup_rename")
    if not token or not update.message or not update.message.text:
        return

    context.user_data.pop("awaiting_dup_rename", None)
    pending = context.bot_data.get("dup_pending", {})
    item = pending.pop(token, None)

    if not item:
        await update.message.reply_text("⚠️ Data arsip sudah kedaluwarsa. Silakan kirim ulang link-nya.")
        raise ApplicationHandlerStop

    new_title = update.message.text.strip()
    ok = await update_archive_title(item["row_index"], new_title)
    if ok:
        await _safe_reply(
            update.message,
            "✅ *Nama link lama berhasil diperbarui!*\n\n"
            f"🔖 *ID Arsip:* `{item['archive_id']}`\n"
            f"📝 *Judul Lama:* {item['old_title']}\n"
            f"🆕 *Judul Baru:* {new_title}",
        )
    else:
        await update.message.reply_text("❌ Gagal memperbarui judul di Google Sheets. Coba lagi nanti.")

    raise ApplicationHandlerStop


async def handle_auto_archive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Handler otomatis: proses pesan grup/channel/private yang mengandung link dokumentasi.
    Mendukung single link maupun bulk links.
    """
    message = update.message or update.channel_post
    if not message or not message.text:
        return

    links = find_archive_links(message.text)
    if not links:
        return

    user = update.effective_user
    if user:
        sender_name = user.full_name or user.username or f"User {user.id}"
    elif update.effective_chat:
        sender_name = update.effective_chat.title or "Channel Post"
    else:
        sender_name = "Anonymous"

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if len(links) > 1:
        dup_map = await find_archives_by_links(links) if is_sheets_configured() else {}
        result = await run_bulk_pipeline(message.text, sender_name, timestamp)
        new_rows = [r for r in result["database_rows"] if r.get("Link_Google_Drive") not in dup_map]
        if is_sheets_configured() and new_rows:
            await append_archive_rows(new_rows)
        reply_text = result.get("telegram_reply_message", f"✅ {len(links)} dokumentasi berhasil diarsip.")
        if dup_map:
            dup_lines = "\n".join(
                f"• `{info.get('Nama_Kegiatan', '-')}` ({url})"
                for url, info in dup_map.items()
            )
            reply_text += f"\n\n⚠️ *{len(dup_map)} link dilewati karena sudah ada di arsip:*\n{dup_lines}"
        await _safe_reply(message, reply_text)
    else:
        if is_sheets_configured():
            existing = await find_archive_by_link(links[0])
            if existing:
                await _send_duplicate_prompt(message, context, existing, message.text, sender_name, links[0])
                return

        result = await run_pipeline(message.text, sender_name, timestamp)
        if is_sheets_configured():
            await append_archive_row(result["database_row"])
        reply_text = result.get("telegram_reply_message", "✅ Dokumentasi diarsip.")
        await _safe_reply(message, reply_text)


async def cmd_cari_arsip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Command /cari_arsip [keyword] — cari dokumentasi di Google Sheets.
    """
    if not context.args:
        await update.message.reply_text(
            "🔍 *Pencarian Arsip Dokumentasi*\n\n"
            "Cara pakai: `/cari_arsip [kata kunci]`\n\n"
            "Contoh:\n"
            "• `/cari_arsip workshop`\n"
            "• `/cari_arsip rapat september`\n"
            "• `/cari_arsip Event Utama`",
            parse_mode="Markdown",
        )
        return

    if not is_sheets_configured():
        await update.message.reply_text(
            "⚠️ Google Sheets belum dikonfigurasi.\n"
            "Hubungi admin untuk setup.",
        )
        return

    keyword = " ".join(context.args)
    await update.message.reply_text(f"🔍 Mencari: *{keyword}*...", parse_mode="Markdown")

    results = await search_archives(keyword)

    if not results:
        await update.message.reply_text(
            f"❌ Tidak ditemukan arsip dengan kata kunci: *{keyword}*",
            parse_mode="Markdown",
        )
        return

    # Format hasil pencarian
    lines = [f"📂 *Ditemukan {len(results)} Arsip untuk '{keyword}':*\n"]
    for r in results[:10]:  # maks 10 hasil
        link = r.get("Link_Google_Drive", "-")
        link_text = f"[Buka Drive]({link})" if link and link != "NULL" else "❌ Tidak ada link"
        lines.append(
            f"🔖 `{r.get('ID_Arsip', '-')}` | *{r.get('Nama_Kegiatan', '-')}*\n"
            f"   📁 {r.get('Kategori', '-')} | 📅 {r.get('Tanggal_Kegiatan', '-')}\n"
            f"   🏷️ _{r.get('Tags', '-')}_\n"
            f"   🔗 {link_text}\n"
        )

    if len(results) > 10:
        lines.append(f"\n_...dan {len(results) - 10} hasil lainnya. Perluas kata kunci untuk hasil lebih spesifik._")

    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="Markdown",
        disable_web_page_preview=True,
    )


async def cmd_status_arsip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Command /status_arsip — cek konfigurasi sistem arsip."""
    import os
    sheets_ok = is_sheets_configured()
    from config import GEMINI_API_KEY, SHEETS_ID

    gemini_key = os.getenv("GEMINI_API_KEY") or GEMINI_API_KEY
    sheets_id = os.getenv("SHEETS_ID") or SHEETS_ID

    gemini_ok = bool(gemini_key)
    sheets_id_ok = bool(sheets_id)

    status = (
        "📊 *Status Sistem Arsip Dokumentasi*\n"
        "⚡ Model AI: `gemini-3.5-flash`\n\n"
        f"{'✅' if gemini_ok else '❌'} Gemini AI API Key\n"
        f"{'✅' if sheets_id_ok else '❌'} Google Sheets ID\n"
        f"{'✅' if sheets_ok else '❌'} Service Account Credentials\n\n"
    )

    if sheets_ok and gemini_ok:
        status += "🟢 *Sistem siap!* Semua komponen aktif."
    else:
        status += "🔴 *Sistem belum siap.* Beberapa konfigurasi kurang."
        if not gemini_ok:
            status += "\n• Set `GEMINI_API_KEY` di Railway Variables"
        if not sheets_id_ok:
            status += "\n• Set `SHEETS_ID` di Railway Variables"
        if not sheets_ok:
            status += "\n• Upload file `credentials.json` Service Account"

    await update.message.reply_text(status, parse_mode="Markdown")


async def cmd_cek_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Command /cek_link [url / teks] — Cek status kesehatan link apakah Work, Butuh Akses, atau Rusak.
    Bisa juga me-reply pesan apa saja yang mengandung link.
    """
    message = update.message
    if not message:
        return

    # Ambil teks dari args atau reply
    if context.args:
        raw_text = " ".join(context.args)
    elif message.reply_to_message and message.reply_to_message.text:
        raw_text = message.reply_to_message.text
    else:
        await message.reply_text(
            "🔍 *Cara Pakai /cek_link:*\n\n"
            "1. Ketik: `/cek_link [url]`\n"
            "2. Atau: *Reply* ke pesan yang mengandung satu atau banyak link, lalu ketik `/cek_link`\n\n"
            "Bot akan memeriksa apakah link tersebut:\n"
            "• 🟢 *Work* (Bisa diakses langsung)\n"
            "• 🔒 *Butuh Akses* (Private / Perlu Request Access)\n"
            "• 🔴 *Rusak* (404 / File Tidak Ditemukan)",
            parse_mode="Markdown",
        )
        return

    links = find_archive_links(raw_text)
    if not links:
        # Coba cari link generik jika bukan link drive/shortlink
        links = [m.rstrip(".,;)>]\n\r\t \"'") for m in re.findall(r"https?://\S+", raw_text)]

    if not links:
        await message.reply_text("❌ Tidak ditemukan link yang valid dalam pesan tersebut.")
        return

    status_msg = await message.reply_text(
        f"🔍 *Mengecek status {len(links)} link...* ⏳\n_Memverifikasi keterbukaan akses dan respons server..._",
        parse_mode="Markdown",
    )

    results = await check_links_batch(links, max_concurrent=15, timeout_sec=8.0)

    try:
        await status_msg.delete()
    except Exception:
        pass

    if len(results) == 1:
        res = results[0]
        reply = (
            f"🔍 *HASIL PENGECEKAN LINK*\n\n"
            f"🔗 *URL:* {res['url']}\n"
            f"📊 *Status:* {res['icon']} *{res['label']}*\n"
            f"📝 *Keterangan:* {res['detail']}\n"
        )
        if res.get("final_url") and res["final_url"] != res["url"]:
            reply += f"🎯 *Target Asli:* `{res['final_url'][:60]}...`\n"

        if res["status"] == "RESTRICTED":
            reply += "\n⚠️ *Catatan:* Link ini memerlukan izin akses. Buka Google Drive > Bagikan > Ubah menjadi *'Siapa saja yang memiliki link'* jika ingin dapat diakses publik."
        elif res["status"] == "BROKEN":
            reply += "\n🔴 *Peringatan:* Link tidak dapat diakses atau file telah dihapus."
        else:
            reply += "\n✅ *Link normal dan siap diakses siapa saja.*"

        await _safe_reply(message, reply)
        return

    # Multiple links
    valid_cnt = sum(1 for r in results if r["status"] == "VALID")
    restr_cnt = sum(1 for r in results if r["status"] == "RESTRICTED")
    broken_cnt = sum(1 for r in results if r["status"] == "BROKEN")

    lines = [
        f"🔍 *HASIL PENGECEKAN {len(results)} LINK*\n",
        f"📊 *Ringkasan Status:*",
        f"• 🟢 *Work / Siap Akses:* `{valid_cnt}`",
    ]
    if restr_cnt > 0:
        lines.append(f"• 🔒 *Butuh Akses (Restricted):* `{restr_cnt}`")
    if broken_cnt > 0:
        lines.append(f"• 🔴 *Rusak / 404:* `{broken_cnt}`")

    lines.append("\n📋 *Detail Status Setiap Link:*")
    for i, res in enumerate(results[:15], 1):
        lines.append(f"{i}. {res['icon']} [Buka Link]({res['url']}) — *{res['label']}*")

    if len(results) > 15:
        lines.append(f"\n_...dan {len(results) - 15} link lainnya._")

    if restr_cnt > 0:
        lines.append(f"\n⚠️ Ditemukan *{restr_cnt} link* yang membutuhkan izin akses (restricted). Pastikan setting Google Drive sudah diatur agar orang lain bisa melihat.")

    await _safe_reply(message, "\n".join(lines))


@require_admin
async def cmd_hapus_arsip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Command /hapus_arsip [ID_Arsip] — Admin: hapus arsip dari Google Sheets."""
    if not context.args:
        await update.message.reply_text(
            "🗑️ *Hapus Arsip Dokumentasi*\n\n"
            "Cara pakai: `/hapus_arsip [ID_Arsip]`\n"
            "Contoh: `/hapus_arsip DOC-20261206-201500`",
            parse_mode="Markdown",
        )
        return

    if not is_sheets_configured():
        await update.message.reply_text("⚠️ Google Sheets belum dikonfigurasi.")
        return

    archive_id = context.args[0].strip()
    deleted = await delete_archive_by_id(archive_id)
    if deleted:
        await _safe_reply(
            update.message,
            "✅ *Arsip berhasil dihapus dari Google Sheets!*\n\n"
            f"🔖 *ID Arsip:* `{deleted.get('ID_Arsip', archive_id)}`\n"
            f"📝 *Judul:* {deleted.get('Nama_Kegiatan', '-')}",
        )
    else:
        await update.message.reply_text(
            f"❌ Arsip dengan ID `{archive_id}` tidak ditemukan di Google Sheets.",
            parse_mode="Markdown",
        )


@require_admin
async def cmd_urutkan_arsip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Command /urutkan_arsip [tanggal|input|judul|id|kategori] [asc|desc] — Admin: urutkan Google Sheets."""
    if not is_sheets_configured():
        await update.message.reply_text("⚠️ Google Sheets belum dikonfigurasi.")
        return

    args = [a.lower() for a in (context.args or [])]
    if not args:
        await update.message.reply_text(
            "📊 *Urutkan Arsip Google Sheets*\n\n"
            "Cara pakai: `/urutkan_arsip [kriteria] [asc/desc]`\n\n"
            "Pilihan kriteria:\n"
            "• `tanggal` — urut berdasarkan Tanggal Kegiatan\n"
            "• `input` — urut berdasarkan Waktu Input\n"
            "• `judul` — urut abjad A–Z Nama Kegiatan\n"
            "• `id` — urut berdasarkan ID Arsip\n"
            "• `kategori` — urut berdasarkan Kategori\n\n"
            "Contoh:\n"
            "• `/urutkan_arsip tanggal`\n"
            "• `/urutkan_arsip tanggal desc` (terbaru di atas)\n"
            "• `/urutkan_arsip judul`",
            parse_mode="Markdown",
        )
        return

    sort_by = args[0]
    descending = len(args) > 1 and args[1] in ("desc", "turun", "terbaru", "za")
    status_msg = await update.message.reply_text("⏳ Sedang mengurutkan Google Sheets...")

    ok, count, col_name = await sort_archives(sort_by=sort_by, descending=descending)
    try:
        await status_msg.delete()
    except Exception:
        pass

    if ok:
        arah = "menurun (terbaru/Z→A)" if descending else "menaik (terlama/A→Z)"
        await _safe_reply(
            update.message,
            "✅ *Google Sheets berhasil diurutkan!*\n\n"
            f"📌 *Berdasarkan:* `{col_name}` ({arah})\n"
            f"📊 *Total baris:* {count} arsip",
        )
    else:
        await update.message.reply_text("❌ Gagal mengurutkan Google Sheets. Cek konfigurasi.")


@require_admin
async def cmd_sync_tanggal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Command /sync_tanggal [semua] — Admin: perbarui tanggal arsip lama dari metadata Drive."""
    if not is_sheets_configured():
        await update.message.reply_text("⚠️ Google Sheets belum dikonfigurasi.")
        return

    args = [a.lower() for a in (context.args or [])]
    overwrite_all = bool(args and args[0] in ("semua", "all", "force"))

    status_msg = await update.message.reply_text(
        "⏳ Sedang membaca metadata tanggal dari Google Drive untuk arsip lama...\n"
        "_Proses ini bisa memakan waktu beberapa detik._",
        parse_mode="Markdown",
    )

    ok, checked, updated, err_msg = await sync_archive_dates(overwrite_all=overwrite_all)
    try:
        await status_msg.delete()
    except Exception:
        pass

    if ok:
        await _safe_reply(
            update.message,
            "✅ *Sinkronisasi tanggal arsip selesai!*\n\n"
            f"🔍 *Link dicek:* {checked}\n"
            f"📅 *Tanggal diperbarui:* {updated} arsip\n\n"
            "💡 Ketik `/urutkan_arsip tanggal` jika ingin langsung mengurutkan tabelnya.",
        )
    else:
        await _safe_reply(
            update.message,
            f"❌ Gagal menyinkronkan tanggal.\nDetail: `{err_msg or 'Unknown error'}`",
        )
