"""Планировщик с логированием в EditHistory."""

import html
import logging
from datetime import datetime
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

from database.models import SessionLocal
from database import crud
from userbot.editor import update_package_posts_detailed
from userbot.custom_emoji import (
    format_invalid_custom_emojis_html,
    merge_invalid_custom_emojis,
)

logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
AUTO_UPDATE_REPORT_LIMIT = 3600


def _append_limited_line(lines: list[str], line: str, limit: int = AUTO_UPDATE_REPORT_LIMIT) -> bool:
    current_len = sum(len(item) + 1 for item in lines)
    if current_len + len(line) + 1 > limit:
        return False
    lines.append(line)
    return True


async def _send_to_package_admins(bot, db, package, msg: str, parse_mode: str = "HTML",
                                    err_prefix: str = "Не удалось отправить уведомление") -> None:
    """Шлёт уведомление об истечении получателям привязанного пакета."""
    if not bot or not package:
        return
    from bot.utils import send_with_retries
    admin_ids = crud.get_package_notification_admin_ids(db, package.id)
    if not admin_ids:
        return
    for admin_id in admin_ids:
        ok = await send_with_retries(
            bot, admin_id, msg, retries=5, base_delay=1.0, parse_mode=parse_mode
        )
        if not ok:
            logger.error(f"{err_prefix} {admin_id}")


async def _notify_auto_post_update(bot, package, results, reason: str):
    if not bot or not package or not results:
        return

    from bot.utils import notify_log_chat, format_package_ref, format_post_ref

    ok = sum(1 for result in results if result.ok)
    fail = len(results) - ok
    lines = [
        f"🔄 Автообновление постов: {reason}",
        f"Пакет: {format_package_ref(package)}",
        f"Успешно: {ok} из {len(results)}",
    ]

    failures = [result for result in results if not result.ok]
    if failures:
        lines.append(f"⚠️ Ошибки ({len(failures)}):")
        shown = 0
        for result in failures:
            line = f"• {format_post_ref(result.channel_id, result.message_id)} — {html.escape(result.reason)}"
            if not _append_limited_line(lines, line):
                break
            shown += 1
        if shown < len(failures):
            lines.append(f"... ещё {len(failures) - shown} ошибок")

    degraded_invalid = merge_invalid_custom_emojis(
        item
        for result in results
        if result.ok
        for item in getattr(result, "invalid_custom_emojis", ())
    )
    if degraded_invalid:
        lines.append("\n⚠️ Недоступные custom emoji (временно заменены на обычные):")
        warning_block = format_invalid_custom_emojis_html(degraded_invalid)
        if not _append_limited_line(lines, warning_block):
            lines.append("... подробности в логах сервера.")

    msg = "\n".join(lines)
    await notify_log_chat(bot, msg)


