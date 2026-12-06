"""Engine adapters: one small interface over PostgreSQL (pgvector, VectorChord) and Qdrant.

Every adapter is picklable (it holds only names and option dicts); connections are
opened inside each load-generator process with `connect()`.

Interface
    build(train, opts) -> dict     load base rows if needed, (re)create the ANN index
    connect() -> handle            one per thread
    apply_search(h, params)        per-connection search knobs (ef_search, probes, hnsw_ef ...)
    search(h, q, k) -> list[int]
    insert(h, ids, X) / delete(h, ids)
    stats() -> dict                sizes, live/dead rows, segments
    maintenance() -> dict          reclaim deleted space (VACUUM / wait for optimizer)
"""
from __future__ import annotations

import subprocess
import time

import numpy as np

from .data import BASE_N, DIM

PG_DSN = "postgresql://postgres:lab@localhost:55433/lab"
QD_HOST, QD_GRPC = "localhost", 56335
PG_CONTAINER, QD_CONTAINER = "d21lab-pg", "d21lab-qdrant"
COLLECTION = "items"


def container_mem_mb(name: str) -> float | None:
    """Current memory use of a container as reported by `docker stats` (cgroup, includes page cache)."""
    try:
        out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", name],
                             capture_output=True, text=True, timeout=30).stdout.split("/")[0].strip()
    except Exception:
        return None
    units = {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "B": 1 / 2**20}
    for u, f in units.items():
        if out.endswith(u):
            return round(float(out[: -len(u)]) * f, 1)
    return None


def cgroup_cpu(name: str) -> dict | None:
    """Raw cgroup v2 CPU counters of a container. Diff two readings to get CPU used and throttling."""
    try:
        txt = subprocess.run(["docker", "exec", name, "cat", "/sys/fs/cgroup/cpu.stat"],
                             capture_output=True, text=True, timeout=30).stdout
        return {k: int(v) for k, v in (ln.split() for ln in txt.splitlines() if ln.strip())}
    except Exception:
        return None


def cpu_delta(before: dict | None, after: dict | None, wall_s: float) -> dict:
    """Server cores busy on average, and the share of 100 ms CFS periods that were throttled."""
    if not before or not after:
        return {"server_cores": None, "throttled_pct": None}
    d = {k: after.get(k, 0) - before.get(k, 0) for k in after}
    return {"server_cores": round(d["usage_usec"] / 1e6 / wall_s, 2),
            "throttled_pct": round(100 * d["nr_throttled"] / d["nr_periods"], 1) if d.get("nr_periods") else 0.0}


