"""Personal recommendations stored in `recommendations`: the genre and popular lists.

Generation is query (8) of sql/03_queries.sql, serving is query (9); the SQL below
is copied from there unchanged (Q9a only adds the movie-card columns).

  genre    (8a)  highly rated movies (>= GENRE_MIN_RATINGS ratings) in the user's favourite genres plus the
                 genres of movies they rated 4.0+; score = average rating
  popular  (8b)  trending: distinct viewers in the last 7 days (Q4); score = viewers
  item_cf  (8c)  "Because you liked X": not built yet

Each list excludes what the user rated, finished (>= 90) or hid; `genre` also skips movies
shown in a personal list in the last 24 hours (`popular` is a chart and is exempt).

When lists are made
  - lazily, when a signed-in user opens `/` and has no list of that strategy yet, or the newest
    one is older than STALE_AFTER (so "refresh shows the same list" holds for a day);
  - on demand by an admin (/admin/recommendations, POST /api/admin/recommendations/regenerate).
One regeneration = one transaction per user with one `generated_at` for its lists. The user's
row is locked (SELECT ... FOR UPDATE) so two runs for one user cannot collide on the list key.

A strategy whose list was out of date and came back empty is not shown at all, so an old
chart never appears under "this week". Serving (Q9a) reads the newest list, drops movies rated, hidden or finished since, and, for
personal lists, movies shown in another personal list in the last 24 hours. Q9b then stamps
`shown_at` on exactly the displayed rows, once.
"""
import time

from . import db

STRATEGIES = ("genre", "popular")          # order of the rows on `/`
# A genre pick needs at least this many ratings: with fewer, a handful of 5-star votes puts
# obscure titles on top (see docs/recommendations.md). %(min_ratings)s in Q6 / Q8a.
GENRE_MIN_RATINGS = 30
STALE_AFTER_HOURS = 24

# Rows for templates/_movies.html (movie_row); keys must not clash with other rows on `/`.
ROWS = {
    "genre": {"key": "for-you", "title": "Top Picks for You",
              "description": "Highly rated movies from your favourite genres and the genres you rate 4 stars or more."},
    "popular": {"key": "trending", "title": "Trending This Week",
                "description": "What Recco members watched most in the last 7 days, minus what you have already seen."},
}

