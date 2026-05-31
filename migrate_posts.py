import logging
from sqlalchemy import create_engine, Column, BigInteger, String, Integer, text
from sqlalchemy.orm import declarative_base, sessionmaker
from config import PG_DATABASE_URL

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SQLITE_URL = "sqlite:////root/sea-partner-bot/sea_partners.db"

if not PG_DATABASE_URL:
    raise RuntimeError("PG_DATABASE_URL is not configured")

pg_engine = create_engine(PG_DATABASE_URL)
SessionPG = sessionmaker(bind=pg_engine)

sqlite_engine = create_engine(SQLITE_URL)
SessionLite = sessionmaker(bind=sqlite_engine)

BasePG = declarative_base()

class OldPackage(BasePG):
    __tablename__ = "packages"
    id = Column(BigInteger, primary_key=True)
    name = Column(String)

def migrate_posts():
    db_pg = SessionPG()
    db_lite = SessionLite()
    
    from database.models import Package, ChannelPost
    
    try:
        # Get old packages map (name -> old_id)
        old_pkgs = db_pg.query(OldPackage).all()
        old_name_to_id = {p.name: p.id for p in old_pkgs}
        
        # Get new packages map (new_id -> old_id)
        new_pkgs = db_lite.query(Package).all()
        new_id_to_old_id = {p.id: old_name_to_id.get(p.name) for p in new_pkgs if p.name in old_name_to_id}
        
        added = 0
        
        for new_id, old_id in new_id_to_old_id.items():
            if not old_id: continue
            
            # Fetch MAX message_id per chat_id for this old package
            sql = text("SELECT chat_id, MAX(message_id) FROM partner_posts WHERE package_id = :pkg_id GROUP BY chat_id")
            res = db_pg.execute(sql, {"pkg_id": old_id}).fetchall()
            
            for row in res:
                chat_id = str(row[0])
                msg_id = row[1]
                
                # Check if exists
                exists = db_lite.query(ChannelPost).filter_by(
                    package_id=new_id, channel_id=chat_id
                ).first()
                
                if not exists:
                    post = ChannelPost(
                        package_id=new_id,
                        channel_id=chat_id,
                        message_id=msg_id,
                        has_media=False
                    )
                    db_lite.add(post)
                    added += 1
                    
        db_lite.commit()
        print(f"Migration completed! Added {added} posts.")
    except Exception as e:
        print("Error:", e)
        db_lite.rollback()
    finally:
        db_pg.close()
        db_lite.close()

if __name__ == "__main__":
    migrate_posts()
