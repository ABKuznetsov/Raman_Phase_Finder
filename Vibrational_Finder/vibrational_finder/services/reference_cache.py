from __future__ import annotations

from contextlib import closing
from pathlib import Path
import json
import math
from numbers import Real
import sqlite3
import time

from . import band_index

from vibrational_finder.core.chemistry import parse_formula_elements
from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import CandidateRecord, SignalKind
from vibrational_finder.models import ReferenceBandSet, SpectralBand


def _read_only_index(path: Path) -> sqlite3.Connection:
    # SQLite's mode=ro can still create -wal/-shm sidecars. Native indexes
    # use the default rollback journal. Refuse WAL rather than reading a
    # stale main DB snapshot while ignoring uncheckpointed transactions.
    with path.open("rb") as file:
        header = file.read(20)
    if header.startswith(b"SQLite format 3\x00") and 2 in header[18:20]:
        raise sqlite3.OperationalError("WAL indexes are not opened by the read-only reference browser.")
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.25)
    db.execute("PRAGMA mmap_size=134217728")
    return db


class ReferenceSpectrumCache:
    def __init__(self, root: str | Path, *, read_only: bool = False, native: bool = False) -> None:
        self.root = Path(root)
        self.index_path = self.root / "reference_index.sqlite"
        self._read_only = read_only
        self._native = native
        if not read_only:
            self.root.mkdir(parents=True, exist_ok=True)
            self._ensure_schema()

    def upsert_records(self, records: list[CandidateRecord]) -> None:
        with closing(self._connect()) as connection, connection:
            for record in records:
                self._upsert(connection, record)

    @property
    def _band_table(self):
        return "band_cards" if self._native else "reference_bands"

    def clear_source(self, source: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                f"delete from {self._band_table} where reference_key in "
                "(select key from reference_spectra where source = ?)",
                (source,),
            )
            connection.execute("delete from reference_spectra where source = ?", (source,))

    def clear_archive(self, archive: str) -> None:
        self.replace_archive(archive, [])

    def replace_archive(self, archive: str, records: list[CandidateRecord]) -> None:
        """Invalidate only this package's old bands and replace its cards together."""
        with closing(self._connect()) as connection, connection:
            connection.execute(
                f"delete from {self._band_table} where reference_key in "
                "(select key from reference_spectra where json_extract(metadata_json, '$.archive') = ?)",
                (archive,),
            )
            connection.execute(
                "delete from reference_spectra where json_extract(metadata_json, '$.archive') = ?",
                (archive,),
            )

            for record in records:
                self._upsert(connection, record)

    def delete_keys(self, keys: set[str] | list[str]) -> None:
        selected = [key for key in keys if key]
        if not selected:
            return
        placeholders = ", ".join("?" for _ in selected)
        with closing(self._connect()) as connection, connection:
            connection.execute(f"delete from {self._band_table} where reference_key in ({placeholders})", selected)
            connection.execute(f"delete from reference_spectra where key in ({placeholders})", selected)

    def size_bytes(self) -> int:
        try:
            return self.index_path.stat().st_size
        except OSError:
            return 0

    @staticmethod
    def count_existing_records(path: Path, *, source: str, kind: SignalKind) -> int:
        """Count cards without constructing, refreshing, or modifying an index."""
        if not path.is_file():
            return 0
        sql = "select count(*) from reference_spectra where source = ?"
        params = [source]
        if kind != SignalKind.UNKNOWN:
            sql += " and kind in (?, ?)"
            params.extend((kind.value, SignalKind.UNKNOWN.value))
        with closing(_read_only_index(path)) as connection:
            return int(connection.execute(sql, params).fetchone()[0])

    def upsert_band_set(self, reference_key: str, band_set: ReferenceBandSet, recipe_version: str) -> None:
        with closing(self._connect()) as connection, connection:
            self._upsert_band_set(connection, reference_key, band_set, recipe_version)

    def needs_profiles(self, source, recipe):
        with closing(self._connect()) as db:
            if not self._has_axes(db) or not band_index.installed(db):
                return True
            return db.execute("""
                select 1 from reference_spectra r
                where r.source=? and r.kind=? and exists (
                    select 1 from reference_bands b where b.reference_key=r.key and b.band_index=0 and b.recipe_version=?)
                and not exists (select 1 from reference_profiles p where p.reference_key=r.key and axis_id is not null)
                limit 1
            """, (source, SignalKind.RAMAN.value, recipe)).fetchone() is not None

    @staticmethod
    def _has_axes(db):
        return db.execute("select 1 from sqlite_master where type='table' and name='profile_axes'").fetchone()

    @staticmethod
    def _write_profiles(db, packed, recipe=None):
        for key, stamp, digest, data, fingerprint, grid in packed:
            if recipe is not None and not db.execute(
                    "select 1 from reference_bands where reference_key=? and band_index=0 and recipe_version=?",
                    (key, recipe)).fetchone():
                continue
            db.execute("""insert into profile_axes(fingerprint, data) values(?,?)
                          on conflict(fingerprint) do update set data=excluded.data
                          where profile_axes.data != excluded.data""", (fingerprint, grid))
            db.execute("""insert into reference_profiles(reference_key, stamp, digest, data, axis_id)
                          select ?,?,?,?,id from profile_axes where fingerprint=?
                          on conflict(reference_key) do update set stamp=excluded.stamp,
                          digest=excluded.digest, data=excluded.data, axis_id=excluded.axis_id""",
                       (key, stamp, digest, data, fingerprint))

    def backfill_profiles(self, rows, recipe):
        from .profile_codec import packed_rows
        packed = list(packed_rows(rows))
        with closing(self._connect()) as db, db:
            self._write_profiles(db, packed, recipe)

    def compact(self):
        with closing(self._connect()) as db:
            db.execute("delete from profile_axes where id not in "
                       "(select axis_id from reference_profiles where axis_id is not null)")
            if self._native:
                db.execute("delete from band_recipes where id not in (select recipe from band_values)")
            db.commit()
            if db.execute("pragma freelist_count").fetchone()[0] > db.execute("pragma page_count").fetchone()[0] // 8:
                db.execute("vacuum")

    def profile_stamps(self):
        with closing(self._connect()) as db:
            return dict(db.execute("select reference_key, stamp from reference_profiles where axis_id is not null"))

    def profile_rows(self, keys):
        placeholders = ",".join("?" for _ in keys)
        with closing(self._connect()) as db:
            if not self._has_axes(db):
                return db.execute(f"select reference_key,stamp,digest,data from reference_profiles "
                                  f"where reference_key in ({placeholders})", keys).fetchall()
            from .profile_codec import restore
            return list(restore(db.execute(f"""
                select p.reference_key,p.stamp,p.digest,p.data,p.axis_id,a.data
                from reference_profiles p left join profile_axes a on a.id=p.axis_id
                where p.reference_key in ({placeholders}) order by p.axis_id""", keys)))

    def upsert_band_sets(
        self,
        items: list[tuple[str, ReferenceBandSet]],
        recipe_version: str, *, profiles=(),
    ) -> None:
        if profiles:
            from .profile_codec import packed_rows
            profiles = list(packed_rows(profiles))
        self.commit_index_batch(items, recipe_version, profiles)

    def commit_index_batch(self, items, recipe_version, profiles):
        """Commit bands and their losslessly encoded native profiles together."""
        with closing(self._connect()) as connection, connection:
            if profiles:
                self._write_profiles(connection, profiles)
            for reference_key, band_set in items:
                self._upsert_band_set(connection, reference_key, band_set, recipe_version)

    def _upsert_band_set(
        self,
        connection: sqlite3.Connection,
        reference_key: str,
        band_set: ReferenceBandSet,
        recipe_version: str,
    ) -> None:
        if self._native:
            band_index.store(connection, reference_key, band_set, recipe_version)
            return
        connection.execute("delete from reference_bands where reference_key = ?", (reference_key,))
        connection.executemany(
            """
            insert into reference_bands(
                reference_key, band_index, position, intensity, width, prominence,
                assignment, symmetry, confidence, origin, extraction_method,
                processing_json, recipe_version
            ) values(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    reference_key,
                    index,
                    float(band.position),
                    float(band.intensity),
                    float(band.width),
                    float(band.prominence),
                    band.assignment,
                    band.symmetry,
                    float(band.confidence),
                    band_set.origin,
                    band_set.extraction_method,
                    json.dumps(band_set.processing_recipe, ensure_ascii=True, sort_keys=True),
                    recipe_version,
                )
                for index, band in enumerate(band_set.bands)
            ],
        )

    def load_band_set(self, reference_key: str, recipe_version: str = "") -> ReferenceBandSet | None:
        if self._read_only and not self.index_path.is_file():
            return None
        return self.load_band_sets([reference_key], recipe_version).get(reference_key)

    def load_band_sets(self, reference_keys: list[str], recipe_version: str = "") -> dict[str, ReferenceBandSet]:
        keys = list(dict.fromkeys(key for key in reference_keys if key))
        if not keys:
            return {}
        placeholders = ", ".join("?" for _ in keys)
        where = [f"reference_key in ({placeholders})"]
        params: list[object] = list(keys)
        if recipe_version:
            # A library usually has one recipe. Exclude its low-selectivity index
            # so SQLite seeks the requested keys instead of scanning every band per batch.
            where.append("+recipe_version = ?")
            params.append(recipe_version)
        with closing(self._connect()) as connection, connection:
            # Stream rows in index order. Avoid a second list of sqlite.Row objects
            # and decode the processing recipe just once per card.
            connection.row_factory = None
            rows = connection.execute(
                f"""
                select reference_key, position, intensity, width, prominence, assignment,
                       symmetry, confidence, origin, extraction_method, processing_json
                from reference_bands
                where {' and '.join(where)}
                order by reference_key, band_index
                """, params)
            result = {}
            for key, pos, height, width, prom, assignment, symmetry, confidence, origin, method, raw in rows:
                if key not in result:
                    try:
                        processing = json.loads(raw or "{}")
                    except json.JSONDecodeError:
                        processing = {}
                    result[key] = ReferenceBandSet(bands=[], origin=origin, extraction_method=method,
                                                   processing_recipe=processing)
                result[key].bands.append(SpectralBand(
                    position=float(pos), intensity=float(height), width=float(width),
                    prominence=float(prom), assignment=assignment, symmetry=symmetry,
                    confidence=float(confidence)))
        return result

    def indexed_band_reference_count(self, source: str = "", recipe_version: str = "") -> int:
        where = ["1 = 1"]
        params: list[object] = []
        if source:
            where.append("r.source = ?")
            params.append(source)
        if recipe_version:
            where.append("b.recipe_version = ?")
            params.append(recipe_version)
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                f"""
                select count(distinct b.reference_key)
                from reference_bands b
                join reference_spectra r on r.key = b.reference_key
                where {' and '.join(where)}
                """,
                params,
            ).fetchone()
        return int(row[0] if row else 0)

    def indexed_band_count(self, source: str = "", recipe_version: str = "") -> int:
        where = ["1 = 1"]
        params: list[object] = []
        if source:
            where.append("r.source = ?")
            params.append(source)
        if recipe_version:
            where.append("b.recipe_version = ?")
            params.append(recipe_version)
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                f"""
                select count(*)
                from reference_bands b
                join reference_spectra r on r.key = b.reference_key
                where {' and '.join(where)}
                """,
                params,
            ).fetchone()
        return int(row[0] if row else 0)

    def indexed_band_keys(self, source: str = "", recipe_version: str = "") -> set[str]:
        where = ["1 = 1"]
        params: list[object] = []
        if source:
            where.append("r.source = ?")
            params.append(source)
        if recipe_version:
            where.append("b.recipe_version = ?")
            params.append(recipe_version)
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                f"""
                select distinct b.reference_key
                from reference_bands b
                join reference_spectra r on r.key = b.reference_key
                where {' and '.join(where)}
                """,
                params,
            ).fetchall()
        return {str(row[0]) for row in rows}

    def clear_band_index(self, source: str = "") -> None:
        with closing(self._connect()) as connection, connection:
            if source:
                connection.execute("delete from reference_profiles where reference_key in "
                                   "(select key from reference_spectra where source = ?)", (source,))
                connection.execute(
                    f"delete from {self._band_table} where reference_key in "
                    "(select key from reference_spectra where source = ?)",
                    (source,),
                )
            else:
                connection.execute(f"delete from {self._band_table}")
                connection.execute("delete from reference_profiles")

    def search_by_bands(
        self,
        query: SourceQuery,
        positions: list[float],
        *,
        tolerance_cm1: float = 20.0,
        sources: list[str] | None = None,
        recipe_version: str = "",
        limit: int = 200,
    ) -> list[CandidateRecord]:
        finite_positions = [
            float(position)
            for position in positions
            if isinstance(position, Real) and math.isfinite(float(position))
        ]
        if not finite_positions:
            return self.search(query, sources=sources, limit=limit)
        selected_positions = finite_positions[:80]
        where = ["1 = 1"]
        params: list[object] = []
        if query.kind != SignalKind.UNKNOWN:
            where.append("(r.kind = ? or r.kind = ?)")
            params.extend([query.kind.value, SignalKind.UNKNOWN.value])
        allowed_sources = [source for source in sources or [] if source]
        if allowed_sources:
            placeholders = ", ".join("?" for _ in allowed_sources)
            where.append(f"r.source in ({placeholders})")
            params.extend(allowed_sources)
        self._add_chemistry_filters(query, "r.elements", where, params)
        text = query.text.strip().lower()
        if text:
            like_text = f"%{text}%"
            where.append(
                "(lower(r.entry_id) like ? or lower(r.name) like ? or "
                "lower(r.formula) like ? or lower(r.metadata_json) like ?)"
            )
            params.extend([like_text, like_text, like_text, like_text])
        if recipe_version:
            where.append("b.recipe_version = ?")
            params.append(recipe_version)
        query_band_sql = " union all ".join("select ? as query_index, ? as query_position" for _ in selected_positions)
        query_band_params: list[object] = []
        for index, position in enumerate(selected_positions):
            query_band_params.extend([index, position])
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                f"""
                with query_bands as ({query_band_sql})
                select r.key, r.source, r.entry_id, r.name, r.formula, r.kind, r.metadata_json,
                       count(distinct q.query_index) as observed_hits,
                       count(distinct b.band_index) as band_hits,
                       min(abs(b.position - q.query_position)) as best_delta
                from reference_spectra r
                join reference_bands b on b.reference_key = r.key
                join query_bands q
                  on b.position between q.query_position - ? and q.query_position + ?
                where {' and '.join(where)}
                group by r.key
                order by observed_hits desc, band_hits desc, best_delta asc, r.updated_at desc
                limit ?
                """,
                (*query_band_params, tolerance_cm1, tolerance_cm1, *params, limit),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def indexed_count(self, kind: SignalKind | None = None, source: str = "") -> int:
        if self._read_only and not self.index_path.is_file():
            return 0
        where = ["1 = 1"]
        params: list[object] = []
        if kind is not None and kind != SignalKind.UNKNOWN:
            where.append("kind = ?")
            params.append(kind.value)
        if source:
            where.append("source = ?")
            params.append(source)
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                f"select count(*) from reference_spectra where {' and '.join(where)}",
                params,
            ).fetchone()
        return int(row[0] if row else 0)

    @staticmethod
    def _add_chemistry_filters(
        query: SourceQuery, column: str, where: list[str], params: list[object],
    ) -> None:
        if query.excluded_elements:
            where.append(f"{column} <> ''")
        for elements, comparison in (
            (parse_formula_elements(query.formula) | query.required_elements, "> 0"),
            (query.excluded_elements, "= 0"),
        ):
            for element in sorted(elements):
                where.append(f"instr(' ' || {column} || ' ', ?) {comparison}")
                params.append(f" {element} ")

    def find_record(self, key: str, *, source: str) -> CandidateRecord | None:
        """Read one exact key within a source without opening an archive."""
        if self._read_only and not self.index_path.is_file():
            return None
        with closing(self._connect()) as connection:
            row = connection.execute(
                "select key, source, entry_id, name, formula, kind, metadata_json "
                "from reference_spectra where key = ? and source = ?",
                (key, source),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def search(self, query: SourceQuery, sources: list[str] | None = None, limit: int = 2000) -> list[CandidateRecord]:
        if self._read_only and not self.index_path.is_file():
            return []
        text = query.text.strip().lower()
        where = ["1 = 1"]
        params: list[object] = []
        if query.kind != SignalKind.UNKNOWN:
            where.append("(kind = ? or kind = ?)")
            params.extend([query.kind.value, SignalKind.UNKNOWN.value])
        allowed_sources = [source for source in sources or [] if source]
        if allowed_sources:
            placeholders = ", ".join("?" for _ in allowed_sources)
            where.append(f"source in ({placeholders})")
            params.extend(allowed_sources)
        self._add_chemistry_filters(query, "elements", where, params)
        if text:
            like_text = f"%{text}%"
            order_clause = (
                "case "
                "when lower(name) = ? then 0 "
                "when lower(entry_id) = ? then 1 "
                "when lower(formula) = ? then 2 "
                "when lower(name) like ? then 3 "
                "when lower(entry_id) like ? then 4 "
                "when lower(formula) like ? then 5 "
                "else 6 end, updated_at desc"
            )
            order_params: list[object] = [text, text, text, like_text, like_text, like_text]
            where.append(
                "("
                "lower(entry_id) like ? or "
                "lower(name) like ? or "
                "lower(formula) like ? or "
                "lower(source) like ? or "
                "lower(metadata_json) like ?"
                ")"
            )
            params.extend([like_text, like_text, like_text, like_text, like_text])
        else:
            order_clause = "updated_at desc"
            order_params = []
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                f"""
                select key, source, entry_id, name, formula, kind, metadata_json
                from reference_spectra
                where {" and ".join(where)}
                order by {order_clause}
                limit ?
                """,
                (*params, *order_params, limit),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def _upsert(self, connection: sqlite3.Connection, record: CandidateRecord) -> None:
        metadata_json = json.dumps(record.metadata, ensure_ascii=True, sort_keys=True)
        elements = " ".join(sorted(parse_formula_elements(record.formula)))
        connection.execute(
            """
            insert into reference_spectra(
                key, source, entry_id, name, formula, kind, metadata_json, elements, updated_at
            )
            values(?, ?, ?, ?, ?, ?, ?, ?, ?)
            on conflict(key) do update set
                source = excluded.source,
                entry_id = excluded.entry_id,
                name = excluded.name,
                formula = excluded.formula,
                kind = excluded.kind,
                metadata_json = excluded.metadata_json,
                elements = excluded.elements,
                updated_at = excluded.updated_at
            """,
            (
                record.key,
                record.source,
                record.entry_id,
                record.name,
                record.formula,
                record.kind.value,
                metadata_json,
                elements,
                time.time(),
            ),
        )

    def _row_to_record(self, row: sqlite3.Row) -> CandidateRecord:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        return CandidateRecord(
            key=row["key"],
            source=row["source"],
            entry_id=row["entry_id"],
            name=row["name"],
            formula=row["formula"],
            kind=SignalKind(row["kind"]),
            metadata=metadata,
        )

    def _ensure_schema(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                create table if not exists reference_spectra (
                    key text primary key,
                    source text not null default '',
                    entry_id text not null default '',
                    name text not null default '',
                    formula text not null default '',
                    kind text not null default 'unknown',
                    metadata_json text not null default '{}',
                    elements text not null default '',
                    updated_at real not null
                )
                """
            )
            connection.execute("""create table if not exists reference_profiles (
                reference_key text primary key, stamp blob not null, digest blob not null, data blob not null)""")
            if not self._has_axes(connection):
                connection.execute("begin immediate")
                if not self._has_axes(connection):
                    connection.execute("alter table reference_profiles add column axis_id integer")
                    connection.execute("""create table profile_axes(
                        id integer primary key, fingerprint blob unique not null, data blob not null)""")
                connection.commit()
            connection.execute("""create trigger if not exists remove_reference_profile
                after delete on reference_spectra begin
                    delete from reference_profiles where reference_key = old.key;
                end""")
            connection.execute("create index if not exists idx_reference_source on reference_spectra(source)")
            connection.execute("create index if not exists idx_reference_kind on reference_spectra(kind)")
            connection.execute("create index if not exists idx_reference_elements on reference_spectra(elements)")
            self._native = self._native or band_index.installed(connection)
            if self._native:
                band_index.install(connection)
                return
            connection.execute(
                """
                create table if not exists reference_bands (
                    reference_key text not null,
                    band_index integer not null,
                    position real not null,
                    intensity real not null default 0,
                    width real not null default 0,
                    prominence real not null default 0,
                    assignment text not null default '',
                    symmetry text not null default '',
                    confidence real not null default 1,
                    origin text not null default 'experimental',
                    extraction_method text not null default '',
                    processing_json text not null default '{}',
                    recipe_version text not null default '',
                    primary key(reference_key, band_index)
                )
                """
            )
            connection.execute("create index if not exists idx_reference_bands_key on reference_bands(reference_key)")
            connection.execute("create index if not exists idx_reference_bands_position on reference_bands(position)")
            connection.execute("create index if not exists idx_reference_bands_recipe on reference_bands(recipe_version)")

    def _connect(self) -> sqlite3.Connection:
        if self._read_only:
            connection = _read_only_index(self.index_path)
        else:
            self.root.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.index_path)
        connection.row_factory = sqlite3.Row
        return connection
