"""Compact SQLite layout for native archives; preserve the reference_bands read interface."""
import json


def installed(db):
    return db.execute("select 1 from sqlite_master where type='table' and name='band_cards'").fetchone() is not None


def install(db):
    if installed(db):
        return
    db.execute("begin immediate")
    if installed(db):
        return
    db.execute("create table band_cards(id integer primary key, reference_key text unique not null)")
    db.execute("""create table band_recipes(id integer primary key, origin text not null,
        extraction_method text not null, processing_json text not null, recipe_version text not null,
        unique(origin, extraction_method, processing_json, recipe_version))""")
    db.execute("""create table band_values(card integer not null, band_index integer not null,
        position real not null, intensity real not null, width real not null, prominence real not null,
        assignment text not null, symmetry text not null, confidence real not null, recipe integer not null,
        primary key(card, band_index)) without rowid""")
    if db.execute("select 1 from sqlite_master where name='reference_bands' and type='table'").fetchone():
        db.execute("insert into band_cards(reference_key) select distinct reference_key from reference_bands")
        db.execute("""insert into band_recipes(origin, extraction_method, processing_json, recipe_version)
            select distinct origin, extraction_method, processing_json, recipe_version from reference_bands""")
        db.execute("""insert into band_values
            select c.id, b.band_index, b.position, b.intensity, b.width, b.prominence, b.assignment,
                   b.symmetry, b.confidence, r.id from reference_bands b
            join band_cards c using(reference_key)
            join band_recipes r using(origin, extraction_method, processing_json, recipe_version)""")
        if db.execute("select count(*) from reference_bands").fetchone()[0] != db.execute(
                "select count(*) from band_values").fetchone()[0]:
            raise ValueError("Incomplete band index conversion")
        db.execute("drop table reference_bands")
    db.execute("create index bands_by_position on band_values(position)")
    db.execute("""create trigger remove_card_bands after delete on band_cards begin
        delete from band_values where card=old.id;
        end""")
    db.execute("""create view reference_bands as
        select c.reference_key, b.band_index, b.position, b.intensity, b.width, b.prominence,
               b.assignment, b.symmetry, b.confidence, r.origin, r.extraction_method,
               r.processing_json, r.recipe_version
        from band_cards c join band_values b on c.id=b.card join band_recipes r on b.recipe=r.id""")


def store(db, key, band_set, recipe):
    db.execute("delete from band_cards where reference_key=?", (key,))
    if not band_set.bands:
        return
    card = db.execute("insert into band_cards(reference_key) values(?)", (key,)).lastrowid
    meta = (band_set.origin, band_set.extraction_method,
            json.dumps(band_set.processing_recipe, ensure_ascii=True, sort_keys=True), recipe)
    db.execute("""insert or ignore into band_recipes(origin, extraction_method, processing_json, recipe_version)
                  values(?,?,?,?)""", meta)
    rid = db.execute("""select id from band_recipes where origin=? and extraction_method=?
                        and processing_json=? and recipe_version=?""", meta).fetchone()[0]
    db.executemany("insert into band_values values(?,?,?,?,?,?,?,?,?,?)",
                   ((card, i, float(b.position), float(b.intensity), float(b.width), float(b.prominence),
                     b.assignment, b.symmetry, float(b.confidence), rid) for i, b in enumerate(band_set.bands)))
