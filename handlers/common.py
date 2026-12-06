"""
Handler untuk command umum: /start, /help, /cari, /myid
"""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes


async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler /myid — tampilkan Telegram user ID."""
    user = update.effective_user
    await update.message.reply_text(
        f"🪪 *Info Akun Telegram Kamu:*\n\n"
        f"• ID: `{user.id}`\n"
        f"• Nama: {user.full_name}\n"
        f"• Username: @{user.username or '-'}\n\n"
        f"_Salin angka ID di atas untuk dikirim ke admin._",
        parse_mode="Markdown",
    )
from database import upsert_user, search_photos, list_categories
from handlers.permissions import require_not_banned, is_admin
from utils.sheets import search_archives, is_sheets_configured


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler /start - daftarkan user & tampilkan menu."""
    user = update.effective_user

    # Simpan user ke database (tidak crash jika Supabase error)
    try:
        upsert_user(
            user_id=user.id,
            username=user.username,
            full_name=user.full_name or user.first_name or "Unknown",
        )
    except Exception as e:
        print(f"[DB] Error upsert_user: {e}")

    try:
        admin = is_admin(user.id)
    except Exception:
        admin = False
    role_text = "👑 Admin" if admin else "👤 User"

    welcome_text = (
        f"👋 Halo, *{user.first_name}*!\n\n"
        f"Selamat datang di *Nacre Bot* 🤖\n"
        f"Role Anda: {role_text}\n\n"
        "📋 *Menu Utama:*\n"
        "🔍 /cari — Cari foto\n"
        "📂 /kategori — Lihat semua kategori\n"
        "ℹ️ /help — Bantuan\n"
    )

    if admin:
        welcome_text += (
            "\n*🔧 Menu Admin:*\n"
            "➕ /tambah — Tambah foto baru\n"
            "🗑️ /hapus — Hapus foto\n"
            "👥 /users — Kelola user\n"
        )

    keyboard = [
        [
            InlineKeyboardButton("🔍 Cari Foto", switch_inline_query_current_chat=""),
            InlineKeyboardButton("📂 Kategori", callback_data="show_categories"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        welcome_text,
        parse_mode="Markdown",
        reply_markup=reply_markup,
    )


@require_not_banned
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler /help."""
    help_text = (
        "📖 *Panduan Singkat Nacre Bot*\n"
        "Bot ini membantu menyimpan, merapikan, dan mencari link dokumentasi serta foto dengan cepat.\n\n"
        "1️⃣ *Simpan Link Google Drive (Arsip)*\n"
        "• Cukup kirim link Google Drive ke chat ini, atau pakai `/arsip [nama acara] [link]`.\n"
        "• Jika mengirim link saja tanpa keterangan, bot otomatis mengambil judul dari nama folder/file Drive tersebut (selama linknya terbuka untuk umum).\n"
        "• Jika link yang sama sudah pernah disimpan, bot akan mengingatkan dan memberi pilihan untuk mengganti namanya.\n"
        "• Cari arsip yang sudah tersimpan: `/cari_arsip [kata kunci]`\n\n"
        "2️⃣ *Cek Kondisi Link*\n"
        "• Pakai `/cek_link [link]` (atau balas pesan yang berisi link) untuk cek apakah link bisa dibuka, masih terkunci, atau rusak.\n\n"
        "3️⃣ *Cari Koleksi Foto*\n"
        "• `/cari [kata kunci]` — cari foto berdasarkan judul\n"
        "• `/kategori` — lihat foto berdasarkan kategori\n\n"
        "4️⃣ *Tanya Asisten AI*\n"
        "• `/ai [pertanyaan]` — ngobrol atau minta bantuan cari dokumentasi\n"
        "• `/cari_ai [kata kunci]` — pencarian pintar dengan AI\n\n"
        "ℹ️ *Lainnya:* `/start` (menu utama) | `/myid` (cek ID Telegram)"
    )

    if is_admin(update.effective_user.id):
        help_text += (
            "\n\n👑 *Khusus Admin:*\n"
            "• `/tambah` — tambah foto baru\n"
            "• `/hapus [ID]` — hapus foto\n"
            "• `/hapus_arsip [ID]` — hapus arsip link di Sheets\n"
            "• `/urutkan_arsip [kriteria]` — urutkan tabel Sheets\n"
            "• `/sync_tanggal` — update tanggal arsip lama dari Drive\n"
            "• `/audit_channel` — cek & rapikan semua link arsip\n"
            "• `/status_arsip` — cek status koneksi bot\n"
            "• `/setadmin [ID]` | `/ban [ID]` | `/unban [ID]`"
        )

    await update.message.reply_text(help_text, parse_mode="Markdown")


@require_not_banned
async def cmd_cari(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler /cari [keyword] — mencari foto di database sekaligus arsip di Google Sheets."""
    keyword = " ".join(context.args) if context.args else ""

    if not keyword:
        await update.message.reply_text(
            "🔍 Masukkan kata kunci setelah /cari\n"
            "Contoh: `/cari upacara`",
            parse_mode="Markdown",
        )
        return

    await update.message.reply_text(f"🔍 Mencari: *{keyword}*...", parse_mode="Markdown")
    photos = search_photos(keyword=keyword)
    archives = await search_archives(keyword) if is_sheets_configured() else []

    if not photos and not archives:
        await update.message.reply_text(
            f"❌ Tidak ada foto atau arsip ditemukan untuk: *{keyword}*\n"
            "Coba kata kunci lain atau ketuk /kategori",
            parse_mode="Markdown",
        )
        return

    if photos:
        keyboard = [
            [
                InlineKeyboardButton(
                    f"[{photo['id']}] {photo['title']} ({photo['category']})",
                    callback_data=f"get_photo:{photo['id']}",
                )
            ]
            for photo in photos[:10]
        ]
        await update.message.reply_text(
            f"📸 Ditemukan *{len(photos)}* foto:\nKetuk untuk mengambil foto 👇",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )

    if archives:
        lines = [f"📂 *Ditemukan {len(archives)} Arsip Link untuk '{keyword}':*\n"]
        for r in archives[:10]:
            link = r.get("Link_Google_Drive", "-")
            link_text = f"[Buka Drive]({link})" if link and link != "NULL" else "❌ Tidak ada link"
            lines.append(
                f"🔖 `{r.get('ID_Arsip', '-')}` | *{r.get('Nama_Kegiatan', '-')}*\n"
                f"   📁 {r.get('Kategori', '-')} | 📅 {r.get('Tanggal_Kegiatan', '-')}\n"
                f"   🔗 {link_text}\n"
            )
        if len(archives) > 10:
            lines.append(f"\n_...dan {len(archives) - 10} arsip lainnya._")
        await update.message.reply_text(
            "\n".join(lines),
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )


@require_not_banned
async def cmd_kategori(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handler /kategori — tampilkan semua kategori."""
    categories = list_categories()

    if not categories:
        await update.message.reply_text("📂 Belum ada kategori tersedia.")
        return

    keyboard = [
        [InlineKeyboardButton(f"📁 {cat}", callback_data=f"browse_category:{cat}")]
        for cat in categories
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(
        "📂 *Pilih Kategori:*",
        parse_mode="Markdown",
        reply_markup=reply_markup,
    )
