import logging
from datetime import date
from sqlalchemy import create_engine, Column, BigInteger, String, Integer, Boolean, DateTime, text
from sqlalchemy.orm import declarative_base, sessionmaker
from config import PG_DATABASE_URL

logger = logging.getLogger(__name__)

# Mapping: keyword (lowercase) → location display name
LOCATION_KEYWORDS = {
    "нячанг": "Нячанг",
    "дананг": "Дананг",
    "фукуок": "Фукуок",
}

try:
    if not PG_DATABASE_URL:
        raise RuntimeError("PG_DATABASE_URL is not configured")
    pg_engine = create_engine(PG_DATABASE_URL, pool_pre_ping=True)
    SessionLocal_PG = sessionmaker(autocommit=False, autoflush=False, bind=pg_engine)
except Exception as e:
    logger.error(f"Failed to create PG engine: {e}")
    SessionLocal_PG = None

BasePG = declarative_base()

class OldPackage(BasePG):
    __tablename__ = "packages"
    id = Column(BigInteger, primary_key=True)
    name = Column(String)

class OldPartner(BasePG):
    __tablename__ = "partners"
    user_id = Column(BigInteger, primary_key=True)
    chat_id = Column(BigInteger, primary_key=True)
    package_id = Column(BigInteger, primary_key=True)
    username = Column(String)
    full_name = Column(String)
    activated_at = Column(DateTime(timezone=True))
    expires_at = Column(DateTime(timezone=True))

def _detect_city(pkg_name: str) -> str | None:
    """Detect city/location name from package name by keywords."""
    if not pkg_name:
        return None
    name_lower = pkg_name.lower()
    for keyword, city in LOCATION_KEYWORDS.items():
        if keyword in name_lower:
            return city
    return None


def _get_or_create_location(city_name: str, db_sqlite, loc_cache: dict) -> int:
    """Get or create a Location by name. Uses cache to avoid redundant DB queries."""
    if city_name in loc_cache:
        return loc_cache[city_name]
    from database.models import Location
    loc = db_sqlite.query(Location).filter_by(name=city_name).first()
    if not loc:
        loc = Location(name=city_name)
        db_sqlite.add(loc)
        db_sqlite.commit()
        db_sqlite.refresh(loc)
        logger.info(f"Created new location: {city_name}")
    loc_cache[city_name] = loc.id
    return loc.id


def fix_package_locations(db_sqlite) -> dict:
    """
    Связывает пакеты без привязки к постам, если в названии есть ключ города.
    Safe to run multiple times.
    """
    from database.models import Package, Location, PackageLocation
    from database.crud import attach_package_to_location
    loc_cache = {l.name: l.id for l in db_sqlite.query(Location).all()}
    linked_locations = {(p_id, l_id) for p_id, l_id in db_sqlite.query(
        PackageLocation.package_id, PackageLocation.location_id).all()}
    updated = 0
    for pkg in db_sqlite.query(Package).all():
        for loc_id in (loc_cache.values() or []):
            if (pkg.id, loc_id) in linked_locations:
                continue
        city = _detect_city(pkg.name)
        if city and city in loc_cache:
            attach_package_to_location(db_sqlite, pkg.id, loc_cache[city])
            updated += 1
            logger.info(f"Linked location '{city}' to package '{pkg.name}' (id={pkg.id})")
    db_sqlite.commit()
    return {"updated": updated}


