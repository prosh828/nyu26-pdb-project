"""Use cases 8 and 12: personal recommendations, stored as ranked lists.

Four strategies (proposal section 5, plus co-watch), each written by one INSERT ... SELECT
from Part 2 query 8, so the ranking happens in SQL:

  genre     "Recommended for you": unseen movies in the user's favourite genres
            plus the genres of movies they rated 4.0 or higher, best average first
            (movies with at least MIN_RATINGS = 30 ratings; see docs/recommendations.md).
  item_cf   co-like, "Because you liked X": for each seed X (the user's most recent
            movies rated 4.0 or higher), movies whose "liked" set overlaps X's most,
            by cosine similarity: co-likers / SQRT(likers of X * likers of Y).
  co_watch  co-watch, "Because you watched X": the same over "watched" sets (rated at
            any score, or played to WATCHED_PROGRESS percent), seeds = the user's
            most recently watched movies.
            The strategy column is the flag that tells the two item-to-item lists apart.
            Both need at least MIN_CO_USERS people in common, so one or two shared fans
            cannot make a movie look "similar" (see docs/item-to-item.md).
  popular   "Trending for you": the 7-day trending chart minus what the user has seen.

Every list leaves out movies the user already rated, finished (progress >= 90)
or hid. Personal lists (genre, item_cf, co_watch) also skip movies shown in another personal
list in the last 24 hours; the popular chart is exempt both ways.

Generation (`generate_for_user`, `generate_all`) appends a new list with one
`generated_at` per run; older lists stay as history. A run that finds no candidate
for a strategy (e.g. everything was shown in the last 24 hours) stores nothing for
it, so the newest earlier list of that strategy stays the one that is served; its
rows still drop anything rated, finished or hidden since.

Concurrency: generating and serving both start by locking the user's row
(`SELECT ... FOR UPDATE` on users), so two requests for the same user (a double
click on "Refresh", two open tabs) run one after the other. Without the lock they
could pick the same generated_at (UNIQUE error) or both show a movie that the
24-hour rule should have kept out of one of the lists. Serving (`serve`, Part 2
query 9) reads the newest list of a strategy, drops rows that became invalid
since generation, and stamps `shown_at` on the rows it displays, first time only,
so refreshing the page shows the same list and does not extend the 24-hour window.

When lists are made: when a signed-in user opens `/`, `/home` or the API and their
newest run is missing or older than STALE_AFTER_HOURS (24), all four strategies are
regenerated first (`refresh_if_stale`; the staleness is checked again after the lock,
so parallel page loads regenerate once). Also on "Refresh my recommendations" and from
the admin page (one user or everyone).

Trending is a weekly chart, so an old popular list must not come back when a new run
finds nothing trending: the popular row is shown only if its list comes from the user's
newest run, and serving keeps only movies that someone watched in the last 7 days (this
also covers a run in which every list came back empty, which stores no rows at all).

Routes:
  POST /recommendations/refresh     the signed-in user regenerates their own lists
  GET  /api/recommendations         the signed-in user's lists as JSON (also stamps shown_at)
  /admin/recommendations            (admin) status per strategy, regenerate everyone or one user,
                                    ?preview=<user_id>: what that user would see (shown_at untouched)
"""
import time
from datetime import datetime, timedelta, timezone

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from . import db
from .auth import admin_required, load_current_user, login_required

bp = Blueprint("recommend", __name__)

LIST_SIZE = 10
SEEDS_PER_USER = 3       # "Because you liked X" lists per user
WATCH_SEEDS_PER_USER = 2 # "Because you watched X" lists per user
MIN_CO_USERS = 5         # item-to-item: people who must share X and Y
WATCHED_PROGRESS = 50    # co-watch: a play this far (percent) counts as watched
LIKED = 4.0              # a rating of 4.0 or higher counts as "liked"
FINISHED = 90            # progress >= 90 means finished
# Genre list: only movies with at least this many ratings. With 3 (the Part 2 value) a
# movie rated 5, 5, 4 outranks The Godfather (4.29 over 195 ratings); 30 keeps the top
# picks to well-known movies and still leaves ~880 candidates on MovieLens
# (measurements in docs/recommendations.md). Charts (Part 2 query 5) keep 3.
MIN_RATINGS = 30
STALE_AFTER_HOURS = 24   # lists older than this are regenerated when the user next visits