# --------------------------------------------------------------------------- PostgreSQL
class PgEngine:
    family = "pg"
    container = PG_CONTAINER

    # variant -> (index access method, column expression, operator class, query expression)
    LAYOUT = {
        "pg-hnsw": ("hnsw", "emb", "vector_cosine_ops", "emb <=> %s"),
        "pg-halfvec": ("hnsw", "(emb::halfvec(768))", "halfvec_cosine_ops",
                       "emb::halfvec(768) <=> (%s::vector)::halfvec(768)"),
        "pg-vchordrq": ("vchordrq", "emb", "vector_cosine_ops", "emb <=> %s"),
    }

    def __init__(self, variant: str):
        self.variant = variant
        self.am, self.col, self.ops, self.order = self.LAYOUT[variant]

    # -- connections
    def connect(self, setup: bool = False):
        import psycopg
        from pgvector.psycopg import register_vector

        conn = psycopg.connect(PG_DSN, autocommit=True)
        if setup:                     # the vector type must exist before the adapter can register it
            conn.execute("CREATE EXTENSION IF NOT EXISTS vchord CASCADE")
        register_vector(conn)
        return conn

    def apply_search(self, conn, params: dict) -> None:
        if self.am == "hnsw":
            conn.execute(f"SET hnsw.ef_search = {int(params.get('ef_search', 40))}")
        else:
            conn.execute(f"SET vchordrq.probes = '{int(params.get('probes', 10))}'")
            conn.execute(f"SET vchordrq.epsilon = {float(params.get('epsilon', 1.9))}")

    def search(self, conn, q: np.ndarray, k: int) -> list[int]:
        rows = conn.execute(f"SELECT id FROM items ORDER BY {self.order} LIMIT %s", (q, k),
                            prepare=True, binary=True).fetchall()
        return [r[0] for r in rows]

    def insert(self, conn, ids, X) -> None:
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO items (id, emb) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                            [(int(i), x) for i, x in zip(ids, X)])

    def delete(self, conn, ids) -> None:
        conn.execute("DELETE FROM items WHERE id = ANY(%s)", ([int(i) for i in ids],))

    # -- build
    def _ensure_base(self, conn, train) -> float:
        """(Re)load rows 0..BASE_N-1 unless the table already holds exactly that set."""
        conn.execute("CREATE EXTENSION IF NOT EXISTS vchord CASCADE")
        ok = conn.execute("SELECT to_regclass('items') IS NOT NULL").fetchone()[0]
        if ok:
            n, lo, hi = conn.execute("SELECT count(*), min(id), max(id) FROM items").fetchone()
            if (n, lo, hi) == (BASE_N, 0, BASE_N - 1):
                return 0.0
        t0 = time.perf_counter()
        conn.execute("DROP TABLE IF EXISTS items")
        conn.execute(f"CREATE TABLE items (id bigint PRIMARY KEY, emb vector({DIM}) NOT NULL)")
        with conn.cursor() as cur, cur.copy("COPY items (id, emb) FROM STDIN WITH (FORMAT BINARY)") as cp:
            cp.set_types(["int8", "vector"])
            for i in range(BASE_N):
                cp.write_row((i, np.asarray(train[i])))
        conn.execute("VACUUM ANALYZE items")
        return time.perf_counter() - t0

    def build(self, train, opts: dict) -> dict:
        conn = self.connect(setup=True)
        load_s = self._ensure_base(conn, train)
        conn.execute("DROP INDEX IF EXISTS items_ann")
        if self.am == "hnsw":
            m, efc = int(opts.get("m", 16)), int(opts.get("ef_construction", 64))
            ddl = (f"CREATE INDEX items_ann ON items USING hnsw ({self.col} {self.ops}) "
                   f"WITH (m = {m}, ef_construction = {efc})")
        else:
            lists, threads = int(opts.get("lists", 300)), int(opts.get("build_threads", 4))
            # Cosine: spherical centroids, no residual quantization (residual is for L2).
            ddl = (f"CREATE INDEX items_ann ON items USING vchordrq ({self.col} {self.ops}) WITH (options = $$\n"
                   f"residual_quantization = false\n[build.internal]\nlists = [{lists}]\n"
                   f"spherical_centroids = true\nbuild_threads = {threads}\n$$)")
        t0 = time.perf_counter()
        conn.execute(ddl)
        build_s = time.perf_counter() - t0
        self.apply_search(conn, {})   # vchordrq refuses to plan a query until vchordrq.probes is set
        plan = conn.execute(f"EXPLAIN SELECT id FROM items ORDER BY {self.order} LIMIT 10",
                            (np.asarray(train[0]),)).fetchall()
        uses_index = any("items_ann" in r[0] for r in plan)
        conn.close()
        return {"load_s": round(load_s, 1), "build_s": round(build_s, 1), "plan_uses_index": uses_index,
                **self.stats()}

    # -- observability
    def stats(self) -> dict:
        conn = self.connect()
        conn.execute("SELECT pg_stat_force_next_flush()")
        row = conn.execute(
            "SELECT pg_table_size('items'), coalesce(pg_relation_size(to_regclass('items_ann')), 0), "
            "n_live_tup, n_dead_tup FROM pg_stat_user_tables WHERE relname = 'items'").fetchone()
        conn.close()
        return {"table_mb": round(row[0] / 2**20, 1), "index_mb": round(row[1] / 2**20, 1),
                "live_rows": row[2], "dead_rows": row[3], "mem_mb": container_mem_mb(self.container)}

    def maintenance(self) -> dict:
        conn = self.connect()
        t0 = time.perf_counter()
        conn.execute("VACUUM (ANALYZE) items")
        dt = time.perf_counter() - t0
        conn.close()
        return {"maintenance": "VACUUM", "maintenance_s": round(dt, 2)}


