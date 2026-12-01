from collections.abc import Iterable
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.models.metadata.metadata_db import AuxMetadataEntry, Base
from app.models.metadata.metadata_structure import ModType
from app.utils.steam.steamfiles.wrapper import acf_to_dict


class MetadataDbController:
    def __init__(self, db: Path | str) -> None:
        # Ensure parent directory exists before opening SQLite file
        db_path = Path(db) if not isinstance(db, Path) else db
        try:
            if db_path.parent:
                db_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.exception(
                f"Failed to ensure database directory exists for {db_path}: {e}"
            )

        self.engine = create_engine(f"sqlite+pysqlite:///{db_path}")
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)


class AuxMetadataController(MetadataDbController):
    _instances: dict[
        Path, AuxMetadataController
    ] = {}  # db_path : AuxMetadataController  # noqa: RUF012

    def __init__(self, db_path: Path) -> None:
        super().__init__(db_path)
        Base.metadata.create_all(self.engine)
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        """Add columns that may be missing from older database versions
        and migrate column types that have changed."""
        with self.engine.connect() as conn:
            rows = conn.execute(text("PRAGMA table_info(auxiliary_metadata)"))
            columns = {row[1]: row for row in rows}
            existing_columns = set(columns.keys())
            for col in ("external_time_created", "external_time_updated"):
                if col not in existing_columns:
                    conn.execute(
                        text(
                            f"ALTER TABLE auxiliary_metadata ADD COLUMN {col} INTEGER DEFAULT -1"
                        )
                    )
                    logger.info(f"Migrated auxiliary_metadata: added column '{col}'")

            # Migrate published_file_id from NOT NULL INTEGER to nullable TEXT.
            # Can't UPDATE to NULL on the old table (NOT NULL constraint),
            # so we rebuild via rename-create-copy-drop with conversion in the COPY.
            if "published_file_id" in columns:
                col_info = columns["published_file_id"]
                col_notnull = col_info[3]  # notnull flag
                col_type = col_info[2]  # type string
                if col_notnull or col_type.upper() == "INTEGER":
                    # Re-query table info to include any columns added in the previous steps
                    rows = conn.execute(text("PRAGMA table_info(auxiliary_metadata)"))
                    columns = {row[1]: row for row in rows}
                    old_col_names = list(columns.keys())
                    conn.execute(
                        text(
                            "ALTER TABLE auxiliary_metadata "
                            "RENAME TO _auxiliary_metadata_old"
                        )
                    )
                    conn.commit()
                    Base.metadata.create_all(self.engine)
                    new_rows = conn.execute(
                        text("PRAGMA table_info(auxiliary_metadata)")
                    )
                    new_col_set = {row[1] for row in new_rows}
                    shared = [c for c in old_col_names if c in new_col_set]
                    select_exprs = []
                    for col in shared:
                        if col == "published_file_id":
                            select_exprs.append(
                                "CASE WHEN published_file_id IN (-1, '-1') "
                                "THEN NULL "
                                "ELSE CAST(published_file_id AS TEXT) END"
                            )
                        else:
                            select_exprs.append(col)
                    col_list = ", ".join(shared)
                    select_list = ", ".join(select_exprs)
                    conn.execute(
                        text(
                            f"INSERT INTO auxiliary_metadata ({col_list}) "
                            f"SELECT {select_list} FROM _auxiliary_metadata_old"
                        )
                    )
                    conn.execute(text("DROP TABLE _auxiliary_metadata_old"))
                    logger.info(
                        "Migrated auxiliary_metadata: "
                        "published_file_id NOT NULL INTEGER -> nullable TEXT"
                    )

            conn.commit()

    @classmethod
    def get_or_create_cached_instance(cls, db_path: Path) -> AuxMetadataController:
        """
        Get or create a cached instance of the controller.
        This cached controller is only for the specified db_path.
        """
        if db_path not in cls._instances:
            cls._instances[db_path] = cls(db_path)
        return cls._instances[db_path]

    @staticmethod
    def update(
        session: Session, item_path: Path | str, **kwargs: Any
    ) -> AuxMetadataEntry | None:
        """
        Update an aux metadata entry by the mod path.

        :param session: The database session.
        :type session: Session
        :param item_path: The key path.
        :type item_path: Path | str
        :param kwargs: The fields to update.
        :return: The updated aux metadata entry if found, otherwise None.
        :rtype: AuxMetadataEntry | None
        """
        if isinstance(item_path, Path):
            item_path = str(item_path)

        entry = AuxMetadataController.get(session, item_path)
        if entry is None:
            return None

        for key, value in kwargs.items():
            setattr(entry, key, value)

        try:
            session.commit()
        except Exception as e:
            session.rollback()
            logger.exception(f"Failed to update aux metadata entry: {e}")
            raise

        return entry

    @staticmethod
    def prepare_entries(
        session: Session,
        item_paths: list[str],
        chunk_size: int = 500,
        mark_current: bool = True,
    ) -> dict[str, AuxMetadataEntry]:
        """
        Make sure every path has an entry marked not outdated, then load them all.

        Does the work of one ``get_or_create`` plus ``update(outdated=False)`` per
        path in a few bulk statements and a single commit. The loaded entries
        (with tags) are answered from the session's memory by later ``get``
        calls, as long as the caller keeps the returned dict alive: the
        session itself only holds weak references.

        :param session: The database session to load the entries into.
        :param item_paths: The mod paths to prepare.
        :param chunk_size: Paths per ``IN`` clause, kept under SQLite's limit.
        :param mark_current: Clear the ``outdated`` flag on the entries.
        :return: The entries by path.
        """
        paths = list(dict.fromkeys(item_paths))
        chunks = [paths[i : i + chunk_size] for i in range(0, len(paths), chunk_size)]
        try:
            existing: set[str] = set()
            for chunk in chunks:
                existing.update(
                    session.scalars(
                        select(AuxMetadataEntry.path).where(
                            AuxMetadataEntry.path.in_(chunk)
                        )
                    )
                )
            session.add_all(
                AuxMetadataEntry(path=path) for path in paths if path not in existing
            )
            session.flush()
            for chunk in chunks if mark_current else []:
                session.execute(
                    update(AuxMetadataEntry)
                    .where(AuxMetadataEntry.path.in_(chunk))
                    .where(AuxMetadataEntry.outdated.is_(True))
                    .values(outdated=False)
                    .execution_options(synchronize_session=False)
                )
            session.commit()
        except Exception as e:
            session.rollback()
            logger.exception(f"Failed to prepare aux metadata entries: {e}")
        entries: dict[str, AuxMetadataEntry] = {}
        for chunk in chunks:
            for entry in session.scalars(
                select(AuxMetadataEntry)
                .where(AuxMetadataEntry.path.in_(chunk))
                .options(selectinload(AuxMetadataEntry.tags))
            ):
                entries[entry.path] = entry
        return entries

    @staticmethod
    def get(session: Session, item_path: Path | str) -> AuxMetadataEntry | None:
        """Get an aux metadata entry by the key path.

        :param session: The database session.
        :type session: Session
        :param item_path: The key path.
        :type item_path: Path | str
        :return: The aux metadata entry if found, otherwise None.
        :rtype: AuxMetadataEntry | None
        """
        if isinstance(item_path, Path):
            item_path = str(item_path)

        # Primary key lookup: answered from the session's identity map when the
        # entry is already loaded, otherwise a single SELECT.
        return session.get(AuxMetadataEntry, item_path)

    @staticmethod
    def get_or_create(session: Session, item_path: Path | str) -> AuxMetadataEntry:
        """Get or create an aux metadata entry by the key path.

        :param session: The database session.
        :type session: Session
        :param item_path: The key path.
        :type item_path: Path | str
        :return: The aux metadata entry.
        :rtype: AuxMetadataEntry
        """

        if isinstance(item_path, Path):
            item_path = str(item_path)

        entry = AuxMetadataController.get(session, item_path)

        if entry is None:
            entry = AuxMetadataEntry(path=item_path)
            try:
                with session.begin_nested():
                    session.add(entry)
                    session.flush()
            except IntegrityError:
                session.rollback()
                # Query again to get the existing entry
                entry = AuxMetadataController.get(session, item_path)
                if entry is None:
                    logger.error(
                        f"Failed to create or retrieve aux metadata entry for path: {item_path}"
                    )
                    raise RuntimeError(
                        f"Failed to create or retrieve aux metadata entry for path: {item_path}"
                    )
            except Exception as e:
                session.rollback()
                logger.exception(f"Failed to create new aux metadata entry: {e}")
                raise

        return entry

    @staticmethod
    def get_value_equals(
        session: Session, key: str, value: str
    ) -> list[AuxMetadataEntry]:
        """Get aux metadata entries where the key equals the value.

        :param session: The database session.
        :type session: Session
        :param key: The key to search for.
        :type key: str
        :param value: The value to search for.
        :type value: str
        :return: A list of aux metadata entries.
        :rtype: list[AuxMetadataEntry
        """
        return (
            session.query(AuxMetadataEntry)
            .filter(getattr(AuxMetadataEntry, key) == value)
            .all()
        )

    @staticmethod
    def query(session: Session, query: str) -> list[AuxMetadataEntry]:
        """Query the aux metadata entries.

        :param session: The database session.
        :type session: Session
        :param query: The query string.
        :type query: str
        :return: A list of aux metadata entries.
        :rtype: list[AuxMetadataEntry]
        """
        result = session.execute(text(query)).all()
        return [AuxMetadataEntry(**row._mapping) for row in result]

    @staticmethod
    def add(
        session: Session, item: AuxMetadataEntry | Iterable[AuxMetadataEntry]
    ) -> None:
        """Add an aux metadata entry or entries to the database.

        :param session: The database session.
        :type session: Session
        :param item: The aux metadata entry or entries to add.
        :type item: AuxMetadataEntry | Iterable[AuxMetadataEntry]
        """
        if isinstance(item, AuxMetadataEntry):
            session.add(item)
        else:
            session.add_all(item)

        session.commit()

    @staticmethod
    def delete(session: Session, *paths: Path) -> None:
        """Delete mod(s) from database."""

        for path in paths:
            session.query(AuxMetadataEntry).filter(
                AuxMetadataEntry.path == str(path)
            ).delete()

        session.commit()

    def reset(self) -> None:
        """Reset the database by dropping all tables and recreating them."""
        Base.metadata.drop_all(self.engine)
        Base.metadata.create_all(self.engine)

    @staticmethod
    def update_from_acf(session: Session, acf_path: Path, mod_type: ModType) -> None:
        """Update the aux metadata from an ACF file.

        :param session: The database session.
        :type session: Session
        :param acf_path: The path to the ACF file.
        :type acf_path: Path
        :param mod_type: The mod type.
        :type mod_type: ModType
        """
        if not acf_path.exists():
            logger.warning(f".acf file not found at {acf_path}.")
            return

        try:
            acf_data = acf_to_dict(str(acf_path))
        except Exception as e:
            logger.error(f"Error reading .acf file at {acf_path}: {e}")
            return

        workshop_items = {
            published_file_id: data
            for published_file_id, data in acf_data.get("AppWorkshop", {})
            .get("WorkshopItemDetails", {})
            .items()
        }

        entries = (
            session.query(AuxMetadataEntry)
            .filter(
                AuxMetadataEntry.published_file_id.in_(workshop_items.keys()),
                AuxMetadataEntry.type == str(mod_type),
            )
            .all()
        )

        for entry in entries:
            data = workshop_items.get(str(entry.published_file_id), None)
            if data is None:
                continue

            entry.acf_time_updated = data.get("timeupdated", -1)
            entry.acf_time_touched = data.get("timetouched", -1)

        session.commit()
