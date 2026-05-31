import logging
import sqlite3
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

SQLITE_URL = "sqlite:////root/sea-partner-bot/sea_partners.db"
DB_PATH = "/root/sea-partner-bot/sea_partners.db"

def migrate_db():
    print("Migrating SQLite DB...")
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    
    # 1. Add notification_admin_id column
    try:
        cur.execute("ALTER TABLE packages ADD COLUMN notification_admin_id BIGINT")
        print("Added notification_admin_id column.")
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e):
            print("Column notification_admin_id already exists.")
        else:
            print("Error adding column:", e)
            
    # 2. Find or create "Неразобранное"
    cur.execute("SELECT id FROM locations WHERE name = 'Неразобранное'")
    row = cur.fetchone()
    if row:
        unsorted_id = row[0]
        print(f"Found 'Неразобранное' with id {unsorted_id}")
    else:
        cur.execute("INSERT INTO locations (name, emoji) VALUES ('Неразобранное', '🗃')")
        unsorted_id = cur.lastrowid
        print(f"Created 'Неразобранное' with id {unsorted_id}")
        
    # 3. Move all packages except test ones? Wait, the user said "перенеси их".
    # I should move ALL packages that were imported from Postgres.
    # How to distinguish? I can just move ALL packages to Unsorted, because they haven't manually created any yet, except maybe "Тест" which was created before.
    # Let's move ALL packages to Unsorted, then they can move "Тест" back to Nha Trang if they want.
    # Or, "Нячанг" is location 1.
    cur.execute("UPDATE packages SET location_id = ? WHERE location_id = 1 AND name != 'Тест'", (unsorted_id,))
    print(f"Moved {cur.rowcount} packages from Nha Trang to Неразобранное.")
    
    conn.commit()
    conn.close()
    print("Migration completed successfully!")

if __name__ == "__main__":
    migrate_db()