# --------------------------------------------------------------------------- Qdrant
class QdrantEngine:
    family = "qdrant"
    container = QD_CONTAINER

    def __init__(self, variant: str):
        self.variant = variant

    def connect(self):
        from qdrant_client import QdrantClient

        # check_compatibility needs the REST port; over gRPC it only prints a false warning
        return QdrantClient(host=QD_HOST, grpc_port=QD_GRPC, prefer_grpc=True, timeout=120,
                            check_compatibility=False)

    def _quantization(self, opts: dict):
        from qdrant_client import models as m

        if self.variant == "qd-int8":
            return m.ScalarQuantization(scalar=m.ScalarQuantizationConfig(
                type=m.ScalarType.INT8, quantile=float(opts.get("quantile", 0.99)), memory=m.Memory.PINNED))
        if self.variant == "qd-turbo":
            return m.TurboQuantization(turbo=m.TurboQuantQuantizationConfig(
                bits=m.TurboQuantBitSize(opts.get("bits", "bits4")), memory=m.Memory.PINNED))
        if self.variant == "qd-binary":
            return m.BinaryQuantization(binary=m.BinaryQuantizationConfig(
                encoding=m.BinaryQuantizationEncoding(opts.get("encoding", "one_bit")), memory=m.Memory.PINNED))
        return None

    def apply_search(self, client, params: dict) -> None:
        from qdrant_client import models as m

        quant = None
        if self.variant != "qd-float":
            quant = m.QuantizationSearchParams(rescore=bool(int(params.get("rescore", 1))),
                                               oversampling=float(params.get("oversampling", 2.0)))
        client._lab_params = m.SearchParams(hnsw_ef=int(params.get("ef", 64)), quantization=quant)

    def search(self, client, q: np.ndarray, k: int) -> list[int]:
        res = client.query_points(COLLECTION, query=q.tolist(), limit=k,
                                  search_params=getattr(client, "_lab_params", None), with_payload=False)
        return [int(p.id) for p in res.points]

    def insert(self, client, ids, X) -> None:
        from qdrant_client import models as m

        client.upsert(COLLECTION, wait=True, points=[m.PointStruct(id=int(i), vector=np.asarray(x).tolist())
                                                     for i, x in zip(ids, X)])

    def delete(self, client, ids) -> None:
        from qdrant_client import models as m

        client.delete(COLLECTION, wait=True, points_selector=m.PointIdsList(points=[int(i) for i in ids]))

    def wait_ready(self, client, n_expected: int, timeout: float = 900) -> float:
        """Block until the optimizer is idle (status green) and the HNSW covers the indexed segments."""
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < timeout:
            info = client.get_collection(COLLECTION)
            if str(info.status).lower().endswith("green") and (info.indexed_vectors_count or 0) >= 0.95 * n_expected:
                return time.perf_counter() - t0
            time.sleep(1)
        raise TimeoutError("Qdrant optimizer did not finish")

    def build(self, train, opts: dict) -> dict:
        from qdrant_client import models as m

        client = self.connect()
        if client.collection_exists(COLLECTION):
            client.delete_collection(COLLECTION)
        client.create_collection(
            COLLECTION,
            vectors_config=m.VectorParams(size=DIM, distance=m.Distance.COSINE),
            hnsw_config=m.HnswConfigDiff(m=int(opts.get("m", 16)), ef_construct=int(opts.get("ef_construct", 64))),
            quantization_config=self._quantization(opts),
        )
        t0 = time.perf_counter()
        client.upload_collection(COLLECTION, vectors=np.asarray(train[:BASE_N]), ids=range(BASE_N),
                                 batch_size=512, parallel=2, wait=True)
        load_s = time.perf_counter() - t0
        build_s = self.wait_ready(client, BASE_N)
        client.close()
        return {"load_s": round(load_s, 1), "build_s": round(build_s, 1), **self.stats()}

    def stats(self) -> dict:
        client = self.connect()
        info = client.get_collection(COLLECTION)
        client.close()
        try:
            du = subprocess.run(["docker", "exec", QD_CONTAINER, "du", "-sm", f"/qdrant/storage/collections/{COLLECTION}"],
                                capture_output=True, text=True, timeout=30).stdout.split()[0]
        except Exception:
            du = None
        return {"disk_mb": float(du) if du else None, "live_rows": info.points_count,
                "indexed": info.indexed_vectors_count, "segments": info.segments_count,
                "status": str(info.status).split(".")[-1].lower(), "mem_mb": container_mem_mb(self.container)}

    def maintenance(self) -> dict:
        client = self.connect()
        dt = self.wait_ready(client, 0)
        client.close()
        return {"maintenance": "optimizer (auto vacuum/merge)", "maintenance_s": round(dt, 2)}


# --------------------------------------------------------------------------- registry
# name -> (adapter class, the one knob students sweep, default sweep values)
VARIANTS = {
    "pg-hnsw": (PgEngine, "ef_search", [10, 20, 40, 80, 160, 320]),
    "pg-halfvec": (PgEngine, "ef_search", [10, 20, 40, 80, 160, 320]),
    "pg-vchordrq": (PgEngine, "probes", [1, 3, 5, 10, 20, 40, 80]),
    "qd-float": (QdrantEngine, "ef", [16, 32, 64, 128, 256]),
    "qd-int8": (QdrantEngine, "ef", [16, 32, 64, 128, 256]),
    "qd-turbo": (QdrantEngine, "ef", [16, 32, 64, 128, 256]),
    "qd-binary": (QdrantEngine, "ef", [16, 32, 64, 128, 256]),
}


def make(variant: str):
    if variant not in VARIANTS:
        raise SystemExit(f"engine phải là một trong: {', '.join(VARIANTS)}")
    return VARIANTS[variant][0](variant)