# --- query (8): regenerate -------------------------------------------------------
GENRE_LIST_SQL = """
INSERT INTO recommendations
       (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
WITH taste AS (            -- favourite genres + genres of movies rated 4.0 or higher
    SELECT ug.genre_id FROM user_genres ug WHERE ug.user_id = %(user_id)s
    UNION
    SELECT mg.genre_id
    FROM   ratings r
    JOIN   movie_genres mg ON mg.movie_id = r.movie_id
    WHERE  r.user_id = %(user_id)s AND r.score >= 4.0
), movie_stats AS (        -- trust an average only with enough ratings: the app passes
                           -- 30 (recco/recommend.py GENRE_MIN_RATINGS); sql/04 uses 3 like Q5
    SELECT movie_id, AVG(score) AS avg_score, COUNT(*) AS n_ratings
    FROM   ratings
    GROUP BY movie_id
    HAVING COUNT(*) >= %(min_ratings)s
), candidates AS (
    SELECT m.movie_id, m.title, s.avg_score, s.n_ratings
    FROM   movies m
    JOIN   movie_stats s ON s.movie_id = m.movie_id
    WHERE  EXISTS (SELECT 1 FROM movie_genres mg
                   JOIN   taste t ON t.genre_id = mg.genre_id
                   WHERE  mg.movie_id = m.movie_id)
      AND  NOT EXISTS (SELECT 1 FROM ratings r                       -- already rated
                       WHERE r.user_id = %(user_id)s AND r.movie_id = m.movie_id)
      AND  NOT EXISTS (SELECT 1 FROM view_events ve                  -- already finished
                       WHERE ve.user_id = %(user_id)s AND ve.movie_id = m.movie_id
                         AND ve.progress >= 90)
      AND  NOT EXISTS (SELECT 1 FROM hidden_movies h                 -- hidden
                       WHERE h.user_id = %(user_id)s AND h.movie_id = m.movie_id)
      AND  NOT EXISTS (SELECT 1 FROM recommendations rc              -- shown in last 24 h
                       WHERE rc.user_id = %(user_id)s AND rc.movie_id = m.movie_id
                         AND rc.strategy <> 'popular'       -- chart displays do not count
                         AND rc.shown_at >= NOW() - INTERVAL 1 DAY)
    ORDER BY s.avg_score DESC, s.n_ratings DESC, m.title
    LIMIT 10
)
SELECT %(user_id)s, c.movie_id, 'genre', NULL,
       ROW_NUMBER() OVER (ORDER BY c.avg_score DESC, c.n_ratings DESC, c.title),
       ROUND(c.avg_score, 3), %(gen_at)s
FROM   candidates c
"""
POPULAR_LIST_SQL = """
INSERT INTO recommendations
       (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
WITH trending AS (         -- Q4: distinct viewers in the last 7 days
    SELECT ve.movie_id, COUNT(DISTINCT ve.user_id) AS viewers, COUNT(*) AS views
    FROM   view_events ve
    WHERE  ve.viewed_at >= NOW() - INTERVAL 7 DAY
    GROUP BY ve.movie_id
), candidates AS (         -- a chart: no 24-hour rule, but skip what the user has seen
    SELECT t.movie_id, m.title, t.viewers, t.views
    FROM   trending t
    JOIN   movies m ON m.movie_id = t.movie_id
    WHERE  TRUE
      AND  NOT EXISTS (SELECT 1 FROM ratings r
                       WHERE r.user_id = %(user_id)s AND r.movie_id = m.movie_id)
      AND  NOT EXISTS (SELECT 1 FROM view_events ve
                       WHERE ve.user_id = %(user_id)s AND ve.movie_id = m.movie_id
                         AND ve.progress >= 90)
      AND  NOT EXISTS (SELECT 1 FROM hidden_movies h
                       WHERE h.user_id = %(user_id)s AND h.movie_id = m.movie_id)
    ORDER BY t.viewers DESC, t.views DESC, m.title
    LIMIT 10
)
SELECT %(user_id)s, c.movie_id, 'popular', NULL,
       ROW_NUMBER() OVER (ORDER BY c.viewers DESC, c.views DESC, c.title),
       c.viewers, %(gen_at)s
FROM   candidates c
"""
LIST_SQL = {"genre": GENRE_LIST_SQL, "popular": POPULAR_LIST_SQL}

LOCK_USER_SQL = "SELECT user_id FROM users WHERE user_id = %(user_id)s FOR UPDATE"
LAST_GENERATED_SQL = """
SELECT MAX(generated_at) AS last FROM recommendations WHERE user_id = %(user_id)s
"""
NOW_SQL = "SELECT NOW() AS now"            # the DB clock: Q8/Q9 compare with NOW() too
# Strategies whose newest list is missing or older than the cut-off.
FRESH_SQL = """
SELECT strategy, MAX(generated_at) AS last
FROM   recommendations
WHERE  user_id = %(user_id)s AND strategy IN %(strategies)s
GROUP BY strategy
HAVING MAX(generated_at) >= NOW() - INTERVAL %(hours)s HOUR
"""