# --- Part 2 query (8): generate the lists ---------------------------------
# Exclusions shared by all strategies. %(user_id)s is the user the list is for.
NOT_SEEN = """
      AND  NOT EXISTS (SELECT 1 FROM ratings r0                      -- already rated
                       WHERE r0.user_id = %(user_id)s AND r0.movie_id = m.movie_id)
      AND  NOT EXISTS (SELECT 1 FROM view_events ve                  -- already finished
                       WHERE ve.user_id = %(user_id)s AND ve.movie_id = m.movie_id
                         AND ve.progress >= %(finished)s)
      AND  NOT EXISTS (SELECT 1 FROM hidden_movies h                 -- hidden
                       WHERE h.user_id = %(user_id)s AND h.movie_id = m.movie_id)"""
NOT_SHOWN_24H = """
      AND  NOT EXISTS (SELECT 1 FROM recommendations rc              -- shown in last 24 h
                       WHERE rc.user_id = %(user_id)s AND rc.movie_id = m.movie_id
                         AND rc.strategy <> 'popular'                -- chart displays do not count
                         AND rc.shown_at >= %(gen_at)s - INTERVAL 1 DAY)"""

# 8a: genre-based list
GENRE_SQL = """
INSERT INTO recommendations
       (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
WITH taste AS (            -- favourite genres + genres of movies rated 4.0 or higher
    SELECT ug.genre_id FROM user_genres ug WHERE ug.user_id = %(user_id)s
    UNION
    SELECT mg.genre_id
    FROM   ratings r
    JOIN   movie_genres mg ON mg.movie_id = r.movie_id
    WHERE  r.user_id = %(user_id)s AND r.score >= %(liked)s
), movie_stats AS (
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
                   WHERE  mg.movie_id = m.movie_id)""" + NOT_SEEN + NOT_SHOWN_24H + """
    ORDER BY s.avg_score DESC, s.n_ratings DESC, m.title
    LIMIT %(list_size)s
)
SELECT %(user_id)s, c.movie_id, 'genre', NULL,
       ROW_NUMBER() OVER (ORDER BY c.avg_score DESC, c.n_ratings DESC, c.title),
       ROUND(c.avg_score, 3), %(gen_at)s
FROM   candidates c
"""

# 8b: popular list (a chart: no 24-hour rule)
POPULAR_SQL = """
INSERT INTO recommendations
       (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
WITH trending AS (         -- Q4: distinct viewers in the last 7 days
    SELECT ve.movie_id, COUNT(DISTINCT ve.user_id) AS viewers, COUNT(*) AS views
    FROM   view_events ve
    WHERE  ve.viewed_at >= %(gen_at)s - INTERVAL 7 DAY
    GROUP BY ve.movie_id
), candidates AS (
    SELECT t.movie_id, m.title, t.viewers, t.views
    FROM   trending t
    JOIN   movies m ON m.movie_id = t.movie_id
    WHERE  TRUE""" + NOT_SEEN + """
    ORDER BY t.viewers DESC, t.views DESC, m.title
    LIMIT %(list_size)s
)
SELECT %(user_id)s, c.movie_id, 'popular', NULL,
       ROW_NUMBER() OVER (ORDER BY c.viewers DESC, c.views DESC, c.title),
       c.viewers, %(gen_at)s
FROM   candidates c
"""

