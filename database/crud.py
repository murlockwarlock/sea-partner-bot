"""CRUD операции с базой данных + автоматическое логирование в EditHistory."""

import json
import re
import calendar
from datetime import date, datetime
from typing import Optional
from sqlalchemy import or_, and_
from sqlalchemy.orm import Session, aliased
from database.models import (
    Admin, Location, Package, PackageLocation, Partner,
    ChannelPost, MediaAttachment, EditHistory, Account, BotSetting
)


# ── EditHistory (логирование) ─────────────────────────────────

def log(db: Session, *, admin_id: Optional[int] = None, admin_username: Optional[str] = None,
        entity_type: str, entity_id: Optional[int] = None, entity_name: Optional[str] = None,
        action: str, old_value=None, new_value=None, package_id: Optional[int] = None):
    entry = EditHistory(
        admin_id=admin_id,
        admin_username=admin_username,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        action=action,
        old_value=json.dumps(old_value, ensure_ascii=False, default=str) if old_value is not None else None,
        new_value=json.dumps(new_value, ensure_ascii=False, default=str) if new_value is not None else None,
        package_id=package_id,
    )
    db.add(entry)


def get_history(db: Session, package_id: Optional[int] = None,
                admin_id: Optional[int] = None,
                entity_type: Optional[str] = None,
                limit: int = 50, offset: int = 0) -> list[EditHistory]:
    q = db.query(EditHistory)
    if package_id is not None:
        q = q.filter(EditHistory.package_id == package_id)
    if admin_id is not None:
        q = q.filter(EditHistory.admin_id == admin_id)
    if entity_type is not None:
        q = q.filter(EditHistory.entity_type == entity_type)
    return q.order_by(EditHistory.timestamp.desc()).offset(offset).limit(limit).all()


def get_history_count(db: Session, package_id: Optional[int] = None) -> int:
    q = db.query(EditHistory)
    if package_id is not None:
        q = q.filter(EditHistory.package_id == package_id)
    return q.count()


# ── Admins ────────────────────────────────────────────────────

def get_admins(db: Session) -> list[Admin]:
    return db.query(Admin).filter(Admin.is_active == True).order_by(Admin.added_at).all()


def get_admin_by_tg_id(db: Session, telegram_id: int) -> Optional[Admin]:
    return db.query(Admin).filter(Admin.telegram_id == telegram_id).first()


def get_admin_by_username(db: Session, username: str) -> Optional[Admin]:
    username = username.lstrip("@").lower()
    return db.query(Admin).filter(
        Admin.username.ilike(username)
    ).first()


def add_admin(db: Session, telegram_id: int, username: Optional[str] = None,
              full_name: Optional[str] = None, added_by_id: Optional[int] = None) -> Admin:
    existing = get_admin_by_tg_id(db, telegram_id)
    if existing:
        existing.is_active = True
        existing.username = username or existing.username
        existing.full_name = full_name or existing.full_name
        return existing
    admin = Admin(
        telegram_id=telegram_id,
        username=username,
        full_name=full_name,
        added_by_id=added_by_id,
    )
    db.add(admin)
    db.flush()
    log(db, admin_id=added_by_id, entity_type="admin", entity_id=telegram_id,
        entity_name=username or str(telegram_id), action="create",
        new_value={"telegram_id": telegram_id, "username": username})
    return admin


def remove_admin(db: Session, telegram_id: int, removed_by_id: Optional[int] = None) -> bool:
    admin = get_admin_by_tg_id(db, telegram_id)
    if admin:
        admin.is_active = False
        log(db, admin_id=removed_by_id, entity_type="admin", entity_id=telegram_id,
            entity_name=admin.username or str(telegram_id), action="delete")
        return True
    return False


def is_admin_in_db(db: Session, telegram_id: int) -> bool:
    admin = get_admin_by_tg_id(db, telegram_id)
    return admin is not None and admin.is_active


# ── Bot settings ──────────────────────────────────────────────

def get_setting(db: Session, key: str) -> Optional[str]:
    setting = db.query(BotSetting).filter(BotSetting.key == key).first()
    return setting.value if setting else None


def set_setting(db: Session, key: str, value: str) -> BotSetting:
    setting = db.query(BotSetting).filter(BotSetting.key == key).first()
    if setting:
        setting.value = value
    else:
        setting = BotSetting(key=key, value=value)
        db.add(setting)
    db.flush()
    return setting


# ── Locations ─────────────────────────────────────────────────

def get_locations(db: Session) -> list[Location]:
    return db.query(Location).order_by(Location.id).all()


def get_location(db: Session, location_id: int) -> Optional[Location]:
    return db.query(Location).filter(Location.id == location_id).first()


def get_location_by_name(db: Session, name: str) -> Optional[Location]:
    return db.query(Location).filter(Location.name == name).first()


def create_location(db: Session, name: str, emoji: str = "📍",
                    admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> Location:
    loc = Location(name=name, emoji=emoji)
    db.add(loc)
    db.flush()
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="location", entity_id=loc.id, entity_name=name,
        action="create", new_value={"name": name, "emoji": emoji})
    return loc