def sync_partners_from_pg(db_sqlite) -> dict:
    if not SessionLocal_PG:
        return {"error": "Нет подключения к PostgreSQL"}
        
    db_pg = SessionLocal_PG()

    from database.models import Package, Partner, Location
    from database.crud import (
        create_partner, is_partner_active_for_dates, is_placeholder_username,
    )

    try:
        old_packages = db_pg.query(OldPackage).all()
        old_partners = db_pg.query(OldPartner).all()

        # Location cache (name → id) for get_or_create
        loc_cache = {l.name: l.id for l in db_sqlite.query(Location).all()}

        # Получаем текущие пакеты и партнеров из SQLite
        sqlite_packages = db_sqlite.query(Package).all()
        sqlite_partners = db_sqlite.query(Partner).all()

        # Создаем словарь существующих пакетов по имени
        existing_pkgs = {p.name: p.id for p in sqlite_packages if not p.source_pg_id}
        existing_pkgs_by_source_id = {
            p.source_pg_id: p.id for p in sqlite_packages if getattr(p, "source_pg_id", None)
        }

        # Дедупликация по паре (package_id, ключ партнёра) — один человек может быть в нескольких пакетах
        existing_pair_keys = set()
        for p in sqlite_partners:
            if p.telegram_id:
                existing_pair_keys.add((p.package_id, f"id_{p.telegram_id}"))
            if p.username:
                existing_pair_keys.add((p.package_id, f"un_{p.username.lower()}"))

        added_count = 0
        pkgs_map = {}  # old_id -> new_id

        # Создаем пакеты, если их нет
        for opkg in old_packages:
            if opkg.id in existing_pkgs_by_source_id:
                pkgs_map[opkg.id] = existing_pkgs_by_source_id[opkg.id]
                pkg = db_sqlite.query(Package).filter(Package.id == existing_pkgs_by_source_id[opkg.id]).first()
                if pkg and opkg.name and pkg.name != opkg.name:
                    pkg.name = opkg.name
            elif opkg.name in existing_pkgs:
                pkgs_map[opkg.id] = existing_pkgs[opkg.name]
                pkg = db_sqlite.query(Package).filter(Package.id == existing_pkgs[opkg.name]).first()
                if pkg and not pkg.source_pg_id:
                    pkg.source_pg_id = opkg.id
            else:
                # Новый пакет — создаём без привязки, добавляется к постам вручную
                new_pkg = Package(name=opkg.name, source_pg_id=opkg.id)
                db_sqlite.add(new_pkg)
                db_sqlite.commit()
                db_sqlite.refresh(new_pkg)
                pkgs_map[opkg.id] = new_pkg.id
                existing_pkgs[opkg.name] = new_pkg.id
                
        # Дедупликация дублей в PG:
        # - start_date = самое раннее activated_at (начало партнёрства)
        # - end_date = самое позднее expires_at (актуальное продление)
        best_pg: dict = {}  # (user_id, pg_package_id) -> агрегированная запись OldPartner
        for op in old_partners:
            if op.package_id not in pkgs_map:
                continue
            key = (op.user_id, op.package_id)
            if key not in best_pg:
                best_pg[key] = op
            else:
                prev = best_pg[key]
                if op.activated_at and (not prev.activated_at or op.activated_at < prev.activated_at):
                    prev.activated_at = op.activated_at
                if op.expires_at and (not prev.expires_at or op.expires_at > prev.expires_at):
                    prev.expires_at = op.expires_at
                if op.username:
                    prev.username = op.username
                if op.full_name:
                    prev.full_name = op.full_name

        # Единая дата начала сотрудничества сохраняется за Telegram ID
        # независимо от пакета. Уже известная локальная дата приоритетнее PG.
        first_seen_by_uid: dict[int, date] = {}
        locally_known_uids: set[int] = set()
        for partner in sqlite_partners:
            if not partner.telegram_id:
                continue
            known = partner.first_seen_date or partner.start_date
            if not known:
                continue
            current = first_seen_by_uid.get(partner.telegram_id)
            if current is None or known < current:
                first_seen_by_uid[partner.telegram_id] = known
            locally_known_uids.add(partner.telegram_id)
        for (pg_uid, _pg_pkg_id), op in best_pg.items():
            if pg_uid in locally_known_uids or not op.activated_at:
                continue
            started = op.activated_at.date()
            current = first_seen_by_uid.get(pg_uid)
            if current is None or started < current:
                first_seen_by_uid[pg_uid] = started

        # Индекс существующих партнёров SQLite для быстрого поиска при обновлении
        # key: (package_id, telegram_id) -> Partner
        existing_by_tid: dict = {}
        existing_by_un: dict = {}
        for p in sqlite_partners:
            if p.telegram_id:
                existing_by_tid[(p.package_id, p.telegram_id)] = p
            if p.username:
                existing_by_un[(p.package_id, p.username.lower())] = p

        added_count = 0
        updated_count = 0
        deleted_count = 0
        affected_package_ids: set[int] = set()
        pg_partner_pairs: set[tuple[int, int]] = set()

        # Импортируем / обновляем партнеров
        for (pg_uid, pg_pkg_id), op in best_pg.items():
            new_pkg_id = pkgs_map[pg_pkg_id]
            pg_partner_pairs.add((new_pkg_id, pg_uid))

            start = first_seen_by_uid.get(pg_uid)
            if start is None and op.activated_at:
                start = op.activated_at.date()
            end = op.expires_at.date() if op.expires_at else None
            if not start or not end:
                continue

            display_name = (op.full_name or "").strip() or None
            uname = op.username or str(op.user_id)
            if op.username and not uname.startswith("@") and not uname.isdigit():
                uname = f"@{uname}"

            # Ищем уже существующего партнёра в SQLite (по telegram_id или username)
            existing = None
            if op.user_id:
                existing = existing_by_tid.get((new_pkg_id, op.user_id))
            if not existing and op.username:
                existing = existing_by_un.get((new_pkg_id, op.username.lower()))

            if existing:
                changed = False
                # Обновляем даты из PG, если они изменились.
                if not existing.is_source_present:
                    existing.is_source_present = True
                    changed = True
                expected_username = uname
                if existing.username != expected_username and not existing.manual_username:
                    existing.username = expected_username
                    changed = True
                elif existing.username != expected_username and existing.manual_username:
                    pg_has_real = expected_username.startswith("@") and not expected_username.lstrip("@").isdigit()
                    if pg_has_real and is_placeholder_username(existing.username, existing.telegram_id):
                        existing.username = expected_username
                        existing.manual_username = False
                        changed = True
                if getattr(existing, "display_name", None) != display_name:
                    existing.display_name = display_name
                    changed = True
                if existing.start_date != start and not getattr(existing, "manual_start_date", False):
                    existing.start_date = start
                    changed = True
                if existing.end_date != end:
                    existing.end_date = end
                    changed = True
                expected_active = is_partner_active_for_dates(db_sqlite, start, end)
                if existing.is_active != expected_active:
                    existing.is_active = expected_active
                    changed = True
                if existing.first_seen_date != start and not existing.manual_start_date:
                    existing.first_seen_date = start
                    changed = True
                if changed:
                    updated_count += 1
                    affected_package_ids.add(new_pkg_id)
            else:
                # Новый партнёр — добавляем
                if (new_pkg_id, f"id_{op.user_id}") in existing_pair_keys:
                    continue
                if op.username and (new_pkg_id, f"un_{op.username.lower()}") in existing_pair_keys:
                    continue

                create_partner(
                    db=db_sqlite,
                    package_id=new_pkg_id,
                    username=uname,
                    display_name=display_name,
                    start_date=start,
                    end_date=end,
                    telegram_id=op.user_id,
                    admin_id=1,
                    admin_username="SystemSync"
                )
                affected_package_ids.add(new_pkg_id)

                if op.user_id:
                    existing_pair_keys.add((new_pkg_id, f"id_{op.user_id}"))
                if op.username:
                    existing_pair_keys.add((new_pkg_id, f"un_{uname.lower()}"))

                added_count += 1

        # PostgreSQL — источник истины для импортных связей партнёр-пакет.
        # Исчезнувшие связи архивируем, сохраняя позицию на случай возврата.
        # Ручные записи не архивируем.
        synced_package_ids = set(pkgs_map.values())
        for partner in sqlite_partners:
            if partner.package_id not in synced_package_ids:
                continue
            if partner.added_by_admin_id != 1 or not partner.telegram_id:
                continue
            if (partner.package_id, partner.telegram_id) in pg_partner_pairs:
                continue
            if not partner.is_source_present:
                continue
            affected_package_ids.add(partner.package_id)
            partner.is_source_present = False
            partner.is_active = False
            deleted_count += 1

        from database.crud import reconcile_partner_groups
        group_changes = reconcile_partner_groups(db_sqlite)
        affected_package_ids.update(p.package_id for p in group_changes)
        db_sqlite.commit()

        return {
            "added": added_count,
            "updated": updated_count,
            "deleted": deleted_count,
            "posts_added": 0,
            "locations_fixed": 0,
            "affected_package_ids": sorted(affected_package_ids),
            "error": None,
        }
    except Exception as e:
        logger.exception("PG Sync error")
        return {"error": str(e)}
    finally:
        db_pg.close()