# 8c: co-like, "Because you liked X" (strategy 'item_cf'), one list per seed movie X.
# Cosine similarity of the "liked" sets, so popular movies do not win every list.
ITEM_CF_SQL = """
INSERT INTO recommendations
       (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
WITH fans AS (             -- people other than the user who liked X
    SELECT x.user_id FROM ratings x
    WHERE  x.movie_id = %(seed_movie_id)s AND x.score >= %(liked)s AND x.user_id <> %(user_id)s
), co AS (                 -- how many of them also liked each other movie
    SELECT r.movie_id, COUNT(*) AS co_users
    FROM   ratings r JOIN fans f ON f.user_id = r.user_id
    WHERE  r.score >= %(liked)s AND r.movie_id <> %(seed_movie_id)s
    GROUP BY r.movie_id
    HAVING COUNT(*) >= %(min_co)s
), likers AS (             -- how many people liked each of those movies at all
    SELECT r.movie_id, COUNT(*) AS n_users
    FROM   ratings r JOIN co ON co.movie_id = r.movie_id
    WHERE  r.score >= %(liked)s AND r.user_id <> %(user_id)s
    GROUP BY r.movie_id
), candidates AS (
    SELECT m.movie_id, m.title, co.co_users,
           co.co_users / SQRT(l.n_users * (SELECT COUNT(*) FROM fans)) AS cosine
    FROM   co
    JOIN   likers l ON l.movie_id = co.movie_id
    JOIN   movies m ON m.movie_id = co.movie_id
    WHERE  TRUE""" + NOT_SEEN + NOT_SHOWN_24H + """
    ORDER BY cosine DESC, co.co_users DESC, m.title
    LIMIT %(list_size)s
)
SELECT %(user_id)s, c.movie_id, 'item_cf', %(seed_movie_id)s,
       ROW_NUMBER() OVER (ORDER BY c.cosine DESC, c.co_users DESC, c.title),
       ROUND(c.cosine, 3), %(gen_at)s
FROM   candidates c
"""

# 8d: co-watch, "Because you watched X" (strategy 'co_watch'), one list per seed movie X.
# "Watched" = rated at any score (MovieLens has no viewing log) or played to
# WATCHED_PROGRESS percent. Same cosine as 8c over the watched sets.
CO_WATCH_SQL = """
INSERT INTO recommendations
       (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
WITH watched AS (
    SELECT user_id, movie_id FROM ratings
    UNION
    SELECT user_id, movie_id FROM view_events WHERE progress >= %(watched_progress)s
), fans AS (               -- people other than the user who watched X
    SELECT w.user_id FROM watched w
    WHERE  w.movie_id = %(seed_movie_id)s AND w.user_id <> %(user_id)s
), co AS (                 -- how many of them also watched each other movie
    SELECT w.movie_id, COUNT(*) AS co_users
    FROM   watched w JOIN fans f ON f.user_id = w.user_id
    WHERE  w.movie_id <> %(seed_movie_id)s
    GROUP BY w.movie_id
    HAVING COUNT(*) >= %(min_co)s
), watchers AS (           -- how many people watched each of those movies at all
    SELECT w.movie_id, COUNT(*) AS n_users
    FROM   watched w JOIN co ON co.movie_id = w.movie_id
    WHERE  w.user_id <> %(user_id)s
    GROUP BY w.movie_id
), candidates AS (
    SELECT m.movie_id, m.title, co.co_users,
           co.co_users / SQRT(wt.n_users * (SELECT COUNT(*) FROM fans)) AS cosine
    FROM   co
    JOIN   watchers wt ON wt.movie_id = co.movie_id
    JOIN   movies m    ON m.movie_id  = co.movie_id
    WHERE  TRUE""" + NOT_SEEN + NOT_SHOWN_24H + """
    ORDER BY cosine DESC, co.co_users DESC, m.title
    LIMIT %(list_size)s
)
SELECT %(user_id)s, c.movie_id, 'co_watch', %(seed_movie_id)s,
       ROW_NUMBER() OVER (ORDER BY c.cosine DESC, c.co_users DESC, c.title),
       ROUND(c.cosine, 3), %(gen_at)s
FROM   candidates c
"""