def delete_location(db: Session, location_id: int,
                    admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> bool:
    loc = get_location(db, location_id)
    if loc:
        db.query(ChannelPost).filter(ChannelPost.location_id == location_id).delete()
        db.query(PackageLocation).filter(PackageLocation.location_id == location_id).delete()
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="location", entity_id=loc.id, entity_name=loc.name, action="delete")
        db.delete(loc)
        return True
    return False


# ── Packages ──────────────────────────────────────────────────

def get_packages(db: Session, location_id: int) -> list[Package]:
    """Пакеты, привязанные к посту (локации), упорядочены по позиции в посте."""
    return (db.query(Package)
            .join(PackageLocation, PackageLocation.package_id == Package.id)
            .filter(PackageLocation.location_id == location_id)
            .order_by(PackageLocation.position)
            .all())


def get_package_location_ids(db: Session, package_id: int) -> list[int]:
    return [row[0] for row in db.query(PackageLocation.location_id)
            .filter(PackageLocation.package_id == package_id)
            .order_by(PackageLocation.position).all()]


def get_package_location(db: Session, package_id: int, location_id: int) -> Optional[PackageLocation]:
    return (db.query(PackageLocation)
            .filter(PackageLocation.package_id == package_id,
                    PackageLocation.location_id == location_id)
            .first())


def get_package_primary_location(db: Session, package_id: int) -> Optional["Location"]:
    """Возвращает первую (по position) локацию, к которой привязан пакет.
    Используется там, где раньше был `package.location` (1-to-1) и нужно
    одно каноничное значение — шаблон, notification_admin_id, и т.п.
    """
    row = (db.query(PackageLocation.location_id)
           .filter(PackageLocation.package_id == package_id)
           .order_by(PackageLocation.position, PackageLocation.id)
           .first())
    if not row:
        return None
    return db.query(Location).filter(Location.id == row[0]).first()


def get_package_notification_admin_ids(db: Session, package_id: int) -> list[int]:
    """Возвращает получателей уведомлений об истечении по привязанному пакету.

    Пакет без привязки к посту никому не отправляется. Для привязанного пакета
    объединяются получатели постов и самого пакета с дедупликацией.
    """
    rows = (db.query(Location.notification_admin_id)
           .join(PackageLocation, PackageLocation.location_id == Location.id)
           .filter(PackageLocation.package_id == package_id)
           .order_by(PackageLocation.position, PackageLocation.id)
           .all())
    if not rows:
        return []
    admin_ids: list[int] = []
    for (admin_id,) in rows:
        if admin_id and admin_id not in admin_ids:
            admin_ids.append(admin_id)
    pkg = db.query(Package).filter(Package.id == package_id).first()
    if pkg and pkg.notification_admin_id and pkg.notification_admin_id not in admin_ids:
        admin_ids.append(pkg.notification_admin_id)
    return admin_ids


def get_packages_not_in_location(db: Session, location_id: int) -> list[Package]:
    """Пакеты, которые ещё не привязаны к данному посту."""
    linked_ids = [row[0] for row in db.query(PackageLocation.package_id)
                  .filter(PackageLocation.location_id == location_id).all()]
    q = db.query(Package)
    if linked_ids:
        q = q.filter(~Package.id.in_(linked_ids))
    return q.order_by(Package.name).all()


def get_packages_no_location(db: Session) -> list[Package]:
    """Пакеты, не привязанные ни к одному посту."""
    linked_ids = [row[0] for row in db.query(PackageLocation.package_id).distinct().all()]
    q = db.query(Package)
    if linked_ids:
        q = q.filter(~Package.id.in_(linked_ids))
    return q.order_by(Package.name).all()


def sync_package_posts_for_location(db: Session, package_id: int, location_id: int) -> list[ChannelPost]:
    """Создаёт недостающие привязки пакета к Telegram-постам локации."""
    location_posts = (
        db.query(ChannelPost)
        .filter(ChannelPost.location_id == location_id)
        .order_by(ChannelPost.id)
        .all()
    )
    created: list[ChannelPost] = []
    seen_posts: set[tuple[str, int]] = set()
    for post in location_posts:
        key = (post.channel_id, post.message_id)
        if key in seen_posts:
            continue
        seen_posts.add(key)
        existing = (
            db.query(ChannelPost)
            .filter(
                ChannelPost.package_id == package_id,
                ChannelPost.channel_id == post.channel_id,
                ChannelPost.message_id == post.message_id,
            )
            .first()
        )
        if existing:
            if existing.location_id is None:
                existing.location_id = location_id
            continue
        cp = ChannelPost(
            package_id=package_id,
            location_id=location_id,
            channel_id=post.channel_id,
            message_id=post.message_id,
            has_media=post.has_media,
            album_message_ids=post.album_message_ids,
            continuation_group_id=post.continuation_group_id,
            part_order=post.part_order,
        )
        db.add(cp)
        db.flush()
        created.append(cp)
    return created


def remove_package_posts_for_location(db: Session, package_id: int, location_id: int) -> int:
    """Удаляет привязки пакета к Telegram-постам конкретной локации."""
    return (db.query(ChannelPost)
            .filter(ChannelPost.package_id == package_id,
                    ChannelPost.location_id == location_id)
            .delete(synchronize_session=False))