async def check_and_update_partners(bot=None):
    logger.info("⏰ Планировщик: проверка партнёров...")
    db = SessionLocal()
    affected_package_ids: set[int] = set()
    from bot.utils import notify_log_chat, format_package_ref

    try:
        group_changes = crud.reconcile_partner_groups(db)
        affected_package_ids.update(p.package_id for p in group_changes)
        for partner in group_changes:
            logger.info(f"  ↕️ Переведён в группу 6+ месяцев: {partner.username}")

        from database.crud import get_verified_months, is_long_term_partner, get_setting
        months = get_verified_months(db)
        removal_days_str = get_setting(db, "verified_removal_days")
        removal_days = int(removal_days_str) if removal_days_str and removal_days_str.isdigit() else 0

        expired = crud.get_expired_partners(db)
        for partner in expired:
            is_verified = is_long_term_partner(partner.start_date, months=months)
            if is_verified and removal_days > 0:
                from datetime import date
                days_overdue = (date.today() - partner.end_date).days
                if days_overdue < removal_days:
                    logger.info(f"  ⏳ Проверенный партнёр {partner.username} — ожидание удаления ({days_overdue}/{removal_days} дн.)")
                    continue
            crud.deactivate_partner(db, partner.id, admin_id=None, admin_username=None)
            affected_package_ids.add(partner.package_id)
            logger.info(f"  ❌ Деактивирован: {partner.username} (истёк {partner.end_date})")
            if bot:
                pkg = crud.get_package(db, partner.package_id)
                await notify_log_chat(
                    bot,
                    f"⏰ Планировщик автоматически отключил партнера {partner.username} (срок истёк {partner.end_date})\n"
                    f"Пакет: {format_package_ref(pkg) if pkg else f'ID {partner.package_id}'}"
                )

        reactivatable = crud.get_reactivatable_partners(db)
        for partner in reactivatable:
            partner.is_active = True
            affected_package_ids.add(partner.package_id)
            logger.info(f"  ✅ Реактивирован: {partner.username} (до {partner.end_date})")
            if bot:
                pkg = crud.get_package(db, partner.package_id)
                await notify_log_chat(
                    bot,
                    f"⏰ Планировщик автоматически включил партнера {partner.username} (продлен до {partner.end_date})\n"
                    f"Пакет: {format_package_ref(pkg) if pkg else f'ID {partner.package_id}'}"
                )
            from database.crud import log
            log(db, admin_id=None, admin_username=None,
                entity_type="partner", entity_id=partner.id,
                entity_name=partner.username, action="activate",
                new_value={"is_active": True, "reason": "scheduler"},
                package_id=partner.package_id)

        db.commit()

        for pkg_id in affected_package_ids:
            package = crud.get_package(db, pkg_id)
            if package:
                db.refresh(package)
                channel_posts = crud.get_channel_posts(db, pkg_id)
                results = await update_package_posts_detailed(package, channel_posts)
                await _notify_auto_post_update(bot, package, results, "изменились активные партнёры")

        if not affected_package_ids:
            logger.info("  Изменений нет.")

    except Exception as e:
        logger.error(f"Ошибка в планировщике: {e}")
        db.rollback()
    finally:
        db.close()


async def notify_expiring_today(bot=None):
    """04:00 МСК — уведомление о партнёрах, у которых сегодня последний день пакета."""
    if not bot:
        return
    from bot.utils import notify_notification_chat, format_package_ref

    db = SessionLocal()
    try:
        partners = crud.get_partners_expiring_today(db)
        if not partners:
            logger.info("⏰ Сегодня истекающих партнёров нет.")
            return

        # Группируем по пакету
        pkg_map: dict[int, list] = {}
        for p in partners:
            pkg_map.setdefault(p.package_id, []).append(p)

        # Одно сообщение для глобального чата уведомлений
        from bot.utils import send_with_retries
        global_lines = [f"⚠️ <b>Сегодня истекает {len(partners)} партнёров в {len(pkg_map)} пакетах:</b>"]
        for pkg_id, pkg_partners in pkg_map.items():
            pkg = crud.get_package(db, pkg_id)
            pkg_name = format_package_ref(pkg) if pkg else f"ID {pkg_id}"
            names = ", ".join(p.username for p in pkg_partners)
            global_lines.append(f"• {pkg_name}: {names}")
        global_msg = "\n".join(global_lines)
        await notify_notification_chat(bot, global_msg)

        # Пакетные получатели — группируем по location, чтобы не спамить
        sent_admins: set[int] = set()
        for pkg_id, pkg_partners in pkg_map.items():
            pkg = crud.get_package(db, pkg_id)
            if not pkg:
                continue
            admin_ids = crud.get_package_notification_admin_ids(db, pkg.id)
            msg = f"⚠️ <b>Сегодня истекает:</b>\nПакет: {format_package_ref(pkg)}\n"
            msg += "\n".join(f"  • {p.username}" for p in pkg_partners)
            for admin_id in admin_ids:
                if admin_id in sent_admins:
                    continue
                sent_admins.add(admin_id)
                ok = await send_with_retries(
                    bot, admin_id, msg, retries=5, base_delay=1.0, parse_mode="HTML"
                )
                if not ok:
                    logger.error(f"Не удалось отправить уведомление {admin_id}")

        logger.info(f"⏰ Уведомления об истекающих партнёрах отправлены ({len(pkg_map)} пакетов, {len(partners)} партнёров).")

    except Exception as e:
        logger.error(f"Ошибка notify_expiring_today: {e}")
    finally:
        db.close()