# Seeds: the user's most recent liked movies.
SEEDS_SQL = """
SELECT movie_id FROM ratings
WHERE  user_id = %(user_id)s AND score >= %(liked)s
ORDER BY rated_at DESC, movie_id DESC
LIMIT %(seeds)s
"""
# Co-watch seeds: the user's most recently watched movies (rated, or played far enough).
WATCH_SEEDS_SQL = """
SELECT w.movie_id, MAX(w.at) AS last_watched
FROM  (SELECT movie_id, rated_at AS at FROM ratings
       WHERE  user_id = %(user_id)s
       UNION ALL
       SELECT movie_id, viewed_at FROM view_events
       WHERE  user_id = %(user_id)s AND progress >= %(watched_progress)s) AS w
GROUP BY w.movie_id
ORDER BY last_watched DESC, w.movie_id DESC
LIMIT %(seeds)s
"""
# generated_at is part of the UNIQUE list keys and has 1-second precision, so a
# new run for the same user always gets a later timestamp than the previous one.
LAST_RUN_SQL = "SELECT MAX(generated_at) AS last FROM recommendations WHERE user_id = %(user_id)s"
# Serialises generation and serving per user (see the module docstring).
LOCK_USER_SQL = "SELECT user_id FROM users WHERE user_id = %(user_id)s FOR UPDATE"

# --- Part 2 query (9): serve the newest list and stamp what was shown ------------
SERVE_SQL = """
SELECT r.rec_id, r.rec_rank, r.score, r.generated_at, r.shown_at,
       m.movie_id, m.title, m.release_year, m.poster_url,
       (SELECT AVG(x.score) FROM ratings x WHERE x.movie_id = m.movie_id) AS avg_score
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
                     AND ve.progress >= %(finished)s)
  AND  (r.strategy <> 'popular'                                  -- a trending row must still be
        OR EXISTS (SELECT 1 FROM view_events t                   -- trending: watched by someone
                   WHERE t.movie_id = r.movie_id                 -- in the last 7 days
                     AND t.viewed_at >= UTC_TIMESTAMP() - INTERVAL 7 DAY))
  AND  (r.strategy = 'popular'                                   -- charts are exempt
        OR NOT EXISTS (SELECT 1 FROM recommendations o           -- shown in ANOTHER personal list
                       WHERE o.user_id = r.user_id AND o.movie_id = r.movie_id
                         AND o.rec_id <> r.rec_id                -- own row does not count, so a
                         AND o.strategy <> 'popular'             -- refresh shows the same list
                         AND o.shown_at >= UTC_TIMESTAMP() - INTERVAL 1 DAY))
ORDER BY r.rec_rank
"""
STAMP_SQL = """
UPDATE recommendations
SET    shown_at = GREATEST(UTC_TIMESTAMP(), generated_at)   -- CHECK: shown_at >= generated_at
WHERE  rec_id IN %(rec_ids)s
  AND  shown_at IS NULL
"""
# Seeds of the user's newest item-to-item run of one strategy, in seed order.
LATEST_SEEDS_SQL = """
SELECT r.seed_movie_id, s.title, MIN(r.rec_id) AS first_rec
FROM   recommendations r
JOIN   movies s ON s.movie_id = r.seed_movie_id
WHERE  r.user_id = %(user_id)s AND r.strategy = %(strategy)s
  AND  r.generated_at = (SELECT MAX(generated_at) FROM recommendations
                         WHERE user_id = %(user_id)s AND strategy = %(strategy)s)
GROUP BY r.seed_movie_id, s.title
ORDER BY first_rec
"""
# Newest run overall and newest popular list of a user (stale check, trending rule).
RUNS_SQL = """
SELECT MAX(generated_at)                                          AS last_run,
       MAX(CASE WHEN strategy = 'popular' THEN generated_at END)   AS last_popular
FROM   recommendations WHERE user_id = %(user_id)s
"""
STALE_SQL = """
SELECT COALESCE(MAX(generated_at) < UTC_TIMESTAMP() - INTERVAL %(hours)s HOUR, TRUE) AS stale
FROM   recommendations WHERE user_id = %(user_id)s
"""
USER_SQL = "SELECT user_id, username FROM users WHERE user_id = %(user_id)s AND password_hash <> '!'"
APP_USERS_SQL = "SELECT user_id, username FROM users WHERE password_hash <> '!' ORDER BY username"