def append_package_partners_to_location_end(
        db: Session, package_id: int, location_id: int) -> None:
    """Ставит партнёров нового пакета в конец соответствующих групп локации."""
    other_package_ids = [
        row[0] for row in db.query(PackageLocation.package_id)
        .filter(PackageLocation.location_id == location_id,
                PackageLocation.package_id != package_id)
        .all()
    ]
    package_partners = (
        db.query(Partner)
        .filter(Partner.package_id == package_id,
                Partner.is_source_present == True)
        .order_by(Partner.is_long_term.desc(), Partner.position, Partner.id)
        .all()
    )
    for is_long_term in (True, False):
        max_position = -1
        if other_package_ids:
            row = (
                db.query(Partner.position)
                .filter(Partner.package_id.in_(other_package_ids),
                        Partner.is_source_present == True,
                        Partner.is_long_term == is_long_term)
                .order_by(Partner.position.desc())
                .first()
            )
            if row:
                max_position = row[0]
        group = [p for p in package_partners if p.is_long_term == is_long_term]
        for offset, partner in enumerate(group, 1):
            partner.position = max_position + offset


def attach_package_to_location(db: Session, package_id: int, location_id: int,
                               position: Optional[int] = None,
                               admin_id: Optional[int] = None,
                               admin_username: Optional[str] = None) -> Optional[PackageLocation]:
    """Привязывает пакет к посту. Если уже привязан — не делает ничего (идемпотентно)."""
    existing = get_package_location(db, package_id, location_id)
    if existing:
        sync_package_posts_for_location(db, package_id, location_id)
        return existing
    if position is None:
        last = (db.query(PackageLocation)
                .filter(PackageLocation.location_id == location_id)
                .order_by(PackageLocation.position.desc())
                .first())
        position = (last.position + 1) if last else 0
    link = PackageLocation(package_id=package_id, location_id=location_id, position=position)
    db.add(link)
    db.flush()
    pkg = get_package(db, package_id)
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="package", entity_id=package_id,
        entity_name=pkg.name if pkg else f"#{package_id}", action="link",
        new_value={"location_id": location_id, "position": position},
        package_id=package_id)
    append_package_partners_to_location_end(db, package_id, location_id)
    sync_package_posts_for_location(db, package_id, location_id)
    return link


def detach_package_from_location(db: Session, package_id: int, location_id: int,
                                 admin_id: Optional[int] = None,
                                 admin_username: Optional[str] = None) -> bool:
    link = get_package_location(db, package_id, location_id)
    if not link:
        return False
    db.delete(link)
    db.flush()
    remove_package_posts_for_location(db, package_id, location_id)
    # Сдвигаем позиции оставшихся пакетов в посте, чтобы не было дыр
    remaining = (db.query(PackageLocation)
                 .filter(PackageLocation.location_id == location_id)
                 .order_by(PackageLocation.position).all())
    for i, item in enumerate(remaining):
        item.position = i
    pkg = get_package(db, package_id)
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="package", entity_id=package_id,
        entity_name=pkg.name if pkg else f"#{package_id}", action="unlink",
        old_value={"location_id": location_id}, package_id=package_id)
    return True


def get_package(db: Session, package_id: int) -> Optional[Package]:
    return db.query(Package).filter(Package.id == package_id).first()


def get_package_by_public_id(db: Session, package_id: int) -> Optional[Package]:
    return (db.query(Package)
            .filter(or_(Package.id == package_id, Package.source_pg_id == package_id))
            .first())


def get_package_by_source_pg_id(db: Session, source_pg_id: int) -> Optional[Package]:
    return db.query(Package).filter(Package.source_pg_id == source_pg_id).first()


def create_package(db: Session, location_id: Optional[int] = None, name: str = "",
                   emoji: str = "🏠", header: str = "", footer: str = "",
                   source_pg_id: Optional[int] = None,
                   admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> Package:
    pkg = Package(name=name, emoji=emoji,
                  header_text=header, footer_text=footer,
                  source_pg_id=source_pg_id)
    db.add(pkg)
    db.flush()
    if location_id is not None:
        attach_package_to_location(db, pkg.id, location_id, admin_id=admin_id, admin_username=admin_username)
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="package", entity_id=pkg.id, entity_name=name,
        action="create", new_value={"name": name, "location_id": location_id, "source_pg_id": source_pg_id})
    return pkg


def update_package_template(db: Session, package_id: int,
                             header: str = None, footer: str = None,
                             partner_line_template: str = None,
                             admin_id: Optional[int] = None,
                             admin_username: Optional[str] = None) -> Optional[Package]:
    pkg = get_package(db, package_id)
    if pkg:
        old = {"header": pkg.header_text, "footer": pkg.footer_text,
               "partner_line_template": pkg.partner_line_template}
        if header is not None:
            pkg.header_text = header
        if footer is not None:
            pkg.footer_text = footer
        if partner_line_template is not None:
            pkg.partner_line_template = partner_line_template
        new = {"header": pkg.header_text, "footer": pkg.footer_text,
               "partner_line_template": pkg.partner_line_template}
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="package", entity_id=pkg.id, entity_name=pkg.name,
            action="update", old_value=old, new_value=new, package_id=pkg.id)
    return pkg


