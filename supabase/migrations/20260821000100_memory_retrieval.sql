-- ===========================================================================
-- 20260821000100_memory_retrieval.sql
--
-- TASK 13. The vector index and the settings that make it safe under row level
-- security.
--
-- A new file. TASK 03 and TASK 11 migrations are untouched.
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- HNSW index
--
-- Cosine, matching the canonical decision and the distance operator retrieval
-- uses (`<=>`). An index built for a different operator class is simply not
-- used by the planner -- silently, with no error and no warning, which is the
-- worst way to discover a mismatch.
--
-- Partial on `deleted_at is null`: tombstones have their embedding purged, so
-- indexing them would waste space on rows that can never match. It also keeps
-- the index proportional to live data rather than to history.
--
-- m and ef_construction are pgvector's defaults (16 / 64). They are not tuned,
-- and tuning them without measured recall on real data would be guesswork
-- dressed as engineering. The retrieval layer compensates at query time
-- instead, where the cost of being wrong is a slower query rather than a
-- rebuilt index.
-- ---------------------------------------------------------------------------
create index memories_embedding_hnsw_idx
  on public.memories
  using hnsw (embedding vector_cosine_ops)
  with (m = 16, ef_construction = 64)
  where deleted_at is null;

comment on index public.memories_embedding_hnsw_idx is
  'Approximate nearest neighbour over live memories, cosine distance. Query '
  'time uses hnsw.iterative_scan so RLS filtering cannot starve the result '
  'set; small corpora bypass this index entirely for exact recall.';

-- ---------------------------------------------------------------------------
-- Supporting index for filtered retrieval
--
-- Structured search filters on category and importance and orders by recency.
-- Leading with user_id because RLS adds that predicate to every query.
-- ---------------------------------------------------------------------------
create index memories_user_category_importance_idx
  on public.memories (user_id, category, importance desc, updated_at desc)
  where deleted_at is null;

-- ---------------------------------------------------------------------------
-- Backlog index
--
-- The indexer repeatedly asks "which of my memories have no vector yet?".
-- Without this that question is a sequential scan on every pass.
-- ---------------------------------------------------------------------------
create index memories_pending_embedding_idx
  on public.memories (user_id, created_at)
  where deleted_at is null and embedding is null;