# --- admin status (use case 12) ---------------------------------------------------
STATUS_SQL = """
SELECT strategy,
       COUNT(DISTINCT user_id)              AS users,
       COUNT(*)                             AS rows_stored,
       COUNT(DISTINCT user_id, seed_key, generated_at) AS lists,
       MAX(generated_at)                    AS last_generated,
       SUM(shown_at IS NOT NULL)            AS rows_shown
FROM   recommendations
GROUP BY strategy
ORDER BY FIELD(strategy, 'genre', 'item_cf', 'co_watch', 'popular')
"""
# Imported MovieLens raters have the placeholder hash '!' and can never sign in, so
# their lists would never be shown. They are included only when asked for: on the
# full data set they are 610 of 617 users and make a run take minutes instead of seconds.
USER_IDS_SQL = """
SELECT user_id FROM users
WHERE  %(include_imported)s OR password_hash <> '!'
ORDER BY user_id
"""
COUNT_USERS_SQL = """
SELECT COUNT(*) AS all_users, SUM(password_hash <> '!') AS can_sign_in FROM users
"""


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _params(user_id, gen_at, **extra):
    return dict(user_id=user_id, gen_at=gen_at, liked=LIKED, finished=FINISHED,
                min_ratings=MIN_RATINGS, list_size=LIST_SIZE, min_co=MIN_CO_USERS,
                watched_progress=WATCHED_PROGRESS, **extra)


def _run_time(cur, user_id, gen_at=None):
    """A generated_at later than the user's previous run (UNIQUE keys use it)."""
    gen_at = gen_at or _utc_now()
    cur.execute(LAST_RUN_SQL, {"user_id": user_id})
    last = cur.fetchone()["last"]
    if last is not None and last >= gen_at:
        gen_at = last + timedelta(seconds=1)
    return gen_at


def generate_for_user(conn, user_id, gen_at=None, only_if_stale=False):
    """Append new genre, popular, item_cf (co-like) and co_watch lists for one user,
    in one transaction.

    With only_if_stale, nothing is generated when (re-checked after the lock) the
    user's newest run is younger than STALE_AFTER_HOURS. Returns
    {"genre": rows, "popular": rows, "item_cf": rows, "co_watch": rows,
     "seeds": liked seeds, "watch_seeds": watched seeds}, or None when skipped."""
    try:
        with conn.cursor() as cur:
            cur.execute(LOCK_USER_SQL, {"user_id": user_id})   # held until the commit below
            if only_if_stale:
                cur.execute(STALE_SQL, {"user_id": user_id, "hours": STALE_AFTER_HOURS})
                if not cur.fetchone()["stale"]:
                    conn.commit()
                    return None
            gen_at = _run_time(cur, user_id, gen_at)
            p = _params(user_id, gen_at)
            counts = {"genre": cur.execute(GENRE_SQL, p), "popular": cur.execute(POPULAR_SQL, p),
                      "item_cf": 0, "co_watch": 0}
            cur.execute(SEEDS_SQL, {"user_id": user_id, "liked": LIKED, "seeds": SEEDS_PER_USER})
            seeds = [r["movie_id"] for r in cur.fetchall()]
            for seed in seeds:
                counts["item_cf"] += cur.execute(ITEM_CF_SQL, _params(user_id, gen_at, seed_movie_id=seed))
            cur.execute(WATCH_SEEDS_SQL, {"user_id": user_id, "watched_progress": WATCHED_PROGRESS,
                                          "seeds": WATCH_SEEDS_PER_USER})
            watch_seeds = [r["movie_id"] for r in cur.fetchall()]
            for seed in watch_seeds:
                counts["co_watch"] += cur.execute(CO_WATCH_SQL, _params(user_id, gen_at, seed_movie_id=seed))
        conn.commit()
    except Exception:
        conn.rollback()        # all lists or none, and the lock is released
        raise
    counts["seeds"] = len(seeds)
    counts["watch_seeds"] = len(watch_seeds)
    return counts