def delete_package(db: Session, package_id: int,
                   admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> bool:
    pkg = get_package(db, package_id)
    if pkg:
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="package", entity_id=pkg.id, entity_name=pkg.name, action="delete")
        db.delete(pkg)
        return True
    return False


# ── Partners ──────────────────────────────────────────────────

def get_partners(db: Session, package_id: int, only_active: bool = False,
                 include_hidden: bool = False) -> list[Partner]:
    q = db.query(Partner).filter(
        Partner.package_id == package_id,
        Partner.is_source_present == True,
    )
    if only_active:
        q = q.filter(Partner.is_active == True)
    if not include_hidden:
        q = q.filter(Partner.is_hidden == False)
    return q.order_by(Partner.position).all()


def get_verified_months(db: Session) -> int:
    val = get_setting(db, "verified_months")
    if val and val.isdigit():
        return max(1, int(val))
    return 6


def partnership_maturity_date(start_date: date, months: int = 6) -> date:
    month_index = start_date.month - 1 + months
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def is_long_term_partner(start_date: date, today: Optional[date] = None,
                         months: int = 6) -> bool:
    return partnership_maturity_date(start_date, months) <= (today or date.today())


def is_partner_active_for_dates(db: Session, start_date: date, end_date: date,
                                today: Optional[date] = None) -> bool:
    today = today or date.today()
    if end_date >= today:
        return True

    months = get_verified_months(db)
    if not is_long_term_partner(start_date, today=today, months=months):
        return False

    removal_days = get_setting(db, "verified_removal_days")
    removal_days = int(removal_days) if removal_days and removal_days.isdigit() else 0
    return removal_days > 0 and (today - end_date).days < removal_days


def _next_group_position(db: Session, package_id: int, is_long_term: bool,
                         exclude_partner_id: Optional[int] = None) -> int:
    location_ids = get_package_location_ids(db, package_id)
    package_ids = [package_id]
    if location_ids:
        package_ids = [
            row[0] for row in db.query(PackageLocation.package_id)
            .filter(PackageLocation.location_id.in_(location_ids))
            .distinct()
            .all()
        ]
    query = db.query(Partner).filter(
        Partner.package_id.in_(package_ids),
        Partner.is_long_term == is_long_term,
        Partner.is_source_present == True,
    )
    if exclude_partner_id is not None:
        query = query.filter(Partner.id != exclude_partner_id)
    last = query.order_by(Partner.position.desc()).first()
    return (last.position + 1) if last else 0


def reconcile_partner_groups(db: Session) -> list[Partner]:
    months = get_verified_months(db)
    changed = []
    for partner in db.query(Partner).filter(Partner.is_source_present == True).all():
        expected = is_long_term_partner(partner.start_date, months=months)
        if partner.is_long_term == expected:
            continue
        partner.position = _next_group_position(
            db, partner.package_id, expected, exclude_partner_id=partner.id
        )
        partner.is_long_term = expected
        changed.append(partner)
    return changed


def get_partner(db: Session, partner_id: int) -> Optional[Partner]:
    return db.query(Partner).filter(Partner.id == partner_id).first()


def get_expired_partners(db: Session) -> list[Partner]:
    today = date.today()
    return (db.query(Partner)
            .filter(Partner.is_source_present == True,
                    Partner.is_active == True, Partner.end_date < today)
            .all())


def get_partners_expiring_today(db: Session) -> list[Partner]:
    """Партнёры с end_date == сегодня (ещё активные — для утреннего предупреждения)."""
    today = date.today()
    return (db.query(Partner)
            .filter(Partner.is_source_present == True,
                    Partner.is_active == True, Partner.end_date == today)
            .all())


def get_reactivatable_partners(db: Session) -> list[Partner]:
    today = date.today()
    return (db.query(Partner)
            .filter(Partner.is_source_present == True,
                    Partner.is_active == False, Partner.end_date >= today)
            .all())


def get_overdue_verified_partners(db: Session) -> list[Partner]:
    """Проверенные партнёры с end_date < today, у которых прошло >= verified_removal_days."""
    today = date.today()
    months = get_verified_months(db)
    removal_days = get_setting(db, "verified_removal_days")
    removal_days = int(removal_days) if removal_days and removal_days.isdigit() else 0

    partners = (db.query(Partner)
                .filter(Partner.is_source_present == True,
                        Partner.is_active == True,
                        Partner.end_date < today)
                .all())
    return [
        p for p in partners
        if is_long_term_partner(p.start_date, months=months)
        and (today - p.end_date).days >= removal_days
    ]


def get_partners_in_location(db: Session, location_id: int) -> list[Partner]:
    """Партнёры по всем пакетам, привязанным к данному посту (локации)."""
    package_ids = [row[0] for row in db.query(PackageLocation.package_id)
                   .filter(PackageLocation.location_id == location_id).all()]
    if not package_ids:
        return []
    return (db.query(Partner)
            .filter(Partner.package_id.in_(package_ids),
                    Partner.is_source_present == True)
            .order_by(Partner.position)
            .all())


