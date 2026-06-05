"""
pytest fixtures — in-memory SQLite, тестовые данные.
"""

import pytest
from datetime import date, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.models import Base, Location, Package, Partner, Admin


@pytest.fixture(scope="function")
def db():
    """In-memory SQLite сессия для каждого теста."""
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()
    Base.metadata.drop_all(engine)


@pytest.fixture
def location(db):
    loc = Location(name="Тестград", emoji="🏙")
    db.add(loc)
    db.flush()
    return loc


@pytest.fixture
def package(db, location):
    from database.models import PackageLocation
    pkg = Package(
        name="Тест Пакет",
        emoji="🏠",
        header_text="<b>Шапка</b>",
        footer_text="Подвал",
    )
    db.add(pkg)
    db.flush()
    link = PackageLocation(package_id=pkg.id, location_id=location.id, position=0)
    db.add(link)
    db.flush()
    return pkg


@pytest.fixture
def active_partner(db, package):
    p = Partner(
        package_id=package.id,
        username="@test_user",
        telegram_id=123456789,
        start_date=date(2025, 1, 1),
        end_date=date.today() + timedelta(days=30),
        is_active=True,
        position=0,
    )
    db.add(p)
    db.flush()
    return p


@pytest.fixture
def expired_partner(db, package):
    p = Partner(
        package_id=package.id,
        username="@expired_user",
        telegram_id=987654321,
        start_date=date(2024, 1, 1),
        end_date=date.today() - timedelta(days=1),
        is_active=True,
        position=1,
    )
    db.add(p)
    db.flush()
    return p


@pytest.fixture
def admin_user(db):
    a = Admin(
        telegram_id=111222333,
        username="test_admin",
        full_name="Test Admin",
        is_active=True,
    )
    db.add(a)
    db.flush()
    return a