def generate_all(conn, gen_at=None, include_imported=False):
    """Use case 12: new lists for every user who can sign in (all users with
    include_imported). One transaction per user, so a failure part-way keeps the
    users already done. Returns a summary."""
    started = time.monotonic()
    gen_at = gen_at or _utc_now()
    with conn.cursor() as cur:
        cur.execute(USER_IDS_SQL, {"include_imported": bool(include_imported)})
        user_ids = [r["user_id"] for r in cur.fetchall()]
    conn.commit()
    total = {"users": 0, "genre": 0, "popular": 0, "item_cf": 0, "co_watch": 0}
    for user_id in user_ids:
        counts = generate_for_user(conn, user_id, gen_at)
        total["users"] += 1
        for key in ("genre", "popular", "item_cf", "co_watch"):
            total[key] += counts[key]
    total["seconds"] = round(time.monotonic() - started, 1)
    return total


def refresh_if_stale(conn, user_id):
    """Regenerate all lists when the user's newest run is missing or older than
    STALE_AFTER_HOURS. Cheap check first; generate_for_user checks again under the lock."""
    with conn.cursor() as cur:
        cur.execute(STALE_SQL, {"user_id": user_id, "hours": STALE_AFTER_HOURS})
        stale = cur.fetchone()["stale"]
    conn.commit()
    return generate_for_user(conn, user_id, only_if_stale=True) if stale else None


def serve(conn, user_id, strategy, seed_movie_id=None, stamp=True):
    """Rows of the newest list to display now; stamps their shown_at (first time only).
    With stamp=False (admin preview) nothing is written."""
    try:
        with conn.cursor() as cur:
            if stamp:
                cur.execute(LOCK_USER_SQL, {"user_id": user_id})   # held until the commit below
            cur.execute(SERVE_SQL, {"user_id": user_id, "strategy": strategy,
                                    "seed_movie_id": seed_movie_id, "finished": FINISHED})
            rows = cur.fetchall()
            if rows and stamp:
                cur.execute(STAMP_SQL, {"rec_ids": tuple(r["rec_id"] for r in rows)})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return [{"movie_id": r["movie_id"], "title": r["title"], "release_year": r["release_year"],
             "poster_url": r["poster_url"], "rank": r["rec_rank"], "score": float(r["score"]),
             "avg_score": round(float(r["avg_score"]), 2) if r["avg_score"] is not None else None}
            for r in rows]


def popular_is_current(conn, user_id):
    """True when the newest popular list comes from the user's newest run (trending rule)."""
    with conn.cursor() as cur:
        cur.execute(RUNS_SQL, {"user_id": user_id})
        runs = cur.fetchone()
    conn.commit()
    return runs["last_popular"] is not None and runs["last_popular"] == runs["last_run"]


def build_rows(conn, user_id, stamp=True):
    """The user's recommendation rows (genre, one per "Because you liked X" seed, one per
    "Because you watched X" seed, popular).

    Order matters for the 24-hour rule: lists are served in that order, so a movie an
    earlier row shows is left out of the later personal rows. With stamp=False
    (admin preview) nothing is generated or stamped."""
    rows = []
    movies = serve(conn, user_id, "genre", stamp=stamp)
    if movies:
        rows.append({"key": "for-you", "strategy": "genre", "title": "Recommended for You",
                     "description": "Top-rated movies in your favourite genres and the genres you rate highly.",
                     "movies": movies})
    for strategy, key, verb in (("item_cf", "because", "Liked"), ("co_watch", "watched", "Watched")):
        with conn.cursor() as cur:
            cur.execute(LATEST_SEEDS_SQL, {"user_id": user_id, "strategy": strategy})
            seeds = cur.fetchall()
        conn.commit()
        for seed in seeds:
            movies = serve(conn, user_id, strategy, seed["seed_movie_id"], stamp=stamp)
            if movies:
                rows.append({"key": f"{key}-{seed['seed_movie_id']}", "strategy": strategy,
                             "seed_movie_id": seed["seed_movie_id"],
                             "title": f"Because You {verb} {seed['title']}",
                             "description": f"Members who {verb.lower()} {seed['title']} also {verb.lower()} these.",
                             "movies": movies})
    movies = serve(conn, user_id, "popular", stamp=stamp) if popular_is_current(conn, user_id) else []
    if movies:
        rows.append({"key": "trending-for-you", "strategy": "popular", "title": "Trending You Haven't Seen",
                     "description": "This week's most-watched movies, minus the ones you've seen.",
                     "movies": movies})
    return rows