def get_partner_location_id(db: Session, partner: Partner) -> Optional[int]:
    """Первый пост, в котором находится партнёр (через его пакет)."""
    row = (db.query(PackageLocation.location_id)
           .filter(PackageLocation.package_id == partner.package_id)
           .order_by(PackageLocation.position)
           .first())
    return row[0] if row else None


def find_partner_global(db: Session, telegram_id: Optional[int] = None,
                       username: Optional[str] = None) -> Optional[Partner]:
    """Ищет партнёра глобально по всем пакетам (по telegram_id или username)."""
    if telegram_id:
        p = db.query(Partner).filter(Partner.telegram_id == telegram_id).first()
        if p:
            return p
    if username:
        uname = username.lower().lstrip("@")
        p = db.query(Partner).filter(
            Partner.username.ilike(f"@{uname}")
        ).first()
        if p:
            return p
        p = db.query(Partner).filter(
            Partner.username.ilike(uname)
        ).first()
        if p:
            return p
    return None


def get_partner_first_seen_date(db: Session, telegram_id: Optional[int] = None,
                                username: Optional[str] = None) -> Optional[date]:
    """Каноническая дата начала сотрудничества партнёра во всех пакетах."""
    q = db.query(Partner)
    if telegram_id:
        q = q.filter(Partner.telegram_id == telegram_id)
    elif username:
        uname = username.lower().lstrip("@")
        q = q.filter(or_(
            Partner.username.ilike(f"@{uname}"),
            Partner.username.ilike(uname),
        ))
    else:
        return None
    dates = [
        partner.first_seen_date or partner.start_date
        for partner in q.all()
        if partner.first_seen_date or partner.start_date
    ]
    return min(dates) if dates else None


def is_placeholder_username(username: Optional[str], telegram_id: Optional[int] = None) -> bool:
    if not username:
        return True
    raw = username.strip().lstrip("@")
    if not raw:
        return True
    return raw.isdigit() or (telegram_id is not None and raw == str(telegram_id))


def get_partner_carryover(db: Session, telegram_id: Optional[int] = None,
                          username: Optional[str] = None) -> dict:
    """Данные партнёра, которые должны переживать перенос между пакетами."""
    q = db.query(Partner)
    if telegram_id:
        q = q.filter(Partner.telegram_id == telegram_id)
    elif username:
        uname = username.lower().lstrip("@")
        q = q.filter(or_(
            Partner.username.ilike(f"@{uname}"),
            Partner.username.ilike(uname),
        ))
    else:
        return {}

    partners = q.all()
    if not partners:
        return {}

    dates = [
        partner.first_seen_date or partner.start_date
        for partner in partners
        if partner.first_seen_date or partner.start_date
    ]
    result = {"first_seen_date": min(dates) if dates else None}

    manual = [
        partner for partner in partners
        if partner.manual_username
        and not is_placeholder_username(partner.username, partner.telegram_id)
    ]
    if manual:
        chosen = sorted(manual, key=lambda p: (p.updated_at or p.created_at or datetime.min, p.id), reverse=True)[0]
        result["username"] = chosen.username
        result["manual_username"] = True

    positioned = sorted(
        partners,
        key=lambda p: (
            not bool(p.is_source_present),
            p.updated_at or p.created_at or datetime.min,
            p.id,
        ),
        reverse=True,
    )
    if positioned:
        result["position"] = positioned[0].position

    return result


def create_partner(db: Session, package_id: int, username: str,
                   telegram_id: Optional[int], start_date: date, end_date: date,
                   display_name: Optional[str] = None, notes: str = "", admin_id: Optional[int] = None,
                   admin_username: Optional[str] = None) -> Partner:
    carryover = get_partner_carryover(db, telegram_id=telegram_id, username=username)
    first_seen = carryover.get("first_seen_date") or start_date
    start_date = first_seen
    months = get_verified_months(db)
    long_term = is_long_term_partner(start_date, months=months)
    pos = carryover.get("position")
    if pos is None:
        pos = _next_group_position(db, package_id, long_term)
    is_active = is_partner_active_for_dates(db, start_date, end_date)

    if carryover.get("manual_username") and carryover.get("username"):
        username = carryover["username"]
        is_manual_un = True
    else:
        is_manual_un = not (username.startswith("@") and not username.lstrip("@").isdigit())

    partner = Partner(
        package_id=package_id, username=username, display_name=display_name, telegram_id=telegram_id,
        start_date=start_date, end_date=end_date, is_active=is_active,
        is_long_term=long_term, position=pos, notes=notes, added_by_admin_id=admin_id,
        first_seen_date=first_seen, manual_username=is_manual_un,
    )
    db.add(partner)
    db.flush()
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="partner", entity_id=partner.id, entity_name=username,
        action="create",
        new_value={"username": username, "display_name": display_name, "start": str(start_date), "end": str(end_date)},
        package_id=package_id)
    return partner


