"""Persistent frozen roster snapshots for the unloading shift block."""
from psycopg.types.json import Jsonb


def get(conn, run_id):
    return conn.execute(
        "SELECT run_id, state, status, issued_by, issued_at, version, created_at, updated_at "
        "FROM unload_rosters WHERE run_id=%s",
        (run_id,),
    ).fetchone()


def insert_issued(conn, run_id, state, actor_id):
    """Insert the first issued snapshot; a racing retry keeps the original."""
    return conn.execute(
        """INSERT INTO unload_rosters(run_id, state, status, issued_by)
           VALUES (%s, %s, 'issued', %s)
           ON CONFLICT (run_id) DO NOTHING
           RETURNING run_id, version""",
        (run_id, Jsonb(state), actor_id),
    ).fetchone()


def save_state(conn, run_id, state):
    return conn.execute(
        """UPDATE unload_rosters
           SET state=%s, version=version+1, updated_at=now()
           WHERE run_id=%s
           RETURNING run_id, version""",
        (Jsonb(state), run_id),
    ).fetchone()
