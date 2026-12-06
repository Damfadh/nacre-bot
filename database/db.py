"""
Koneksi ke Neon PostgreSQL dan helper functions untuk database
"""
import re
import psycopg
from psycopg.rows import dict_row
from config import DATABASE_URL

_schema_initialized = False

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id BIGINT PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    role TEXT DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    is_banned BOOLEAN DEFAULT FALSE,
    joined_at TIMESTAMPTZ DEFAULT NOW(),
    last_active TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS photos (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT,
    category TEXT DEFAULT 'umum',
    gdrive_link TEXT,
    gdrive_file_id TEXT,
    telegram_file_id TEXT,
    source_type TEXT DEFAULT 'gdrive' CHECK (source_type IN ('gdrive', 'telegram')),
    uploaded_by BIGINT REFERENCES users(id),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS request_logs (
    id SERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES users(id),
    photo_id INT REFERENCES photos(id),
    requested_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_photos_category ON photos(category);
CREATE INDEX IF NOT EXISTS idx_photos_active ON photos(is_active);
CREATE INDEX IF NOT EXISTS idx_photos_title ON photos USING gin(to_tsvector('simple', title));

CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger WHERE tgname = 'trigger_photos_updated_at'
    ) THEN
        CREATE TRIGGER trigger_photos_updated_at
            BEFORE UPDATE ON photos
            FOR EACH ROW
            EXECUTE FUNCTION update_updated_at();
    END IF;
END $$;
"""


def get_db() -> psycopg.Connection:
    """Buka koneksi PostgreSQL ke Neon dan pastikan schema sudah ada."""
    global _schema_initialized
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True)
    if not _schema_initialized:
        with conn.cursor() as cur:
            cur.execute(_SCHEMA_SQL)
        _schema_initialized = True
    return conn


# ─────────────────────────────────────────────
# USER operations
# ─────────────────────────────────────────────

def upsert_user(
    user_id: int,
    username: str | None,
    full_name: str,
    role: str = "user"
) -> dict:
    """Buat atau update data user saat /start."""
    sql = """
        INSERT INTO users (id, username, full_name, role, last_active)
        VALUES (%s, %s, %s, %s, NOW())
        ON CONFLICT (id) DO UPDATE SET
            username = EXCLUDED.username,
            full_name = EXCLUDED.full_name,
            last_active = NOW()
        RETURNING *;
    """
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(sql, (user_id, username, full_name, role))
        row = cur.fetchone()
    return dict(row) if row else {}


def get_user(user_id: int) -> dict | None:
    """Ambil data user berdasarkan Telegram ID."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM users WHERE id = %s;", (user_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def set_user_role(user_id: int, role: str) -> bool:
    """Ubah role user ('admin' atau 'user')."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET role = %s WHERE id = %s RETURNING id;",
            (role, user_id),
        )
        return cur.fetchone() is not None


def ban_user(user_id: int, banned: bool = True) -> bool:
    """Ban atau unban user."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET is_banned = %s WHERE id = %s RETURNING id;",
            (banned, user_id),
        )
        return cur.fetchone() is not None


# ─────────────────────────────────────────────
# PHOTO operations
# ─────────────────────────────────────────────

def add_photo(
    title: str,
    gdrive_link: str | None = None,
    telegram_file_id: str | None = None,
    description: str | None = None,
    category: str = "umum",
    uploaded_by: int | None = None,
) -> dict:
    """Simpan foto baru ke database."""
    gdrive_file_id = None
    source_type = "telegram"
    if gdrive_link:
        gdrive_file_id = extract_gdrive_id(gdrive_link)
        source_type = "gdrive"

    sql = """
        INSERT INTO photos (
            title, description, category, gdrive_link,
            gdrive_file_id, telegram_file_id, source_type, uploaded_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING *;
    """
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            sql,
            (
                title,
                description,
                category,
                gdrive_link,
                gdrive_file_id,
                telegram_file_id,
                source_type,
                uploaded_by,
            ),
        )
        row = cur.fetchone()
    return dict(row) if row else {}


def search_photos(keyword: str = "", category: str | None = None) -> list[dict]:
    """Cari foto berdasarkan keyword atau kategori."""
    conditions = ["is_active = TRUE"]
    params: list = []

    if category:
        conditions.append("category = %s")
        params.append(category)
    if keyword:
        conditions.append("title ILIKE %s")
        params.append(f"%{keyword}%")

    where_clause = " AND ".join(conditions)
    sql = f"""
        SELECT * FROM photos
        WHERE {where_clause}
        ORDER BY created_at DESC
        LIMIT 20;
    """
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [dict(r) for r in rows]


def get_photo(photo_id: int) -> dict | None:
    """Ambil detail foto berdasarkan ID."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM photos WHERE id = %s;", (photo_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def delete_photo(photo_id: int) -> bool:
    """Nonaktifkan foto (soft delete)."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE photos SET is_active = FALSE WHERE id = %s RETURNING id;",
            (photo_id,),
        )
        return cur.fetchone() is not None


def list_categories() -> list[str]:
    """Daftar semua kategori yang tersedia."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT category FROM photos WHERE is_active = TRUE ORDER BY category;"
        )
        rows = cur.fetchall()
    return [row["category"] for row in rows if row.get("category")]


# ─────────────────────────────────────────────
# LOG operations
# ─────────────────────────────────────────────

def log_request(user_id: int, photo_id: int) -> None:
    """Catat log setiap kali user request foto."""
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO request_logs (user_id, photo_id) VALUES (%s, %s);",
            (user_id, photo_id),
        )


# ─────────────────────────────────────────────
# Helper
# ─────────────────────────────────────────────

def extract_gdrive_id(link: str) -> str | None:
    """
    Ekstrak file ID dari berbagai format link Google Drive.
    Contoh:
      https://drive.google.com/file/d/FILE_ID/view
      https://drive.google.com/open?id=FILE_ID
      https://drive.google.com/uc?id=FILE_ID
    """
    patterns = [
        r"/file/d/([a-zA-Z0-9_-]+)",
        r"[?&]id=([a-zA-Z0-9_-]+)",
        r"/folders/([a-zA-Z0-9_-]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, link)
        if match:
            return match.group(1)
    return None