def update_partner_end_date(db: Session, partner_id: int, new_end_date: date,
                             admin_id: Optional[int] = None,
                             admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if partner:
        old_date = str(partner.end_date)
        old_active = partner.is_active
        partner.end_date = new_end_date
        partner.manual_end_date = True
        partner.updated_at = datetime.utcnow()
        if new_end_date >= date.today():
            partner.is_active = True
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="partner", entity_id=partner.id, entity_name=partner.username,
            action="update",
            old_value={"end_date": old_date, "is_active": old_active},
            new_value={"end_date": str(new_end_date), "is_active": partner.is_active},
            package_id=partner.package_id)
    return partner


def update_partner_start_date(db: Session, partner_id: int, new_start_date: date,
                              admin_id: Optional[int] = None,
                              admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if partner:
        months = get_verified_months(db)
        old_date = str(partner.start_date)
        old_group = partner.is_long_term
        partner.start_date = new_start_date
        new_group = is_long_term_partner(new_start_date, months=months)
        if old_group != new_group:
            partner.position = _next_group_position(
                db, partner.package_id, new_group, exclude_partner_id=partner.id
            )
            partner.is_long_term = new_group
        partner.manual_start_date = True
        partner.updated_at = datetime.utcnow()
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="partner", entity_id=partner.id, entity_name=partner.username,
            action="update",
            old_value={"start_date": old_date, "is_long_term": old_group},
            new_value={"start_date": str(new_start_date), "is_long_term": new_group},
            package_id=partner.package_id)
    return partner


def update_partner_appearance(db: Session, partner_id: int, *,
                              premium_emoji: Optional[str] = None,
                              is_bold: Optional[bool] = None,
                              custom_text: Optional[str] = None,
                              admin_id: Optional[int] = None,
                              admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if not partner:
        return None
    old = {
        "premium_emoji": partner.premium_emoji or "",
        "is_bold": bool(partner.is_bold),
        "custom_text": partner.custom_text or "",
    }
    if premium_emoji is not None:
        partner.premium_emoji = premium_emoji
    if is_bold is not None:
        partner.is_bold = is_bold
    if custom_text is not None:
        partner.custom_text = custom_text
    partner.updated_at = datetime.utcnow()
    new = {
        "premium_emoji": partner.premium_emoji or "",
        "is_bold": bool(partner.is_bold),
        "custom_text": partner.custom_text or "",
    }
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="partner", entity_id=partner.id, entity_name=partner.username,
        action="update_appearance", old_value=old, new_value=new,
        package_id=partner.package_id)
    return partner


def update_partner_username(db: Session, partner_id: int, username: str,
                            admin_id: Optional[int] = None,
                            admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if not partner:
        return None
    username = username.strip()
    if username and not username.startswith("@") and not username.isdigit():
        username = f"@{username}"
    partners = [partner]
    if partner.telegram_id:
        partners = (
            db.query(Partner)
            .filter(Partner.telegram_id == partner.telegram_id)
            .all()
        )
    for item in partners:
        old = {"username": item.username, "manual_username": item.manual_username}
        item.username = username
        item.manual_username = True
        item.updated_at = datetime.utcnow()
        log(
            db, admin_id=admin_id, admin_username=admin_username,
            entity_type="partner", entity_id=item.id, entity_name=item.username,
            action="update", old_value=old,
            new_value={"username": username, "manual_username": True},
            package_id=item.package_id,
        )
    return partner


def move_partner(db: Session, partner_id: int, new_position: int,
                 admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if not partner:
        return None
    old_pos = partner.position
    partners = (db.query(Partner)
                .filter(
                    Partner.package_id == partner.package_id,
                    Partner.is_long_term == partner.is_long_term,
                )
                .order_by(Partner.position)
                .all())
    partners = [p for p in partners if p.id != partner_id]
    new_position = max(0, min(new_position, len(partners)))
    partners.insert(new_position, partner)
    for i, p in enumerate(partners):
        p.position = i
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="partner", entity_id=partner.id, entity_name=partner.username,
        action="move", old_value={"position": old_pos}, new_value={"position": new_position},
        package_id=partner.package_id)
    return partner


def deactivate_partner(db: Session, partner_id: int,
                       admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if partner:
        partner.is_active = False
        partner.updated_at = datetime.utcnow()
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="partner", entity_id=partner.id, entity_name=partner.username,
            action="deactivate",
            old_value={"is_active": True}, new_value={"is_active": False},
            package_id=partner.package_id)
    return partner


def toggle_partner_hidden(db: Session, partner_id: int,
                          admin_id: Optional[int] = None,
                          admin_username: Optional[str] = None) -> Optional[Partner]:
    partner = get_partner(db, partner_id)
    if partner:
        old = partner.is_hidden
        partner.is_hidden = not old
        partner.updated_at = datetime.utcnow()
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="partner", entity_id=partner.id, entity_name=partner.username,
            action="hide" if partner.is_hidden else "unhide",
            old_value={"is_hidden": old}, new_value={"is_hidden": partner.is_hidden},
            package_id=partner.package_id)
    return partner