# --- query (9): serve ----------------------------------------------------------------
SERVE_SQL = """
SELECT r.rec_id, r.rec_rank, m.movie_id, m.title, r.score,
       m.release_year, m.poster_url,                                -- card columns (not in Q9)
       (SELECT AVG(rt.score) FROM ratings rt WHERE rt.movie_id = m.movie_id) AS avg_score
FROM   recommendations r
JOIN   movies m ON m.movie_id = r.movie_id
JOIN  (SELECT MAX(generated_at) AS generated_at
       FROM   recommendations
       WHERE  user_id = %(user_id)s AND strategy = %(strategy)s
         AND  seed_key = COALESCE(%(seed_movie_id)s, 0)) AS latest
       ON latest.generated_at = r.generated_at
WHERE  r.user_id  = %(user_id)s
  AND  r.strategy = %(strategy)s
  AND  r.seed_key = COALESCE(%(seed_movie_id)s, 0)
  AND  NOT EXISTS (SELECT 1 FROM ratings x                       -- rated since generation
                   WHERE x.user_id = r.user_id AND x.movie_id = r.movie_id)
  AND  NOT EXISTS (SELECT 1 FROM hidden_movies h                 -- hidden since generation
                   WHERE h.user_id = r.user_id AND h.movie_id = r.movie_id)
  AND  NOT EXISTS (SELECT 1 FROM view_events ve                  -- finished since generation
                   WHERE ve.user_id = r.user_id AND ve.movie_id = r.movie_id
                     AND ve.progress >= 90)
  AND  (r.strategy = 'popular'                                   -- charts are exempt
        OR NOT EXISTS (SELECT 1 FROM recommendations o           -- shown in ANOTHER personal list
                       WHERE o.user_id = r.user_id AND o.movie_id = r.movie_id
                         AND o.rec_id <> r.rec_id                -- own row does not count, so a
                         AND o.strategy <> 'popular'             -- refresh shows the same list
                         AND o.shown_at >= NOW() - INTERVAL 1 DAY))
ORDER BY r.rec_rank
"""
STAMP_SQL = """
UPDATE recommendations
SET    shown_at = NOW()
WHERE  rec_id IN %(displayed_rec_ids)s
  AND  shown_at IS NULL
"""


def regenerate(conn, user_id, strategies=STRATEGIES):
    """Make new lists for one user in one transaction. Returns {strategy: rows, "generated_at": ts}."""
    with conn.cursor() as cur:
        try:
            cur.execute(LOCK_USER_SQL, {"user_id": user_id})
            if cur.fetchone() is None:
                raise LookupError(f"user {user_id} does not exist")
            cur.execute(LAST_GENERATED_SQL, {"user_id": user_id})
            last = cur.fetchone()["last"]
            while True:            # a list is keyed by generated_at (whole seconds): never reuse one
                cur.execute(NOW_SQL)
                gen_at = cur.fetchone()["now"]
                if last is None or gen_at > last:
                    break
                time.sleep(0.25)
            counts = {"generated_at": gen_at}
            for strategy in strategies:
                cur.execute(LIST_SQL[strategy], {"user_id": user_id, "gen_at": gen_at,
                                                 "min_ratings": GENRE_MIN_RATINGS})
                counts[strategy] = cur.rowcount
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return counts


def stale_strategies(conn, user_id, strategies=STRATEGIES):
    with conn.cursor() as cur:
        cur.execute(FRESH_SQL, {"user_id": user_id, "strategies": tuple(strategies),
                                "hours": STALE_AFTER_HOURS})
        fresh = {r["strategy"] for r in cur.fetchall()}
    return [s for s in strategies if s not in fresh]


def serve(conn, user_id, strategy, stamp=True):
    """The newest list of one strategy (Q9a); with stamp, mark the displayed rows shown (Q9b)."""
    with conn.cursor() as cur:
        cur.execute(SERVE_SQL, {"user_id": user_id, "strategy": strategy, "seed_movie_id": None})
        rows = cur.fetchall()
        if stamp and rows:
            try:
                cur.execute(STAMP_SQL, {"displayed_rec_ids": tuple(r["rec_id"] for r in rows)})
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    return [{"rec_id": r["rec_id"], "rank": r["rec_rank"], "movie_id": r["movie_id"],
             "title": r["title"], "score": float(r["score"]),
             "release_year": r["release_year"], "poster_url": r["poster_url"],
             "avg_score": round(float(r["avg_score"]), 2) if r["avg_score"] is not None else None}
            for r in rows]


def load_rows(user):
    """Rows for `/`: refresh missing or stale lists, then serve and stamp each non-empty one."""
    if user is None:
        return []
    conn = db.get_db()
    stale = stale_strategies(conn, user["user_id"])
    counts = regenerate(conn, user["user_id"], stale) if stale else {}
    rows = []
    for strategy in STRATEGIES:
        if strategy in stale and not counts.get(strategy):
            # The new list is empty (e.g. nobody watched anything this week), so the newest
            # stored list is out of date: show no row rather than an old chart.
            continue
        movies = serve(conn, user["user_id"], strategy)
        if movies:
            rows.append(dict(ROWS[strategy], strategy=strategy, movies=movies))
    return rows
