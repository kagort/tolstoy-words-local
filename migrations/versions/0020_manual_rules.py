"""Snapshot existing corrections against active texts in personal schemas."""
import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    previous = conn.scalar(sa.text("SHOW search_path"))
    schemas = list(conn.scalars(sa.text(
        "SELECT nspname FROM pg_namespace WHERE nspname ~ '^account_data_[0-9a-f]{32}$'")))
    for schema in ["public", *schemas]:
        conn.execute(sa.text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})
        op.execute("""CREATE TABLE manual_rules (
            text_id integer REFERENCES texts(id) ON DELETE CASCADE,
            scope varchar(32), kind varchar(16), norm text, corpus_id integer,
            map_id varchar(32) REFERENCES custom_maps(id) ON DELETE CASCADE, value jsonb NOT NULL,
            PRIMARY KEY(text_id,scope,kind,norm),
            FOREIGN KEY(corpus_id,text_id) REFERENCES corpus_texts(corpus_id,text_id) ON DELETE CASCADE)""")
        op.execute("CREATE INDEX ix_manual_rules_corpus_id ON manual_rules(corpus_id)")
        op.execute("CREATE INDEX ix_manual_rules_map_id ON manual_rules(map_id)")
        if schema == "public":
            continue
        active = "t.created_at > now() - interval '72 hours'"
        op.execute(f"""INSERT INTO manual_rules(text_id,scope,kind,norm,value)
            SELECT t.id,'all','name',o.norm,jsonb_strip_nulls(jsonb_build_object(
              'etype',o.etype,'hidden',o.hidden,'canonical',o.canonical))
            FROM texts t CROSS JOIN entity_overrides o WHERE {active}
            AND o.created_at > now() - interval '72 hours'""")
        op.execute(f"""INSERT INTO manual_rules(text_id,scope,kind,norm,value)
            SELECT DISTINCT ON (t.id,a.text_id,a.norm) t.id,
              CASE WHEN a.text_id IS NULL THEN 'all' ELSE 'text' END,
              'name',a.norm,jsonb_build_object('canonical',a.canonical)
            FROM texts t JOIN entity_aliases a ON a.text_id IS NULL OR a.text_id=t.id
            WHERE {active} AND a.created_at > now() - interval '72 hours'
            ORDER BY t.id,a.text_id,a.norm,a.id DESC
            ON CONFLICT(text_id,scope,kind,norm) DO UPDATE SET value=manual_rules.value || excluded.value""")
        op.execute(f"""INSERT INTO manual_rules(text_id,scope,kind,norm,value)
            SELECT t.id,'all','place',p.norm,to_jsonb(p)-'updated_at'-'norm'
            FROM texts t CROSS JOIN places p WHERE {active} AND p.updated_at > now() - interval '72 hours'""")
        op.execute(f"""INSERT INTO manual_rules(text_id,scope,kind,norm,value,map_id)
            SELECT t.id,'all','image',m.id,'{{}}',m.id FROM texts t CROSS JOIN custom_maps m
            WHERE {active} AND m.updated_at > now() - interval '72 hours'""")
        for kind, table, value, image in [
            ("map", "map_pins", "jsonb_build_object('map_id',p.map_id)", "p.map_id"),
            ("epoch", "epoch_pins", "jsonb_build_object('year',p.year,'layer',p.layer)", "NULL")]:
            op.execute(f"""INSERT INTO manual_rules(text_id,scope,kind,norm,value,corpus_id,map_id)
                SELECT t.id,CASE WHEN p.corpus_id IS NULL THEN 'text' ELSE 'corpus:'||p.corpus_id END,
                  '{kind}','',{value},p.corpus_id,{image}
                FROM {table} p JOIN texts t ON p.text_id=t.id OR EXISTS(
                  SELECT 1 FROM corpus_texts c WHERE c.text_id=t.id AND c.corpus_id=p.corpus_id)
                WHERE {active}""")
        for table in ("entity_overrides", "entity_aliases", "places", "map_pins", "epoch_pins"):
            op.execute(f"DELETE FROM {table}")
        op.execute("DELETE FROM custom_maps WHERE NOT EXISTS (SELECT 1 FROM manual_rules r WHERE r.map_id=custom_maps.id AND r.kind='image')")
    conn.execute(sa.text("SELECT set_config('search_path', :path, true)"), {"path": previous})


def downgrade():
    raise RuntimeError("Restore the pre-0020 backup to preserve per-corpus corrections.")