def get_hidden_partners(db: Session, package_id: Optional[int] = None) -> list[Partner]:
    q = db.query(Partner).filter(
        Partner.is_source_present == True,
        Partner.is_hidden == True,
    )
    if package_id is not None:
        q = q.filter(Partner.package_id == package_id)
    return q.order_by(Partner.position).all()


def delete_partner(db: Session, partner_id: int,
                   admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> bool:
    partner = get_partner(db, partner_id)
    if partner:
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="partner", entity_id=partner.id, entity_name=partner.username,
            action="delete", old_value={"username": partner.username},
            package_id=partner.package_id)
        db.delete(partner)
        return True
    return False


# ── ChannelPosts ──────────────────────────────────────────────

def get_channel_posts(db: Session, package_id: int) -> list[ChannelPost]:
    return db.query(ChannelPost).filter(ChannelPost.package_id == package_id).all()


def get_location_channel_posts(db: Session, location_id: int) -> list[ChannelPost]:
    """Ссылки Telegram, вручную привязанные именно к выбранному посту."""
    return (db.query(ChannelPost)
            .filter(ChannelPost.location_id == location_id)
            .order_by(ChannelPost.id)
            .all())


def get_channel_post_by_msg(db: Session, channel_id: str, message_id: int) -> Optional[ChannelPost]:
    return (db.query(ChannelPost)
            .filter(ChannelPost.channel_id == channel_id, ChannelPost.message_id == message_id)
            .first())


def get_channel_posts_by_msg(db: Session, channel_id: str, message_id: int) -> list[ChannelPost]:
    return (db.query(ChannelPost)
            .filter(ChannelPost.channel_id == channel_id, ChannelPost.message_id == message_id)
            .order_by(ChannelPost.id.asc())
            .all())


def add_channel_post(db: Session, package_id: int, channel_id: str, message_id: int,
                     location_id: Optional[int] = None,
                     has_media: bool = False, album_message_ids: Optional[list] = None,
                     continuation_group_id: Optional[str] = None,
                     part_order: int = 0,
                     admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> ChannelPost:
    import json as _json
    cp = ChannelPost(
        package_id=package_id,
        location_id=location_id,
        channel_id=channel_id,
        message_id=message_id,
        has_media=has_media,
        album_message_ids=_json.dumps(album_message_ids) if album_message_ids else None,
        continuation_group_id=continuation_group_id,
        part_order=part_order,
    )
    db.add(cp)
    db.flush()
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="channel_post", entity_id=cp.id,
        entity_name=f"{channel_id}/{message_id}", action="create",
        new_value={"channel": channel_id, "message_id": message_id},
        package_id=package_id)
    return cp


def update_channel_post_media(db: Session, post_id: int, has_media: bool,
                               album_message_ids: Optional[list] = None) -> Optional[ChannelPost]:
    import json as _json
    cp = db.query(ChannelPost).filter(ChannelPost.id == post_id).first()
    if cp:
        cp.has_media = has_media
        cp.album_message_ids = _json.dumps(album_message_ids) if album_message_ids else None
    return cp


def remove_channel_post(db: Session, post_id: int,
                        admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> bool:
    cp = db.query(ChannelPost).filter(ChannelPost.id == post_id).first()
    if cp:
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="channel_post", entity_id=cp.id,
            entity_name=f"{cp.channel_id}/{cp.message_id}", action="delete",
            package_id=cp.package_id)
        db.delete(cp)
        return True
    return False


def get_all_packages_with_posts(db: Session) -> list[Package]:
    return (db.query(Package)
            .join(ChannelPost, Package.id == ChannelPost.package_id)
            .distinct()
            .all())


# ── MediaAttachment ───────────────────────────────────────────

def get_media(db: Session, package_id: int) -> list[MediaAttachment]:
    return (db.query(MediaAttachment)
            .filter(MediaAttachment.package_id == package_id)
            .order_by(MediaAttachment.position)
            .all())


