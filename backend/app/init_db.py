import os
import sys
from alembic import command
from alembic.config import Config
from sqlalchemy.orm import Session as DBSession, sessionmaker

from .database import BASE_DIR, DATABASE_URL, Base, SessionLocal, create_db_engine, engine
from .models import PitWallLayout, ScoringPosition, ScoringSystem
from .pitwall_defaults import DEFAULT_PIT_WALL_LAYOUTS, serialize_widgets
from .views import create_views

ALEMBIC_INI_PATH = os.path.join(BASE_DIR, "backend", "alembic.ini")


def run_migrations(db_url: str = DATABASE_URL) -> None:
    """Apply all pending Alembic migrations up to head."""
    cfg = Config(ALEMBIC_INI_PATH)
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")


def seed_reference_data(db: DBSession) -> None:
    """Idempotently seed standard F1 Grand Prix and Sprint scoring systems."""
    gp_scoring = db.query(ScoringSystem).filter_by(name="F1 Standard (2025+)").first()
    if not gp_scoring:
        gp_scoring = ScoringSystem(
            name="F1 Standard (2025+)",
            fastest_lap_points=0.0,
            fastest_lap_min_position=10,
            pole_position_points=0.0,
            is_sprint=False,
        )
        db.add(gp_scoring)
        db.flush()
        for pos, pts in enumerate([25, 18, 15, 12, 10, 8, 6, 4, 2, 1], start=1):
            db.add(ScoringPosition(scoring_system_id=gp_scoring.id, position=pos, points=float(pts)))

    sprint_scoring = db.query(ScoringSystem).filter_by(name="F1 Sprint (2025+)").first()
    if not sprint_scoring:
        sprint_scoring = ScoringSystem(
            name="F1 Sprint (2025+)",
            fastest_lap_points=0.0,
            fastest_lap_min_position=8,
            pole_position_points=0.0,
            is_sprint=True,
        )
        db.add(sprint_scoring)
        db.flush()
        for pos, pts in enumerate([8, 7, 6, 5, 4, 3, 2, 1], start=1):
            db.add(ScoringPosition(scoring_system_id=sprint_scoring.id, position=pos, points=float(pts)))

    if db.query(PitWallLayout).count() == 0:
        for preset in DEFAULT_PIT_WALL_LAYOUTS:
            db.add(
                PitWallLayout(
                    slug=preset["slug"],
                    name=preset["name"],
                    description=preset.get("description"),
                    fit_mode=preset["fit_mode"],
                    auto_switch_rule=preset.get("auto_switch_rule"),
                    grid_cols=preset["grid_cols"],
                    grid_rows=preset["grid_rows"],
                    sort_order=preset["sort_order"],
                    is_builtin=True,
                    layout_json=serialize_widgets(preset["widgets"]),
                )
            )

    db.commit()


def bootstrap_db(db_url: str = DATABASE_URL) -> None:
    """Run migrations and ensure baseline reference rows exist."""
    run_migrations(db_url=db_url)
    if db_url == DATABASE_URL:
        db = SessionLocal()
        try:
            seed_reference_data(db)
        finally:
            db.close()
    else:
        temp_engine = create_db_engine(db_url)
        TempSession = sessionmaker(autocommit=False, autoflush=False, bind=temp_engine)
        db = TempSession()
        try:
            seed_reference_data(db)
        finally:
            db.close()
            temp_engine.dispose()


def clear_db() -> None:
    """Dev-only reset: drops and recreates tables + views via Alembic, then re-seeds reference data."""
    cfg = Config(ALEMBIC_INI_PATH)
    cfg.set_main_option("sqlalchemy.url", DATABASE_URL)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    db = SessionLocal()
    try:
        seed_reference_data(db)
    finally:
        db.close()


def init_in_memory_db(target_engine) -> None:
    """Create schema, views, and seed reference data directly on a fresh engine (for unit tests)."""
    Base.metadata.create_all(bind=target_engine)
    with target_engine.begin() as conn:
        create_views(conn)


if __name__ == "__main__":
    if "--reset" in sys.argv or "--clean" in sys.argv:
        print("🧹 Resetting database cleanly via Alembic downgrade/upgrade...")
        clear_db()
        print("✨ Database reset complete.")
    else:
        print("🚀 Running Alembic migrations and seeding reference data...")
        bootstrap_db()
        print("✨ Database ready at head.")
