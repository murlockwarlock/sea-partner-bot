"""
База данных: модели SQLAlchemy

Структура:
  Admin          — администраторы бота (из БД, в дополнение к .env)
  Location       — локация (город): Нячанг, Дананг, Хошимин и т.д.
  Package        — пакет/подгруппа внутри локации
  Partner        — партнёр с датами начала/окончания рекламы
  ChannelPost    — ID поста в канале для каждого пакета
  MediaAttachment— медиа-файлы (фото/видео) привязанные к пакету
  EditHistory    — история всех изменений (кто, когда, что)
"""

from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, BigInteger, Date, DateTime,
    Boolean, ForeignKey, Text, UniqueConstraint, create_engine, JSON, event
)
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker
from config import DATABASE_URL


class Base(DeclarativeBase):
    pass


# ── Admin ─────────────────────────────────────────────────────

class Admin(Base):
    """Администраторы бота (управляются через бот, хранятся в БД)."""
    __tablename__ = "admins"

    id = Column(Integer, primary_key=True, autoincrement=True)
    telegram_id = Column(BigInteger, nullable=False, unique=True)
    username = Column(String(100), nullable=True)
    full_name = Column(String(200), nullable=True)
    added_by_id = Column(BigInteger, nullable=True)   # telegram_id того кто добавил
    added_at = Column(DateTime, default=datetime.utcnow)
    is_active = Column(Boolean, default=True)

    def __repr__(self):
        return f"<Admin {self.username or self.telegram_id}>"


# ── BotSetting ────────────────────────────────────────────────

class BotSetting(Base):
    """Настройки конкретного экземпляра бота."""
    __tablename__ = "bot_settings"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ── Location ──────────────────────────────────────────────────

class Location(Base):
    """Город / локация (Нячанг, Дананг, Хошимин...)"""
    __tablename__ = "locations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False, unique=True)
    emoji = Column(String(20), default="📍")
    # Шаблон поста (на уровне локации)
    header_text = Column(Text, default="")
    middle_text = Column(Text, default="")
    footer_text = Column(Text, default="")
    partner_line_template = Column(Text, nullable=True)
    notification_admin_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    packages = relationship("PackageLocation", back_populates="location",
                            cascade="all, delete-orphan",
                            order_by="PackageLocation.position")

    def __repr__(self):
        return f"<Location {self.name}>"


# ── Package ───────────────────────────────────────────────────