def load_rows(user):
    """The signed-in user's rows for templates/_movies.html. Lists that are missing
    (e.g. a new user) or older than STALE_AFTER_HOURS are regenerated first."""
    if user is None:
        return []
    conn = db.get_db()
    refresh_if_stale(conn, user["user_id"])
    return build_rows(conn, user["user_id"])


def load_status():
    with db.get_db().cursor() as cur:
        cur.execute(STATUS_SQL)
        status = cur.fetchall()
        cur.execute(COUNT_USERS_SQL)
        users = cur.fetchone()
    return status, {"all": users["all_users"], "can_sign_in": int(users["can_sign_in"] or 0)}


# --- routes -------------------------------------------------------------------------
@bp.route("/recommendations/refresh", methods=["POST"])
@login_required
def refresh():
    counts = generate_for_user(db.get_db(), load_current_user()["user_id"])
    flash(f"New recommendations: {counts['genre']} for you, {counts['item_cf']} from "
          f"{counts['seeds']} movies you liked, {counts['co_watch']} from {counts['watch_seeds']} "
          f"movies you watched, {counts['popular']} trending.", "success")
    return redirect(url_for("pages.home"))


@bp.route("/api/recommendations")
def recommendations_api():
    user = load_current_user()
    if user is None:
        return jsonify({"error": {"code": "login_required", "message": "log in to do this"}}), 401
    return jsonify({"rows": load_rows(user)})


def _app_user(conn, raw_id):
    """{user_id, username} of a user who can sign in, or None."""
    if not (raw_id or "").isdigit():
        return None
    with conn.cursor() as cur:
        cur.execute(USER_SQL, {"user_id": int(raw_id)})
        user = cur.fetchone()
    conn.commit()
    return user


@bp.route("/admin/recommendations", methods=["GET", "POST"])
@admin_required
def admin_page():
    conn = db.get_db()
    if request.method == "POST":
        if request.form.get("user_id"):                       # one user
            target = _app_user(conn, request.form.get("user_id"))
            if target is None:
                flash("Pick a user who can sign in.", "error")
                return redirect(url_for("recommend.admin_page"))
            counts = generate_for_user(conn, target["user_id"])
            flash(f"Regenerated the lists of {target['username']}: {counts['genre']} genre rows, "
                  f"{counts['item_cf']} co-like rows ({counts['seeds']} seeds), "
                  f"{counts['co_watch']} co-watch rows ({counts['watch_seeds']} seeds), "
                  f"{counts['popular']} popular rows.", "success")
            return redirect(url_for("recommend.admin_page", preview=target["user_id"]) + "#preview")
        summary = generate_all(conn, include_imported=request.form.get("include_imported") == "1")
        flash(f"Regenerated the lists of {summary['users']} users in {summary['seconds']} s: "
              f"{summary['genre']} genre rows, {summary['item_cf']} co-like rows, "
              f"{summary['co_watch']} co-watch rows, "
              f"{summary['popular']} popular rows.", "success")
        return redirect(url_for("recommend.admin_page"))
    status, users = load_status()
    with conn.cursor() as cur:
        cur.execute(APP_USERS_SQL)
        app_users = cur.fetchall()
    conn.commit()
    preview_user = _app_user(conn, request.args.get("preview"))
    preview = build_rows(conn, preview_user["user_id"], stamp=False) if preview_user else None
    return render_template("admin/recommendations.html", status=status, users=users, list_size=LIST_SIZE,
                           seeds=SEEDS_PER_USER, watch_seeds=WATCH_SEEDS_PER_USER, liked=LIKED,
                           min_ratings=MIN_RATINGS, min_co=MIN_CO_USERS, watched_progress=WATCHED_PROGRESS,
                           app_users=app_users, preview_user=preview_user, preview=preview,
                           stale_hours=STALE_AFTER_HOURS)
