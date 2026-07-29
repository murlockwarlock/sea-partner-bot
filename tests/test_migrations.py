from sqlalchemy import create_engine

import database.models as models


def test_channel_post_continuation_migration(tmp_path, monkeypatch):
    database_path = tmp_path / "legacy.db"
    engine = create_engine(f"sqlite:///{database_path}")
    models.Base.metadata.create_all(engine)

    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO locations (id, name) VALUES (1, 'Danang')"
        )
        connection.exec_driver_sql(
            "INSERT INTO packages (id, name) VALUES (1, 'Package')"
        )
        connection.exec_driver_sql(
            "INSERT INTO package_locations (package_id, location_id, position) "
            "VALUES (1, 1, 0)"
        )
        connection.exec_driver_sql(
            "INSERT INTO channel_posts "
            "(id, package_id, location_id, channel_id, message_id, has_media, part_order) "
            "VALUES (1, 1, 1, '@channel', 200, 1, 0), "
            "(2, 1, 1, '@channel', 100, 0, 0)"
        )
        connection.exec_driver_sql(
            "ALTER TABLE channel_posts DROP COLUMN continuation_group_id"
        )
        connection.exec_driver_sql(
            "ALTER TABLE channel_posts DROP COLUMN part_order"
        )

    monkeypatch.setattr(models, "engine", engine)
    monkeypatch.setattr(models, "DATABASE_URL", f"sqlite:///{database_path}")
    models.init_db()

    with engine.connect() as connection:
        columns = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(channel_posts)"
            ).fetchall()
        }
        rows = connection.exec_driver_sql(
            "SELECT message_id, continuation_group_id, part_order "
            "FROM channel_posts ORDER BY message_id"
        ).fetchall()
        indexes = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA index_list(channel_posts)"
            ).fetchall()
        }

    assert {"continuation_group_id", "part_order"} <= columns
    assert rows == [
        (100, "loc:1:channel:@channel", 0),
        (200, "loc:1:channel:@channel", 1),
    ]
    assert "uq_channel_posts_package_channel_message" in indexes