async def scheduled_pg_sync(bot=None):
    """Каждые 5 минут — автоматическая синхронизация партнёров из PostgreSQL."""
    from bot.utils import notify_log_chat, format_package_ref
    from database.postgres_sync import sync_partners_from_pg

    db = SessionLocal()
    try:
        import asyncio
        loop = asyncio.get_event_loop()
        res = await loop.run_in_executor(None, sync_partners_from_pg, db)
        if res.get("error"):
            logger.error(f"PG sync error: {res['error']}")
            if bot:
                await notify_log_chat(bot, f"❌ Авто-синхронизация PG: ошибка — {res['error']}")
        else:
            has_changes = (
                res.get("added", 0)
                or res.get("updated", 0)
                or res.get("deleted", 0)
                or res.get("posts_added", 0)
            )
            if has_changes:
                msg = (f"🔄 Синхронизация PG: "
                       f"+{res.get('added', 0)} новых, "
                       f"{res.get('updated', 0)} обновлено, "
                       f"-{res.get('deleted', 0)} удалено")
                logger.info(msg)
                if bot:
                    await notify_log_chat(bot, msg)
            else:
                logger.info("PG sync: изменений нет.")
            affected_package_ids = res.get("affected_package_ids") or []
            if affected_package_ids:
                for pkg_id in affected_package_ids:
                    package = crud.get_package(db, pkg_id)
                    if not package:
                        continue
                    db.refresh(package)
                    channel_posts = crud.get_channel_posts(db, pkg_id)
                    results = await update_package_posts_detailed(package, channel_posts)
                    if has_changes:
                        await _notify_auto_post_update(bot, package, results, "синхронизация PostgreSQL")
    except Exception as e:
        logger.error(f"Ошибка scheduled_pg_sync: {e}")
    finally:
        db.close()


async def auto_refresh_all_posts(bot=None):
    """Автообновление всех постов каждые 6 часов."""
    logger.info("⏰ Автообновление всех постов...")
    db = SessionLocal()
    try:
        packages = crud.get_all_packages_with_posts(db)
        total_ok, total_fail = 0, 0
        for pkg in packages:
            db.refresh(pkg)
            channel_posts = crud.get_channel_posts(db, pkg.id)
            results = await update_package_posts_detailed(pkg, channel_posts)
            ok = sum(1 for r in results if r.ok)
            fail = len(results) - ok
            total_ok += ok
            total_fail += fail
            if fail and bot:
                await _notify_auto_post_update(bot, pkg, results, "автообновление постов")
        logger.info(f"⏰ Автообновление постов завершено: {total_ok} успешно, {total_fail} ошибок.")
    except Exception as e:
        logger.error(f"Ошибка auto_refresh_all_posts: {e}")
    finally:
        db.close()


def start_scheduler(bot):
    scheduler.add_job(
        check_and_update_partners,
        args=[bot],
        trigger=IntervalTrigger(hours=1),
        next_run_time=datetime.now(),
        id="check_partners",
        replace_existing=True,
    )
    scheduler.add_job(
        notify_expiring_today,
        args=[bot],
        trigger=CronTrigger(hour=4, minute=0),
        id="notify_expiring",
        replace_existing=True,
    )
    scheduler.add_job(
        scheduled_pg_sync,
        args=[bot],
        trigger=IntervalTrigger(minutes=5),
        id="pg_sync_5m",
        replace_existing=True,
    )
    scheduler.add_job(
        auto_refresh_all_posts,
        args=[bot],
        trigger=IntervalTrigger(hours=6),
        id="auto_refresh_posts_6h",
        replace_existing=True,
    )
    scheduler.start()
    logger.info("✅ Планировщик запущен (проверка каждый час + уведомления 04:00 МСК + PG синк каждые 5мин + автообновление постов каждые 6ч).")


def stop_scheduler():
    scheduler.shutdown()
