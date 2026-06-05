"""Планировщик с логированием в EditHistory."""

import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

from database.models import SessionLocal
from database import crud
from userbot.editor import update_package_posts_detailed

logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
AUTO_UPDATE_REPORT_LIMIT = 3600


def _append_limited_line(lines: list[str], line: str, limit: int = AUTO_UPDATE_REPORT_LIMIT) -> bool:
    current_len = sum(len(item) + 1 for item in lines)
    if current_len + len(line) + 1 > limit:
        return False
    lines.append(line)
    return True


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
            line = f"• {format_post_ref(result.channel_id, result.message_id)} — {result.reason}"
            if not _append_limited_line(lines, line):
                break
            shown += 1
        if shown < len(failures):
            lines.append(f"... ещё {len(failures) - shown} ошибок")

    msg = "\n".join(lines)
    await notify_log_chat(bot, msg)

    admin_id = None
    loc = crud.get_package_primary_location(db, package.id)
    if loc and loc.notification_admin_id:
        admin_id = loc.notification_admin_id
    elif package.notification_admin_id:
        admin_id = package.notification_admin_id

    if admin_id:
        try:
            await bot.send_message(chat_id=admin_id, text=msg, parse_mode="HTML")
        except Exception as e:
            logger.error(f"Не удалось отправить отчёт автообновления админу {admin_id}: {e}")


async def check_and_update_partners(bot=None):
    logger.info("⏰ Планировщик: проверка партнёров...")
    db = SessionLocal()
    affected_package_ids: set[int] = set()
    from bot.utils import notify_log_chat, format_package_ref

    try:
        expired = crud.get_expired_partners(db)
        for partner in expired:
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
                if pkg:
                    admin_id = None
                    loc = crud.get_package_primary_location(db, pkg.id)
                    if loc and loc.notification_admin_id:
                        admin_id = loc.notification_admin_id
                    elif pkg.notification_admin_id:
                        admin_id = pkg.notification_admin_id
                    if admin_id:
                        try:
                            await bot.send_message(
                                chat_id=admin_id,
                                text=f"⚠️ У партнера <b>{partner.username}</b> в пакете <b>{pkg.name}</b> сегодня закончился срок размещения ({partner.end_date})!",
                                parse_mode="HTML"
                            )
                        except Exception as e:
                            logger.error(f"Не удалось отправить уведомление админу {admin_id}: {e}")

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
    """09:00 МСК — уведомление о партнёрах, у которых сегодня последний день пакета."""
    if not bot:
        return
    from bot.utils import notify_log_chat, format_package_ref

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

        for pkg_id, pkg_partners in pkg_map.items():
            pkg = crud.get_package(db, pkg_id)

            msg = f"⚠️ <b>Сегодня истекает пакет:</b>\nПакет: {format_package_ref(pkg) if pkg else f'ID {pkg_id}'}\n"
            msg += "\n".join(f"  • {p.username}" for p in pkg_partners)

            # В лог-чат — одно сообщение на пакет
            await notify_log_chat(bot, msg)

            # Уведомление конкретному админу пакета
            if pkg:
                admin_id = None
                loc = crud.get_package_primary_location(db, pkg.id)
                if loc and loc.notification_admin_id:
                    admin_id = loc.notification_admin_id
                elif pkg.notification_admin_id:
                    admin_id = pkg.notification_admin_id
                if admin_id:
                    try:
                        await bot.send_message(
                            chat_id=admin_id,
                            text=msg,
                            parse_mode="HTML"
                        )
                    except Exception as e:
                        logger.error(f"Уведомление админу {admin_id}: {e}")

        logger.info(f"⏰ Уведомления об истекающих партнёрах отправлены ({len(pkg_map)} пакетов, {len(partners)} партнёров).")

    except Exception as e:
        logger.error(f"Ошибка notify_expiring_today: {e}")
    finally:
        db.close()


async def scheduled_pg_sync(bot=None):
    """03:00 МСК — автоматическая синхронизация партнёров из PostgreSQL."""
    from bot.utils import notify_log_chat, format_package_ref
    from database.postgres_sync import sync_partners_from_pg

    logger.info("⏰ Авто-синхронизация PG...")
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
            msg = (f"🔄 Авто-синхронизация PG завершена.\n"
                   f"Новых партнёров: {res.get('added', 0)}, "
                   f"постов: {res.get('posts_added', 0)}, "
                    f"постов назначено: {res.get('locations_fixed', 0)}")
            logger.info(msg)
            if bot and (res.get("added", 0) or res.get("updated", 0) or res.get("posts_added", 0)):
                await notify_log_chat(bot, msg)
            affected_package_ids = res.get("affected_package_ids") or []
            if affected_package_ids:
                for pkg_id in affected_package_ids:
                    package = crud.get_package(db, pkg_id)
                    if not package:
                        continue
                    db.refresh(package)
                    channel_posts = crud.get_channel_posts(db, pkg_id)
                    results = await update_package_posts_detailed(package, channel_posts)
                    await _notify_auto_post_update(bot, package, results, "синхронизация PostgreSQL")
                logger.info(
                    "PG sync auto-updated posts for packages: "
                    + ", ".join(str(pkg_id) for pkg_id in affected_package_ids)
                )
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
        id="check_partners",
        replace_existing=True,
    )
    scheduler.add_job(
        notify_expiring_today,
        args=[bot],
        trigger=CronTrigger(hour=9, minute=0),
        id="notify_expiring",
        replace_existing=True,
    )
    scheduler.add_job(
        scheduled_pg_sync,
        args=[bot],
        trigger=IntervalTrigger(hours=6),
        id="pg_sync_6h",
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
    logger.info("✅ Планировщик запущен (каждый час + уведомления 09:00 + PG синк каждые 6ч + автообновление постов каждые 6ч).")


def stop_scheduler():
    scheduler.shutdown()