class Package(Base):
    """
    Подгруппа/пакет внутри локации.
    Один пакет = один пост в канале.
    """
    __tablename__ = "packages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_pg_id = Column(BigInteger, nullable=True, unique=True)
    name = Column(String(100), nullable=False)
    emoji = Column(String(20), default="🏠")
    position = Column(Integer, default=0)
    # Шаблон: поддерживает HTML (b, i, a, code, emoji entities)
    header_text = Column(Text, default="")
    footer_text = Column(Text, default="")
    notification_admin_id = Column(BigInteger, nullable=True)
    # Шаблон строки партнёра: {emoji}, {username}, {id}, {date}, {text}
    # Если NULL — используется "{emoji}{username}\nID {id} с {date} {text}"
    partner_line_template = Column(Text, nullable=True)
    auto_text = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    partners = relationship("Partner", back_populates="package",
                            cascade="all, delete-orphan", order_by="Partner.position")
    channel_posts = relationship("ChannelPost", back_populates="package",
                                 cascade="all, delete-orphan")
    media = relationship("MediaAttachment", back_populates="package",
                         cascade="all, delete-orphan", order_by="MediaAttachment.position")
    location_links = relationship("PackageLocation", back_populates="package",
                                  cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Package {self.name}>"


# ── PackageLocation (many-to-many) ────────────────────────────

class PackageLocation(Base):
    """
    Связь пакета с постом (локацией). Один пакет может быть в нескольких постах,
    позиция уникальна внутри поста.
    """
    __tablename__ = "package_locations"
    __table_args__ = (
        UniqueConstraint("package_id", "location_id", name="uq_package_locations_pkg_loc"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    package_id = Column(Integer, ForeignKey("packages.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id", ondelete="CASCADE"), nullable=False)
    position = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)

    package = relationship("Package", back_populates="location_links")
    location = relationship("Location", back_populates="packages")

    def __repr__(self):
        return f"<PackageLocation pkg={self.package_id} loc={self.location_id} pos={self.position}>"


# ── Partner ───────────────────────────────────────────────────

class Partner(Base):
    """
    Партнёр — запись в списке одного пакета.
    start_date  — дата начала рекламы (показывается в посте: 'с MM.YYYY')
    end_date    — дата окончания рекламы (НЕ показывается в посте)
    is_active   — False когда end_date < today → скрывается из поста
    """
    __tablename__ = "partners"

    id = Column(Integer, primary_key=True, autoincrement=True)
    package_id = Column(Integer, ForeignKey("packages.id"), nullable=False)

    username = Column(String(100), nullable=False)
    display_name = Column(String(200), nullable=True)
    telegram_id = Column(BigInteger, nullable=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    is_active = Column(Boolean, default=True)
    is_long_term = Column(Boolean, default=False)
    premium_emoji = Column(Text, default="")
    is_bold = Column(Boolean, default=False)
    custom_text = Column(Text, default="")
    position = Column(Integer, default=0)
    notes = Column(Text, default="")
    manual_start_date = Column(Boolean, default=False)
    manual_end_date = Column(Boolean, default=False)
    is_source_present = Column(Boolean, default=True)
    first_seen_date = Column(Date, nullable=True)
    is_hidden = Column(Boolean, default=False)
    manual_username = Column(Boolean, default=False)

    added_by_admin_id = Column(BigInteger, nullable=True)   # кто добавил
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    package = relationship("Package", back_populates="partners")

    def __repr__(self):
        return f"<Partner {self.username}>"


# ── ChannelPost ───────────────────────────────────────────────

class ChannelPost(Base):
    """Привязка пакета к посту в канале."""
    __tablename__ = "channel_posts"
    __table_args__ = (
        UniqueConstraint(
            "package_id", "channel_id", "message_id",
            name="uq_channel_posts_package_channel_message",
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    package_id = Column(Integer, ForeignKey("packages.id"), nullable=False)
    location_id = Column(Integer, ForeignKey("locations.id"), nullable=True)
    channel_id = Column(String(100), nullable=False)
    message_id = Column(BigInteger, nullable=False)
    # Если True — пост содержит медиа, редактируем caption; иначе text
    has_media = Column(Boolean, default=False)
    # JSON-список message_id для альбома (если медиа-группа)
    album_message_ids = Column(Text, nullable=True)
    # Явная группа и порядок сообщений-продолжений.
    continuation_group_id = Column(String(255), nullable=True)
    part_order = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    package = relationship("Package", back_populates="channel_posts")

    def __repr__(self):
        return f"<ChannelPost {self.channel_id}/{self.message_id}>"


# ── MediaAttachment ───────────────────────────────────────────

class MediaAttachment(Base):
    """
    Медиа-файл прикреплённый к пакету.
    При отправке поста userbot отправляет media_group из этих файлов,
    текст поста идёт как caption первого файла.
    """
    __tablename__ = "media_attachments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    package_id = Column(Integer, ForeignKey("packages.id"), nullable=False)
    file_id = Column(String(200), nullable=False)       # Telegram file_id
    file_type = Column(String(20), nullable=False)      # "photo" | "video" | "document"
    position = Column(Integer, default=0)
    added_by_admin_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    package = relationship("Package", back_populates="media")

    def __repr__(self):
        return f"<Media {self.file_type} pkg={self.package_id}>"


# ── EditHistory ───────────────────────────────────────────────

class EditHistory(Base):
    """
    Лог всех изменений: кто, когда, что сделал.
    entity_type: 'partner' | 'package' | 'location' | 'channel_post' | 'media' | 'admin'
    action: 'create' | 'update' | 'delete' | 'activate' | 'deactivate' | 'move'
    """
    __tablename__ = "edit_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    admin_id = Column(BigInteger, nullable=True)         # кто сделал (NULL = планировщик)
    admin_username = Column(String(100), nullable=True)
    entity_type = Column(String(50), nullable=False)
    entity_id = Column(Integer, nullable=True)
    entity_name = Column(String(200), nullable=True)     # человекочитаемое имя
    action = Column(String(50), nullable=False)
    old_value = Column(Text, nullable=True)              # JSON или строка
    new_value = Column(Text, nullable=True)
    package_id = Column(Integer, nullable=True)          # для фильтрации по пакету
    timestamp = Column(DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<EditHistory {self.action} {self.entity_type}#{self.entity_id}>"


# ── Engine & Session ──────────────────────────────────────────

engine = create_engine(
    DATABASE_URL, 
    echo=False,
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {}
)

if "sqlite" in DATABASE_URL:
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Account(Base):
    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_name = Column(String, unique=True, nullable=False)
    api_id = Column(Integer, nullable=False)
    api_hash = Column(String, nullable=False)
    phone = Column(String, nullable=False)
    session_string = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    added_at = Column(DateTime, default=datetime.utcnow)


def init_db():
    Base.metadata.create_all(engine)
    if "sqlite" in DATABASE_URL:
        with engine.begin() as conn:
            package_columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(packages)").fetchall()}
            if "source_pg_id" not in package_columns:
                conn.exec_driver_sql("ALTER TABLE packages ADD COLUMN source_pg_id BIGINT")
                conn.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_packages_source_pg_id ON packages(source_pg_id)")
            if "auto_text" not in package_columns:
                conn.exec_driver_sql("ALTER TABLE packages ADD COLUMN auto_text TEXT DEFAULT ''")
            partner_columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(partners)").fetchall()}
            if "display_name" not in partner_columns:
                conn.exec_driver_sql("ALTER TABLE partners ADD COLUMN display_name VARCHAR(200)")
            if "manual_start_date" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN manual_start_date BOOLEAN DEFAULT 0"
                )
            if "is_long_term" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN is_long_term BOOLEAN DEFAULT 0"
                )
                conn.exec_driver_sql(
                    "UPDATE partners SET is_long_term = "
                    "(date(start_date, '+6 months') <= date('now'))"
                )
            if "premium_emoji" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN premium_emoji TEXT DEFAULT ''"
                )
            if "is_bold" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN is_bold BOOLEAN DEFAULT 0"
                )
            if "custom_text" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN custom_text TEXT DEFAULT ''"
                )
            if "is_source_present" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN is_source_present BOOLEAN DEFAULT 1"
                )
            if "first_seen_date" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN first_seen_date DATE"
                )
            conn.exec_driver_sql(
                "UPDATE partners SET first_seen_date = start_date "
                "WHERE first_seen_date IS NULL"
            )
            if "is_hidden" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN is_hidden BOOLEAN DEFAULT 0"
                )
            if "manual_username" not in partner_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE partners ADD COLUMN manual_username BOOLEAN DEFAULT 0"
                )
            location_columns = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(locations)").fetchall()
            }
            if "middle_text" not in location_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE locations ADD COLUMN middle_text TEXT DEFAULT ''"
                )
            channel_post_columns = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(channel_posts)").fetchall()
            }
            if "location_id" not in channel_post_columns:
                conn.exec_driver_sql("ALTER TABLE channel_posts ADD COLUMN location_id INTEGER")
            if "continuation_group_id" not in channel_post_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE channel_posts ADD COLUMN continuation_group_id VARCHAR(255)"
                )
            if "part_order" not in channel_post_columns:
                conn.exec_driver_sql(
                    "ALTER TABLE channel_posts ADD COLUMN part_order INTEGER DEFAULT 0 NOT NULL"
                )
            conn.exec_driver_sql(
                "UPDATE channel_posts AS cp SET location_id = ("
                "SELECT pl.location_id FROM package_locations AS pl "
                "WHERE pl.package_id = cp.package_id "
                "AND NOT EXISTS ("
                "SELECT 1 FROM channel_posts AS other "
                "WHERE other.channel_id = cp.channel_id "
                "AND other.message_id = cp.message_id "
                "AND NOT EXISTS ("
                "SELECT 1 FROM package_locations AS same_loc "
                "WHERE same_loc.package_id = other.package_id "
                "AND same_loc.location_id = pl.location_id"
                ")"
                ") "
                "ORDER BY pl.position, pl.id LIMIT 1"
                ") WHERE location_id IS NULL"
            )
            conn.exec_driver_sql(
                "UPDATE channel_posts SET continuation_group_id = "
                "'loc:' || location_id || ':channel:' || channel_id "
                "WHERE continuation_group_id IS NULL AND location_id IS NOT NULL"
            )
            conn.exec_driver_sql(
                "UPDATE channel_posts AS cp SET part_order = ("
                "SELECT COUNT(DISTINCT older.message_id) FROM channel_posts AS older "
                "WHERE older.continuation_group_id = cp.continuation_group_id "
                "AND older.channel_id = cp.channel_id "
                "AND older.message_id < cp.message_id"
                ") WHERE cp.continuation_group_id IS NOT NULL"
            )
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS "
                "uq_channel_posts_package_channel_message "
                "ON channel_posts(package_id, channel_id, message_id)"
            )
            # Миграция: packages.location_id → package_locations (many-to-many).
            # Колонка location_id остаётся в таблице для совместимости с SQLAlchemy-метаданными,
            # но фактически игнорируется. Реальные связи теперь в package_locations.
            tables = {row[0] for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "package_locations" in tables:
                existing_links = conn.exec_driver_sql(
                    "SELECT COUNT(*) FROM package_locations").scalar() or 0
                if existing_links == 0 and "location_id" in package_columns:
                    conn.exec_driver_sql(
                        "INSERT INTO package_locations (package_id, location_id, position, created_at) "
                        "SELECT id, location_id, position, created_at FROM packages "
                        "WHERE location_id IS NOT NULL"
                    )


def get_session():
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