def add_media(db: Session, package_id: int, file_id: str, file_type: str,
              admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> MediaAttachment:
    last = (db.query(MediaAttachment)
            .filter(MediaAttachment.package_id == package_id)
            .order_by(MediaAttachment.position.desc())
            .first())
    pos = (last.position + 1) if last else 0
    m = MediaAttachment(package_id=package_id, file_id=file_id,
                        file_type=file_type, position=pos,
                        added_by_admin_id=admin_id)
    db.add(m)
    db.flush()
    log(db, admin_id=admin_id, admin_username=admin_username,
        entity_type="media", entity_id=m.id,
        entity_name=f"{file_type} для пакета {package_id}", action="create",
        package_id=package_id)
    return m


def delete_media(db: Session, media_id: int,
                 admin_id: Optional[int] = None, admin_username: Optional[str] = None) -> bool:
    m = db.query(MediaAttachment).filter(MediaAttachment.id == media_id).first()
    if m:
        log(db, admin_id=admin_id, admin_username=admin_username,
            entity_type="media", entity_id=m.id,
            entity_name=f"{m.file_type} пакет {m.package_id}", action="delete",
            package_id=m.package_id)
        db.delete(m)
        return True
    return False


def delete_all_media(db: Session, package_id: int,
                     admin_id: Optional[int] = None, admin_username: Optional[str] = None):
    items = get_media(db, package_id)
    for m in items:
        delete_media(db, m.id, admin_id, admin_username)


# ── Account (Userbot) ─────────────────────────────────────────

def get_accounts(db: Session) -> list[Account]:
    return db.query(Account).order_by(Account.id.asc()).all()

def get_active_account(db: Session) -> Account | None:
    return db.query(Account).filter(Account.is_active == True).first()

def add_account(db: Session, session_name: str, api_id: int, api_hash: str, phone: str, session_string: str) -> Account:
    acc = Account(
        session_name=session_name,
        api_id=api_id,
        api_hash=api_hash,
        phone=phone,
        session_string=session_string,
        is_active=True
    )
    db.add(acc)
    return acc

def remove_account(db: Session, session_name: str) -> bool:
    acc = db.query(Account).filter(Account.session_name == session_name).first()
    if acc:
        db.delete(acc)
        return True
    return False

def get_account_by_name(db: Session, session_name: str) -> Account | None:
    return db.query(Account).filter(Account.session_name == session_name).first()


# ── Импорт партнёров из текста существующего поста ───────────

def import_partners_from_post_text(
    db: Session, package_id: int, post_text: str,
    admin_id: Optional[int] = None, admin_username: Optional[str] = None
) -> dict:
    """
    Парсит блок партнёров из текста поста и импортирует тех, кого нет в БД.
    Поддерживает форматы:
      @username\nID 123456 с 01.06.2025
      @username\nID 123456 с 06.2025
      @username  (без ID — start_date = сегодня)
    Уже существующие партнёры (по telegram_id или username) — пропускаются.
    Возвращает {'added': [...], 'skipped': [...]}
    """
    lines = [l.strip() for l in post_text.split('\n')]
    found = []  # (username, telegram_id | None, start_date)

    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r'^(@[A-Za-z0-9_]{3,})$', line)
        if m:
            username = m.group(1)
            tid = None
            sdate = None
            if i + 1 < len(lines):
                nxt = lines[i + 1]
                # ID + полная дата: ID 123 с 01.06.2025
                m2 = re.match(r'^ID\s+(\d+)\s+[сc]\s+(\d{2})\.(\d{2})\.(\d{4})$', nxt)
                if m2:
                    tid = int(m2.group(1))
                    try:
                        sdate = date(int(m2.group(4)), int(m2.group(3)), int(m2.group(2)))
                    except ValueError:
                        sdate = date.today()
                    i += 2
                    found.append((username, tid, sdate))
                    continue
                # ID + месяц.год: ID 123 с 06.2025
                m3 = re.match(r'^ID\s+(\d+)\s+[сc]\s+(\d{2})\.(\d{4})$', nxt)
                if m3:
                    tid = int(m3.group(1))
                    try:
                        sdate = date(int(m3.group(3)), int(m3.group(2)), 1)
                    except ValueError:
                        sdate = date.today()
                    i += 2
                    found.append((username, tid, sdate))
                    continue
            # Только юзернейм без ID
            found.append((username, None, date.today()))
        i += 1

    if not found:
        return {'added': [], 'skipped': [], 'parsed': 0}

    existing = db.query(Partner).filter(Partner.package_id == package_id).all()
    existing_by_tid = {p.telegram_id for p in existing if p.telegram_id}
    existing_by_un = {p.username.lower().lstrip('@') for p in existing}

    today = date.today()
    placeholder_end = today.replace(year=today.year + 1)
    added, skipped = [], []

    for (username, tid, sdate) in found:
        uname_key = username.lower().lstrip('@')
        if (tid and tid in existing_by_tid) or uname_key in existing_by_un:
            skipped.append(username)
            continue
        create_partner(
            db, package_id=package_id, username=username,
            start_date=sdate, end_date=placeholder_end,
            telegram_id=tid, admin_id=admin_id, admin_username=admin_username,
            notes="Импортировано из существующего поста"
        )
        if tid:
            existing_by_tid.add(tid)
        existing_by_un.add(uname_key)
        added.append(username)

    db.commit()
    return {'added': added, 'skipped': skipped, 'parsed': len(found)}


def extract_header_footer_from_post(text: str) -> tuple[str, str]:
    """
    Из текста поста извлекает шапку (до блока партнёров) и подвал (после).
    Блок партнёров определяется по строкам вида @username и ID 12345 с дата.
    Возвращает (header, footer) — оба могут быть пустыми строками.
    """
    lines = text.split('\n')
    partner_indices = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if re.match(r'^@[A-Za-z0-9_]{3,}$', stripped):
            partner_indices.append(i)
        elif re.match(r'^ID\s+\d+\s+[сc]\s+\d{2}[\.\d]*', stripped, re.IGNORECASE):
            partner_indices.append(i)

    if not partner_indices:
        return text.strip(), ""

    first_partner = min(partner_indices)
    last_partner = max(partner_indices)

    header = '\n'.join(lines[:first_partner]).strip()
    footer = '\n'.join(lines[last_partner + 1:]).strip()
    return header, footer


# ── Алиасы для обратной совместимости ────────────────────────
get_packages_by_location = get_packages
log_action = log
